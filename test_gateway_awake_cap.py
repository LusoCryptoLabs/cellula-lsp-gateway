"""Tenants without a channel cannot hold every awake slot at the LSP (gateway.py).
Registrations are free and any call with a tenant's token wakes it, so the gateway lets
those without a channel wake up to NO_CHANNEL_AWAKE at once; a tenant with a channel, one already
awake and an opening always may. The LSP is a stand-in here.
Run: python3 test_gateway_awake_cap.py"""
import json, os, sys, tempfile, threading, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'), NO_CHANNEL_AWAKE='2')
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

g.save = lambda: None
g.LIVE_FOR = 0
woken = []


def operator(method, params):
    if method == 'lsp_ensure_tenant':
        woken.append(params['tenant_id'])
        return {'runtime_status': 'hot'}
    return {}


g.operator = operator
g.lsp = lambda body, token: {'jsonrpc': '2.0', 'id': body.get('id'), 'result': {'channels': []}}
live = set()
g.live_tenants = lambda: set(live)
T = {name: (name * 64)[:64] for name in 'abcde'}
for name, t in T.items():
    g.tenants['tok' + name] = t


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what)
    if not cond:
        sys.exit(1)


srv = g.ThreadingHTTPServer(('127.0.0.1', 0), g.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f'http://127.0.0.1:{srv.server_address[1]}'


def post(path, body, name):
    req = urllib.request.Request(base + path, json.dumps(body).encode(),
                                 {'content-type': 'application/json', 'authorization': 'Bearer tok' + name, 'x-device': 'dev-' + name})
    try:
        r = urllib.request.urlopen(req)
        return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b'{}')


def hello(name):
    return post('/lsp/hello', {'backup_version': 0}, name)


def call(name, method='list_channels'):
    return post('/lsp/rpc', {'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': [{}]}, name)[1]


check(hello('a')[0] == 200 and hello('b')[0] == 200, 'two tenants without a channel wake: the cap of 2')
code, body = hello('c')
check(code == 503 and body.get('busy') and T['c'] not in woken, 'a third waits, and is not woken at the LSP')
check(call('c').get('error', {}).get('code') == -32004, 'its calls wait too')
check(call('a').get('result') is not None, 'one already awake goes on')
live.add(T['e'])
check(hello('e')[0] == 200, 'a tenant with a channel wakes whatever the others do')
check(call('c', 'open_tenant_channel').get('result') is not None, 'an opening is not held back here (its own queue is)')
with g.lock:
    g.present.pop(T['a'], None)
check(hello('c')[0] == 200, 'once one goes to sleep, the third wakes')
check(hello('d')[0] == 503, 'and the next waits again')
# The control: without the cap the fourth wakes at once.
g.NO_CHANNEL_AWAKE = 10 ** 6
check(hello('d')[0] == 200, 'control: with no cap it wakes')
srv.shutdown()
print('tenants without a channel hold at most their share of the awake slots')
