"""A page that said bye wakes nothing with a late call (gateway.py). A call
still on its way after the bye woke the tenant at the LSP, and a payment then went to a signer that
was gone. Now its calls for BYE_QUIET seconds after the bye are refused until it says hello again.
The LSP is a stand-in. Run: python3 test_gateway_bye_quiet.py"""
import json, os, sys, tempfile, threading, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'))
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

g.save = lambda: None
g.operator = lambda method, params: {'runtime_status': 'hot'}
woken = []
g.lsp = lambda body, token: (woken.append(body['method']), {'jsonrpc': '2.0', 'id': 1, 'result': {}})[1]
g.live_tenants = lambda: {T}
T = 'ab' * 32
g.tenants['tok'] = T


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what)
    if not cond:
        sys.exit(1)


srv = g.ThreadingHTTPServer(('127.0.0.1', 0), g.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f'http://127.0.0.1:{srv.server_address[1]}'


def post(path, body, auth=True):
    headers = {'content-type': 'application/json', 'x-device': 'dev'}
    if auth:
        headers['authorization'] = 'Bearer tok'
    req = urllib.request.Request(base + path, json.dumps(body).encode(), headers)
    try:
        r = urllib.request.urlopen(req)
        return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b'{}')


call = lambda: post('/lsp/rpc', {'jsonrpc': '2.0', 'id': 1, 'method': 'get_channel_signing_status', 'params': [{}]})
check(post('/lsp/hello', {'backup_version': 0})[0] == 200, 'hello')
check(call()[0] == 200 and woken == ['get_channel_signing_status'], 'a call while here reaches the LSP')
post('/lsp/bye', {'token': 'tok', 'device': 'dev'}, auth=False)
code, body = call()
check(code == 409 and body['error']['code'] == -32005 and len(woken) == 1, 'a late call after the bye is refused and wakes nothing')
check(post('/lsp/hello', {'backup_version': 0})[0] == 200 and call()[0] == 200 and len(woken) == 2, 'after hello again it goes on')
post('/lsp/bye', {'token': 'tok', 'device': 'dev'}, auth=False)
with g.lock:
    g.left[T] -= g.BYE_QUIET + 1
check(call()[0] == 200 and len(woken) == 3, 'past the quiet time a call goes on, as before')
# The control: with no quiet time the late call reaches the LSP, which wakes the tenant.
g.BYE_QUIET = 0
post('/lsp/hello', {'backup_version': 0})
post('/lsp/bye', {'token': 'tok', 'device': 'dev'}, auth=False)
check(call()[0] == 200 and len(woken) == 4, 'control: with no quiet time the late call goes to the LSP')

# A call already with the LSP when the bye comes: once it ends, the tenant is put to sleep again
# instead of being counted here (the call may have woken it after the bye's eviction).
g.BYE_QUIET = 10
evicted = []
gate = threading.Event()
g.operator = lambda method, params: (evicted.append(method) if method == 'lsp_evict_tenant' else None) or {'runtime_status': 'hot'}
g.lsp = lambda body, token: (gate.wait(5), {'jsonrpc': '2.0', 'id': 1, 'result': {}})[1]
post('/lsp/hello', {'backup_version': 0})
slow = threading.Thread(target=call)
slow.start()
import time as _t
_t.sleep(0.3)
post('/lsp/bye', {'token': 'tok', 'device': 'dev'}, auth=False)
byes = evicted.count('lsp_evict_tenant')
gate.set()
slow.join()
with g.lock:
    here = T in g.present
check(evicted.count('lsp_evict_tenant') == byes + 1 and not here, 'a call that outlived its bye: evicted again, not counted here')
# The control: a call that ends with no bye in between counts the tenant here, as before.
gate.clear()
post('/lsp/hello', {'backup_version': 0})
gate.set()
before = evicted.count('lsp_evict_tenant')
call()
with g.lock:
    here = T in g.present
check(evicted.count('lsp_evict_tenant') == before and here, 'control: a call with no bye in between keeps it here')
srv.shutdown()
print('a page that said bye wakes nothing with a late call')
