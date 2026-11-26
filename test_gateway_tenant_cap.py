"""The tenant cap counts what costs something, and the lab hub pays only where it is asked to
(gateway.py). A registration costs nothing, so a cap counting every
registration could be filled by anyone; and the hub's paying routes paid test CKB to whoever asked,
on any gateway. The LSP is a stand-in function here, so nothing is registered anywhere.
Run: python3 test_gateway_tenant_cap.py"""
import json, os, sys, tempfile, threading, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'), MAX_TENANTS='5')
os.environ.pop('LAB_HUB', None)
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

g.save = lambda: None
# Thirty an address (people at one event share one); the rule itself is checked
# below with three, as before.
assert g.REGISTER_PER_CLIENT == 30, g.REGISTER_PER_CLIENT
g.REGISTER_PER_CLIENT = 3
made = [0]


def lsp(body, token):
    if body['method'] == 'lsp_register_tenant':
        made[0] += 1
        n = made[0]
        return {'jsonrpc': '2.0', 'id': 1, 'result': {'access_token': f'tok{n}', 'tenant': {'tenant_id': f'{n:064x}'}}}
    return {'jsonrpc': '2.0', 'id': 1, 'result': {'nonce': '0x1'}}


g.lsp = lsp
live = set()
g.live_tenants = lambda: set(live)


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what)
    if not cond:
        sys.exit(1)


srv = g.ThreadingHTTPServer(('127.0.0.1', 0), g.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f'http://127.0.0.1:{srv.server_address[1]}'


def post(path, body, ip):
    req = urllib.request.Request(base + path, json.dumps(body).encode(), {'content-type': 'application/json', 'x-real-ip': ip})
    try:
        r = urllib.request.urlopen(req)
        return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b'{}')


def register(ip):
    return post('/lsp/rpc', {'jsonrpc': '2.0', 'id': 1, 'method': 'lsp_register_tenant', 'params': [{}]}, ip)[1]


# One address registers three times in ten minutes, then waits.
for i in range(3):
    check('result' in register('198.51.100.1'), f'a registration from one address ({i + 1})')
check('too many new channels' in register('198.51.100.1').get('error', {}).get('message', ''), 'a fourth from the same address waits')
check('result' in register('198.51.100.2'), 'another address registers')
check('result' in register('198.51.100.3'), 'and another: five counted, the cap')
check('is full' in register('198.51.100.4').get('error', {}).get('message', ''), 'the cap reached: refused')

# An hour on, registrations that opened no channel stop counting; those with a channel still do.
live.update({f'{1:064x}', f'{2:064x}'})
for t in list(g.registered_at):
    g.registered_at[t] -= g.REGISTERED_RECENT + 1
check(g.tenants_counted(live, g.time.monotonic()) == 2, 'an hour on: only the two with a channel count')
check('result' in register('198.51.100.4'), 'so a new person registers again')
# The control: with no word from the LSP, every known tenant counts, as before.
check(g.tenants_counted(None, g.time.monotonic()) == len(g.tenants), 'no word from the LSP: all known tenants count')

# The lab hub's routes: not on a gateway that does not ask for them.
code, _ = post('/lsp/pay-me', {'payment_hash': '0x' + '11' * 32}, '198.51.100.9')
check(code == 404, 'pay-me: not here without LAB_HUB')
g.links['abc'] = {'tenant': 'x', 'invoices': []}
code, _ = post('/lsp/link/abc/hub-pay', {'payment_hash': '0x' + '11' * 32}, '198.51.100.9')
check(code == 404, 'hub-pay: not here without LAB_HUB')
# The control: on the lab gateway they answer (here, for want of a tenant, 401).
g.LAB_HUB = True
code, _ = post('/lsp/pay-me', {'payment_hash': '0x' + '11' * 32}, '198.51.100.9')
check(code == 401, 'pay-me with LAB_HUB: there (asks for a tenant)')
srv.shutdown()
print('the cap counts what costs something, and the lab hub pays only on the lab')
