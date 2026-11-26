"""A pay link stays with the tenant that made it (gateway.py, /lsp/link/put). A link's id is its tenant id's first 12 hex characters, and a put replaced the link
whoever held it, so a tenant whose id starts the same way took over another's link and its
payers. A real gateway process runs against a stand-in for the LSP.
Run: python3 test_gateway_link_id.py"""
import json, os, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 18272
FAKE = 18273
CKB = 10**8
FIRST = 'ab' * 32
SECOND = 'ab' * 6 + 'ef' * 26  # the same first 12 hex characters
LINK = FIRST[:12]
HASHES = {'first-5': '0x' + '11' * 32, 'second-5': '0x' + '22' * 32}


class Stand(BaseHTTPRequestHandler):
    """The LSP: two tenants with a channel each, and one 5 CKB invoice of each."""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['content-length'])))
        m, params = body['method'], (body.get('params') or [{}])[0]
        result = {}
        if m == 'lsp_list_tenants':
            result = {'tenants': [{'tenant_id': FIRST, 'private_channel_id': '0x' + 'c1' * 32, 'runtime_status': 'cold'},
                                  {'tenant_id': SECOND, 'private_channel_id': '0x' + 'c2' * 32, 'runtime_status': 'cold'}]}
        elif m == 'parse_invoice':
            data = {'payment_hash': HASHES[params['invoice']], 'timestamp': hex(int(time.time() * 1000)),
                    'attrs': [{'expiry_time': hex(7 * 86400)}, {'payee_public_key': '02' + '44' * 32}]}
            result = {'invoice': {'amount': hex(5 * CKB), 'data': data}}
        elif m == 'lsp_get_invoice':
            result = {'status': 'Open'}
        elif m == 'list_channels':
            result = {'channels': [{'channel_id': '0x' + c * 32, 'local_balance': hex(1000 * CKB), 'state': {'state_name': 'ChannelReady'}}
                                   for c in ('c1', 'c2')]}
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
        json.dump({'tok-1': FIRST, 'tok-2': SECOND}, open(state, 'w'))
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
            status, body = call('POST', '/link/put', {'invoices': ['first-5']}, 'tok-1')
            assert status == 200 and body['link'] == LINK, (status, body)
            status, body = call('POST', '/link/put', {'invoices': ['second-5']}, 'tok-2')
            assert status == 409, ('another tenant took the link', status, body)
            status, body = call('POST', f'/link/{LINK}/take', {'amount': str(5 * CKB)})
            assert status == 200 and body['payment_hash'] == HASHES['first-5'], (status, body)
            print("ok a tenant whose id starts the same way cannot take another's link")

            status, body = call('POST', '/link/put', {'invoices': ['first-5']}, 'tok-1')
            assert status == 200 and body['link'] == LINK, (status, body)
            print('ok the tenant that made it still puts its invoices')
        finally:
            gw.terminate()
            gw.wait(5)
            stand.shutdown()


if __name__ == '__main__':
    main()
