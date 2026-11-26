"""An amount a pay link keeps no invoice for is asked of its payee's page while the page is here
(gateway.py, live_ask, /lsp/link/live). The payer's take waits LIVE_WAIT seconds for the
page's answer: an invoice of exactly that amount. With the page away, or no answer, nothing changes
from before: 409, and the link's own limit is not spent. A real gateway process runs against a
stand-in for the LSP. Run: python3 test_gateway_link_live.py"""
import json, os, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 18280
FAKE = 18281
CKB = 10**8
TENANT = 'ab' * 32
LINK = TENANT[:12]
CHANNEL = '0x' + 'cd' * 32
ROOM = 1000 * CKB  # what the payee's channel can take in


def parse(name):
    """inv-N: a kept 5 CKB invoice; live-<shannons>-N: one the page makes on the spot."""
    kind, *rest = name.split('-')
    amount = 5 * CKB if kind == 'inv' else int(rest[0])
    n = int(rest[-1])
    return amount, '0x' + '%064x' % (n + (0 if kind == 'inv' else 10**6))


class Stand(BaseHTTPRequestHandler):
    """The LSP, as the link routes ask it: one tenant, its channel and its invoices."""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['content-length'])))
        m, params = body['method'], (body.get('params') or [{}])[0]
        result = {}
        if m == 'lsp_list_tenants':
            result = {'tenants': [{'tenant_id': TENANT, 'private_channel_id': CHANNEL, 'runtime_status': 'cold'}]}
        elif m == 'parse_invoice':
            amount, h = parse(params['invoice'])
            data = {'payment_hash': h, 'timestamp': hex(int(time.time() * 1000)),
                    'attrs': [{'expiry_time': hex(7 * 86400)}, {'payee_public_key': '02' + '44' * 32}]}
            result = {'invoice': {'amount': hex(amount), 'data': data}}
        elif m == 'lsp_get_invoice':
            result = {'status': 'Open'}
        elif m == 'list_channels':
            result = {'channels': [{'channel_id': CHANNEL, 'local_balance': hex(ROOM), 'state': {'state_name': 'ChannelReady'}}]}
        elif m == 'lsp_get_payment_delivery':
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


def call(method, path, body=None, token=None, client=None, timeout=20):
    headers = {'content-type': 'application/json', 'x-device': 'dev-1'}
    if token:
        headers['authorization'] = 'Bearer ' + token
    if client:
        headers['x-real-ip'] = client
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f'http://127.0.0.1:{PORT}/lsp{path}', data, headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def take(amount, client):
    return call('POST', f'/link/{LINK}/take', {'amount': str(amount)}, client=client)


def asks_now(seconds=5):
    """The asks the page reads at /lsp/wait (this gateway hears no LSP changes: it answers at once)."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        status, body = call('POST', '/wait', {'since': -1}, 'tok-a')
        assert status == 200, (status, body)
        if body.get('asks'):
            return body['asks']
        time.sleep(0.1)
    return []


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
            status, body = call('POST', '/link/put', {'invoices': [f'inv-{i}' for i in range(4)]}, 'tok-a')
            assert status == 200, (status, body)

            # The page away: an amount none is kept for is refused at once, as before, and the link
            # says nothing past the amounts it keeps.
            t0 = time.monotonic()
            status, body = take(140 * CKB, '198.51.100.1')
            assert status == 409 and time.monotonic() - t0 < 2, (status, body, time.monotonic() - t0)
            status, info = call('GET', f'/link/{LINK}')
            assert status == 200 and info['here'] is False and info['live'] is None, info
            assert int(info['receivable']) <= 61 * CKB, info
            print('ok with the page away, an amount none is kept for is refused at once')

            # The page here: the link tells its room past 61 CKB, and that it is asked on the spot.
            status, body = call('POST', '/hello', {'backup_version': 0, 'page': 'p1'}, 'tok-a')
            assert status == 200, (status, body)
            status, info = call('GET', f'/link/{LINK}')
            assert info['here'] is True and info['live'], info
            assert int(info['receivable']) == ROOM, info
            print('ok with the page here, the link tells its room and that it makes invoices on the spot')

            # A payer asks 140 CKB; the page reads the ask and answers with an invoice of that amount.
            got = {}
            payer = threading.Thread(target=lambda: got.update(r=take(140 * CKB, '198.51.100.2')))
            payer.start()
            asks = asks_now()
            assert len(asks) == 1 and asks[0]['amount'] == str(140 * CKB), asks
            # Control: an answer of another amount, or to an ask that is not there, is refused.
            status, body = call('POST', '/link/live', {'ask': asks[0]['id'], 'invoice': f'live-{139 * CKB}-1', 'sig': None}, 'tok-a')
            assert status == 400, (status, body)
            status, body = call('POST', '/link/live', {'ask': 'f' * 16, 'invoice': f'live-{140 * CKB}-1', 'sig': None}, 'tok-a')
            assert status == 404, (status, body)
            status, body = call('POST', '/link/live', {'ask': asks[0]['id'], 'invoice': f'live-{140 * CKB}-1', 'sig': '0x' + '11' * 65}, 'tok-a')
            assert status == 200 and body['ok'] is True, (status, body)
            payer.join(15)
            status, body = got['r']
            assert status == 200 and body['live'] is True and body['amount'] == str(140 * CKB), (status, body)
            assert body['invoice'] == f'live-{140 * CKB}-1' and body['sig'] == '0x' + '11' * 65, body
            print('ok an amount none is kept for is asked of the page, and its invoice reaches the payer')

            # Asked once, the ask is gone: the page does not see it again.
            assert asks_now(1) == [], 'an answered ask stayed'

            # Past what the payee can take in: refused before anything is asked.
            status, body = take(ROOM + CKB, '198.51.100.3')
            assert status == 400, (status, body)
            assert asks_now(1) == [], 'an amount past the room was asked'
            print('ok past the room, nothing is asked')

            # The page here but silent: the payer is told after LIVE_WAIT, as when none is left.
            t0 = time.monotonic()
            status, body = take(141 * CKB, '198.51.100.4')
            waited = time.monotonic() - t0
            assert status == 409 and 7 <= waited <= 12, (status, body, waited)
            print(f'ok a silent page leaves the payer with a refusal after {waited:.1f} s')
        finally:
            gw.terminate()
            gw.wait(5)
            stand.shutdown()


if __name__ == '__main__':
    main()
