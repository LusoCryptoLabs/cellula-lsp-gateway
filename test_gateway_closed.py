"""MAX_TENANTS=0 is an LSP not yet open to wallets: it refuses a registration saying so, not
that it is full, and /lsp/capacity says it cannot open. The LSP is a stand-in function here.
Run: python3 test_gateway_closed.py"""
import json, os, sys, tempfile, threading, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'), MAX_TENANTS='0')
os.environ.pop('LAB_HUB', None)
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

g.save = lambda: None
asked = []


def lsp(body, token):
    asked.append(body['method'])
    return {'jsonrpc': '2.0', 'id': 1, 'result': {'access_token': 'tok', 'tenant': {'tenant_id': f'{1:064x}'}}}


g.lsp = lsp
g.live_tenants = lambda: set()
g.channels_left = lambda: 25


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what)
    if not cond:
        sys.exit(1)


srv = g.ThreadingHTTPServer(('127.0.0.1', 0), g.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f'http://127.0.0.1:{srv.server_address[1]}'


def register():
    req = urllib.request.Request(base + '/lsp/rpc', json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'lsp_register_tenant', 'params': [{}]}).encode(),
                                 {'content-type': 'application/json', 'x-real-ip': '198.51.100.9'})
    return json.loads(urllib.request.urlopen(req).read())


msg = register().get('error', {}).get('message', '')
check(msg == 'this LSP is not open to new wallets yet', f'closed: refused as not open yet ({msg})')
check('lsp_register_tenant' not in asked, 'and the LSP is never asked')
cap = json.loads(urllib.request.urlopen(base + '/lsp/capacity').read())
check(cap.get('can_open') is False, f"capacity: can_open false with channels left ({cap.get('channels_left')})")

# Control: the same gateway with one wallet allowed registers and can open.
g.MAX_TENANTS = 1
check('result' in register(), 'control, MAX_TENANTS=1: a registration goes through')
g.live_tenants = lambda: {f'{1:064x}'}
msg = register().get('error', {}).get('message', '')
check(msg == 'the trial LSP is full', f'control, at the cap: full ({msg})')
srv.shutdown()
