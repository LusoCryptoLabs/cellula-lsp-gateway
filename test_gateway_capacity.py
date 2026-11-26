"""How many openings the LSP can take at once (gateway.py, /lsp/capacity): counted by its free cells,
not its balance, less the openings it has built and nobody has signed yet, which hold some of them.
The count is read out of gateway.py; then a real gateway process runs against a stand-in that
answers as both the LSP and the CKB node. Run: python3 test_gateway_capacity.py"""
import ast, json, os, subprocess, sys, tempfile, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
CKB = 10**8
SIDE = 1000 * CKB
PORT = 18252
FAKE = 18253
TENANT = 'ab' * 32
# A wallet of one large cell, six of 1,200 and two of 1,000.
CELLS = [8000 * CKB] + [1200 * CKB] * 6 + [1000 * CKB] * 2


def load():
    tree = ast.parse(open(os.path.join(HERE, 'gateway.py'), encoding='utf-8').read())
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'openings_fit')
    ns = {}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), 'gateway.py', 'exec'), ns)
    return ns['openings_fit']


def counted():
    fit = load()
    # Two cells, 8,000 and 1,000: one opening at a time, though the balance held eight.
    cells = [8000 * CKB, 1000 * CKB]
    assert fit(cells, SIDE) == 1
    assert (sum(cells) - 62 * CKB) // SIDE == 8, 'the old count, the control'
    # Six cells of 1,200 and a second 1,000: two small ones make one.
    assert fit(CELLS, SIDE) == 8
    assert fit([], SIDE) == 0
    assert fit([600 * CKB, 600 * CKB], SIDE) == 1
    assert fit([1060 * CKB], SIDE) == 0, 'no room for the change cell'
    print('ok openings counted by cells')


class Stand(BaseHTTPRequestHandler):
    """The LSP and the CKB node in one: what the gateway asks of them here."""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['content-length'])))
        m, params = body['method'], body.get('params') or [{}]
        result = {}
        if m == 'node_info':
            result = {'auto_accept_channel_ckb_funding_amount': hex(SIDE), 'default_funding_lock_script': {'code_hash': '0x' + '00' * 32, 'hash_type': 'type', 'args': '0x'}}
        elif m == 'get_cells':
            result = {'objects': [{'output': {'capacity': hex(c)}} for c in CELLS], 'last_cursor': '0x'}
        elif m == 'lsp_list_tenants':
            result = {'tenants': []}
        elif m == 'open_tenant_channel' and params[0].get('refuse'):
            return self.answer({'jsonrpc': '2.0', 'id': 1, 'error': {'code': -1, 'message': 'Funding failed'}})
        elif m in ('open_tenant_channel', 'submit_signed_funding_tx'):
            result = {'channel_id': '0x' + '11' * 32}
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


def rpc(method, params):
    req = urllib.request.Request(f'http://127.0.0.1:{PORT}/lsp/rpc', json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': [params]}).encode(),
                                 {'content-type': 'application/json', 'authorization': 'Bearer tok-a', 'x-device': 'dev-1'})
    return json.load(urllib.request.urlopen(req, timeout=10))


def left():
    return json.load(urllib.request.urlopen(f'http://127.0.0.1:{PORT}/lsp/capacity', timeout=5))['channels_left']


def held():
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
            n = None
            for _ in range(100):
                try:
                    n = left()
                    if n is not None:
                        break
                except Exception:
                    pass
                time.sleep(0.2)
            assert n == 8, n
            assert 'error' in rpc('open_tenant_channel', {'refuse': True})
            assert left() == 8, 'an opening the LSP refused holds nothing'
            assert 'result' in rpc('open_tenant_channel', {})
            assert left() == 7, 'an opening built holds a cell until it is signed'
            assert 'result' in rpc('submit_signed_funding_tx', {})
            assert left() == 8, 'signed, it no longer waits'
            print('ok an opening waiting for its signature is counted, and only until it is signed')
        finally:
            gw.terminate()
            gw.wait(5)
            stand.shutdown()


if __name__ == '__main__':
    counted()
    held()
