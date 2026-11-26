"""A pay link's invoices are not all reserved by one stranger (gateway.py, /lsp/link/<id>/take).
Anyone may take an invoice, and it stays theirs TAKE_SECONDS; the
only limit was per link, shared by everyone, so one address could take every invoice and keep the
others out. Now a client (the address nginx puts in X-Real-IP) holds at most TAKES_HELD unpaid on
a link, and its refused asks do not use up the link's own limit. A real gateway process runs
against a stand-in for the LSP. Run: python3 test_gateway_link_take_client.py"""
import json, os, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 18270
FAKE = 18271
CKB = 10**8
TENANT = 'ab' * 32
LINK = TENANT[:12]
CHANNEL = '0x' + 'cd' * 32
PAID = set()  # payment hashes the stand-in says reached the LSP


def invoice_hash(name):
    return '0x' + '%064x' % int(name.split('-')[1])


class Stand(BaseHTTPRequestHandler):
    """The LSP, as the link routes ask it: one tenant, its channel, and 5 CKB invoices inv-N."""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['content-length'])))
        m, params = body['method'], (body.get('params') or [{}])[0]
        result = {}
        if m == 'lsp_list_tenants':
            result = {'tenants': [{'tenant_id': TENANT, 'private_channel_id': CHANNEL, 'runtime_status': 'cold'}]}
        elif m == 'parse_invoice':
            data = {'payment_hash': invoice_hash(params['invoice']), 'timestamp': hex(int(time.time() * 1000)),
                    'attrs': [{'expiry_time': hex(7 * 86400)}, {'payee_public_key': '02' + '44' * 32}]}
            result = {'invoice': {'amount': hex(5 * CKB), 'data': data}}
        elif m == 'lsp_get_invoice':
            result = {'status': 'Open'}
        elif m == 'list_channels':
            result = {'channels': [{'channel_id': CHANNEL, 'local_balance': hex(1000 * CKB), 'state': {'state_name': 'ChannelReady'}}]}
        elif m == 'lsp_get_payment_delivery':
            if params.get('payment_hash') in PAID:
                result = {'status': 'succeeded'}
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


def take(client):
    return call('POST', f'/link/{LINK}/take', {'amount': str(5 * CKB)}, client=client)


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
            status, body = call('POST', '/link/put', {'invoices': [f'inv-{i}' for i in range(10)]}, 'tok-a')
            assert status == 200 and body['invoices'] == 10, (status, body)

            # A stranger takes until refused: two, not all ten.
            got = []
            for _ in range(12):
                status, body = take('203.0.113.7')
                if status != 200:
                    break
                got.append(body['payment_hash'])
            assert len(got) == 2 and status == 429, ('one address took', len(got), 'then', status, body)
            # Said for a page to put in its own words (the gateway's English
            # reached the payer): what refused it, and when the first held one is free again.
            assert body.get('code') == 'held', body
            assert 1 <= body.get('retry_after', 0) <= 900, body
            status, body = take('198.51.100.9')
            assert status == 200 and body['payment_hash'] not in got, (status, body)
            print('ok one address holds two unpaid invoices of a link, and another payer still gets one')

            # Paid, an invoice is no longer held: its payer may take another.
            PAID.add(got[0])
            status, body = take('203.0.113.7')
            assert status == 200 and body['payment_hash'] not in got, (status, body)
            print('ok a paid invoice frees its place')

            # The stranger keeps asking; the link's own limit (20 a minute) is not spent by that.
            refused = [take('203.0.113.7')[0] for _ in range(25)]
            assert set(refused) == {429}, refused
            status, body = take('192.0.2.33')
            assert status == 200, ('refused asks used up the link', status, body)
            print('ok refused asks do not use up the link for everyone else')

            # Asks for an amount the link has no invoice for, from many addresses, take nothing and
            # spend nothing of the link's own limit.
            for i in range(30):
                status, _ = call('POST', f'/link/{LINK}/take', {'amount': str(7 * CKB + 1)}, client=f'203.0.113.{100 + i}')
                assert status == 409, status
            status, body = take('192.0.2.44')
            assert status == 200, ('asks that took nothing used up the link', status, body)
            print('ok asks for an amount the link has none for do not use it up')
        finally:
            gw.terminate()
            gw.wait(5)
            stand.shutdown()


if __name__ == '__main__':
    main()
