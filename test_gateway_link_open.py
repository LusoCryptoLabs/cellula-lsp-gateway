"""A pay link's invoices with no amount of their own (gateway.py, /lsp/link): kept beside the set
amounts, counted in the link's info, and handed out for an amount no set invoice is left for, a
fraction included, within OPEN_LEAST and OPEN_MOST. A real gateway process runs against a
stand-in for the LSP. Run: python3 test_gateway_link_open.py"""
import json, os, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 18262
FAKE = 18263
CKB = 10**8
TENANT = 'ab' * 32
LINK = TENANT[:12]
CHANNEL = '0x' + 'cd' * 32
FIXED = '0x' + '11' * 32
OPEN = '0x' + '22' * 32
SIG = '0x' + '33' * 65


class Stand(BaseHTTPRequestHandler):
    """The LSP, as the link routes ask it: its tenants, their invoices and channels."""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['content-length'])))
        m, params = body['method'], (body.get('params') or [{}])[0]
        result = {}
        if m == 'lsp_list_tenants':
            result = {'tenants': [{'tenant_id': TENANT, 'private_channel_id': CHANNEL, 'runtime_status': 'cold'}]}
        elif m == 'parse_invoice':
            # The stand-in's invoices: "fixed" for 5 CKB, "open" with no amount.
            fixed = params['invoice'] == 'fixed'
            data = {'payment_hash': FIXED if fixed else OPEN, 'timestamp': hex(int(time.time() * 1000)),
                    'attrs': [{'expiry_time': hex(7 * 86400)}, {'payee_public_key': '02' + '44' * 32}]}
            result = {'invoice': {'amount': hex(5 * CKB) if fixed else None, 'data': data}}
        elif m == 'lsp_get_invoice':
            result = {'status': 'Open'}
        elif m == 'list_channels':
            result = {'channels': [{'channel_id': CHANNEL, 'local_balance': hex(1000 * CKB), 'state': {'state_name': 'ChannelReady'}}]}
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


def call(method, path, body=None, token=None):
    headers = {'content-type': 'application/json', 'x-device': 'dev-1'}
    if token:
        headers['authorization'] = 'Bearer ' + token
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
            status, body = call('POST', '/link/put', {'invoices': [{'invoice': 'fixed', 'sig': SIG}, {'invoice': 'open', 'sig': SIG}]}, 'tok-a')
            assert status == 200 and body['invoices'] == 2, (status, body)
            status, info = call('GET', f'/link/{LINK}')
            assert status == 200 and info['open'] == {'available': 1, 'least': str(10**6), 'most': str(60 * CKB)}, info
            print('ok an invoice with no amount is kept, and counted in the link')

            status, taken = call('POST', f'/link/{LINK}/take', {'amount': str(5 * CKB)})
            assert status == 200 and taken['payment_hash'] == FIXED and taken['open'] is False, taken
            status, taken = call('POST', f'/link/{LINK}/take', {'amount': str(37 * 10**6)})
            assert status == 200 and taken['payment_hash'] == OPEN and taken['open'] is True and taken['amount'] == str(37 * 10**6), taken
            print('ok a set amount gets its invoice; 0.37 CKB gets the open one')

            status, _ = call('POST', f'/link/{LINK}/take', {'amount': str(37 * 10**6)})
            assert status == 409, 'the open one is taken for that payer a while'
            status, _ = call('POST', f'/link/{LINK}/take', {'amount': str(61 * CKB + 1)})
            assert status == 409, 'above the open bounds, no set one: none'
            status, _ = call('POST', f'/link/{LINK}/take', {'amount': '0'})
            assert status == 400, 'nothing is not an amount'
            print('ok one payer at a time, within its bounds, and never for nothing')
        finally:
            gw.terminate()
            gw.wait(5)
            stand.shutdown()


if __name__ == '__main__':
    main()
