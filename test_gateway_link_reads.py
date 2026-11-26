"""Reading a pay link does not ask the LSP for every channel each time (gateway.py, GET /lsp/link/<id>).
Anyone may read a link, and each read listed all the LSP's channels
to say what the payee can take in. Now the list is kept CHANNELS_FRESH seconds, and a client (the
address nginx puts in X-Real-IP) reads links LINK_READS_PER_MINUTE times a minute. A real gateway
process runs against a stand-in for the LSP that counts its channel lists.
Run: python3 test_gateway_link_reads.py"""
import json, os, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 18278
FAKE = 18279
CKB = 10**8
TENANT = 'ab' * 32
LINK = TENANT[:12]
CHANNEL = '0x' + 'cd' * 32
READS_PER_MINUTE = 60  # gateway.py's LINK_READS_PER_MINUTE
listed = [0]  # list_channels calls for open channels, the one a link's read makes


class Stand(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['content-length'])))
        m, params = body['method'], (body.get('params') or [{}])[0]
        result = {}
        if m == 'lsp_list_tenants':
            result = {'tenants': [{'tenant_id': TENANT, 'private_channel_id': CHANNEL, 'runtime_status': 'cold'}]}
        elif m == 'parse_invoice':
            data = {'payment_hash': '0x' + '11' * 32, 'timestamp': hex(int(time.time() * 1000)),
                    'attrs': [{'expiry_time': hex(7 * 86400)}, {'payee_public_key': '02' + '44' * 32}]}
            result = {'invoice': {'amount': hex(5 * CKB), 'data': data}}
        elif m == 'lsp_get_invoice':
            result = {'status': 'Open'}
        elif m == 'list_channels':
            if not params.get('include_closed'):
                listed[0] += 1
            result = {'channels': [{'channel_id': CHANNEL, 'local_balance': hex(1000 * CKB), 'state': {'state_name': 'ChannelReady'}}]}
        else:
            return self.answer({'jsonrpc': '2.0', 'id': 1, 'error': {'code': -1, 'message': 'not found'}})
        self.answer({'jsonrpc': '2.0', 'id': body.get('id', 1), 'result': result})

    def answer(self, data):
        raw = json.dumps(data).encode()
        self.send_response(200)
        self.send_header('content-type', 'application/json')
        self.send_header('content-length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass


def call(method, path, body=None, token=None, client=None):
    headers = {'content-type': 'application/json', 'x-device': 'dev-1'}
    if token:
        headers['authorization'] = 'Bearer ' + token
    if client:
        headers['x-real-ip'] = client
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f'http://127.0.0.1:{PORT}/lsp{path}', data, headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def main():
    stand = HTTPServer(('127.0.0.1', FAKE), Stand)
    threading.Thread(target=stand.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory() as tmp:
        state = os.path.join(tmp, 'tenants.json')
        json.dump({'tok-a': TENANT}, open(state, 'w'))
        open(os.path.join(tmp, 'operator.token'), 'w').write('x')
        env = dict(os.environ, GATEWAY_STATE=state, GATEWAY_BACKUPS=os.path.join(tmp, 'backups'), GATEWAY_PORT=str(PORT),
                   LSP_RPC=f'http://127.0.0.1:{FAKE}', CKB_RPC=f'http://127.0.0.1:{FAKE}', HUB_RPC=f'http://127.0.0.1:{FAKE}',
                   LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'operator.token'))
        gw = subprocess.Popen([sys.executable, os.path.join(HERE, 'gateway.py')], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                try:
                    urllib.request.urlopen(f'http://127.0.0.1:{PORT}/lsp/capacity', timeout=1)
                    break
                except Exception:
                    time.sleep(0.2)
            status, body = call('POST', '/link/put', {'invoices': ['five']}, 'tok-a')
            assert status == 200, (status, body)

            before, start = listed[0], time.monotonic()
            for _ in range(30):
                status, info = call('GET', f'/link/{LINK}')
                # The payee's 1,000 CKB of room, told only up to the most a link pays.
                assert status == 200 and info['receivable'] == str(61 * CKB), (status, info)
            took = time.monotonic() - start
            assert took < 4, ('too slow to say anything about a cache', took)
            # At most one: the put before them lists the channels too (its channel's token),
            # so the reads may find the list fresh and ask for none.
            assert listed[0] - before <= 1, ('channel lists for 30 reads in %.1f s' % took, listed[0] - before)
            print('ok 30 reads of a link in %.1f s list the channels once' % took)

            statuses = [call('GET', f'/link/{LINK}', client='203.0.113.7')[0] for _ in range(READS_PER_MINUTE + 5)]
            assert statuses[:READS_PER_MINUTE] == [200] * READS_PER_MINUTE and set(statuses[READS_PER_MINUTE:]) == {429}, statuses
            status, _ = call('GET', f'/link/{LINK}', client='198.51.100.9')
            assert status == 200, status
            print('ok one address reads links %d times a minute, and another still reads' % READS_PER_MINUTE)
        finally:
            gw.terminate()
            gw.wait(5)
            stand.shutdown()


if __name__ == '__main__':
    main()
