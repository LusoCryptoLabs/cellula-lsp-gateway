"""The gateway of the LSP3 line (gateway.py, LSP_LINE=3). Tokens expire there, so a tenant registers
again to renew: neither cap may refuse a tenant this gateway registered before, while a new one is
still refused (the control). A signer of the LSP2 line is stopped at its nonce call, told nothing
of how the new LSP registers; its nonce-replacing call is not open to tenants; and a channel brought
from its backup, which signs nothing again, can be closed by force at its page's ask. Each with the
LSP2 gateway's answer as the control. The LSP is a stand-in function: nothing is registered anywhere.
Run: python3 test_gateway_lsp3.py"""
import json, os, sys, tempfile, threading, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'), MAX_TENANTS='2')
os.environ.pop('LAB_HUB', None)
os.environ.pop('LSP_LINE', None)
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

g.save = lambda: None
g.REGISTER_PER_CLIENT = 2
failed = []


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what)
    if not cond:
        failed.append(what)


def tenant_of_root(root):
    # As the LSP derives it (fiber-types TenantId::from_root_signer_pubkey), for the stand-in LSP.
    import hashlib
    h = hashlib.blake2b(digest_size=32, person=b'ckb-default-hash')
    h.update(b'fiber-hosted-lsp-tenant-id/v1')
    h.update(bytes.fromhex(root))
    return h.hexdigest()


check(getattr(g, 'LSP_LINE', None) == '2', 'the LSP2 behaviour is the default')

# Root keys and the tenant ids the LSP3 SDK derives from them (the v3 signer's status, 2026-11-20).
ROOTS = {
    '03a424628717b381420f99626ae123df59977f145959fb42a01e6b6b506b3fa686': '30aed11d8b0375d688196ddf32ac2a5e713b44f720595d70c0b651b0ca3b69ed',
    '021b2b038f315c84b74c9cd8cb0f6da4639e2653fba60ddc8da58f805ba7681f4d': '35d8d0676006f7ec3442129b3517361f3db2bc8d7c5c03891941c3d3d512a9ac',
}
NEW = ['02' + f'{n:064x}' for n in range(1, 6)]  # not real keys: the LSP stand-in only hashes them
made = [0]
calls = []


def lsp(body, token):
    calls.append(body['method'])
    if body['method'] == 'lsp_register_tenant':
        made[0] += 1
        root = body['params'][0]['root_signer_pubkey']
        return {'jsonrpc': '2.0', 'id': 1, 'result': {'access_token': f'tok{made[0]}', 'tenant': {'tenant_id': tenant_of_root(root)}, 'expires_at_ms': '0x1'}}
    if body['method'] == 'get_channel_signing_status':
        return {'jsonrpc': '2.0', 'id': 1, 'result': {'status': {'type': 'NoSignatureRequired'}}}
    if body['method'] == 'replace_channel_signer_nonces':
        return {'jsonrpc': '2.0', 'id': 1, 'result': {}}
    return {'jsonrpc': '2.0', 'id': 1, 'error': {'code': -32999, 'message': 'no rule'}}


g.lsp = lsp
g.live_tenants = lambda: set()
closed = []
g.operator = lambda method, params: closed.append((method, params)) or {}
g.channel_of = lambda t: '0x' + 'cc' * 32
g.lsp_channel = lambda cid: {'state': {'state_name': 'ChannelReady'}}
g.close_brought = lambda t: None


srv = g.ThreadingHTTPServer(('127.0.0.1', 0), g.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f'http://127.0.0.1:{srv.server_address[1]}'


def post(path, body, ip='198.51.100.1', token=None, device=None):
    headers = {'content-type': 'application/json', 'x-real-ip': ip}
    if token:
        headers['authorization'] = 'Bearer ' + token
    if device:
        headers['x-device'] = device
    req = urllib.request.Request(base + path, json.dumps(body).encode(), headers)
    try:
        r = urllib.request.urlopen(req)
        return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b'{}')


def register(root, ip='198.51.100.1'):
    return post('/lsp/rpc', {'jsonrpc': '2.0', 'id': 1, 'method': 'lsp_register_tenant',
                             'params': [{'root_signer_pubkey': root, 'request_id': '0x' + '11' * 32, 'signed_at': '0x1', 'signature': '00'}]}, ip)[1]


# The derivation the gateway uses is the LSP's.
derive = getattr(g, 'tenant_of_root', lambda root: None)
for root, tid in ROOTS.items():
    check(tenant_of_root(root) == tid and derive(root) == tid, f'tenant id of {root[:10]}...: the SDK\'s')
check(derive('zz') is None and derive('02' * 10) is None, 'what is not a 33-byte key has no tenant id')

# Two tenants fill the cap (MAX_TENANTS=2), from two addresses.
a, b = list(ROOTS)
check('result' in register(a, '198.51.100.1'), 'a first tenant registers')
check('result' in register(b, '198.51.100.2'), 'a second tenant registers: the cap is reached')
check('is full' in register(NEW[0], '198.51.100.3').get('error', {}).get('message', ''), 'control: a new tenant is refused, the LSP is full')
r = register(a, '198.51.100.3')
check('result' in r and r['result']['tenant']['tenant_id'] == ROOTS[a], 'a known tenant renews its token though the LSP is full')
# Per address: two from one address in ten minutes, then a new one waits, a known one does not.
g.MAX_TENANTS = 100
check('result' in register(NEW[1], '198.51.100.9'), 'a new tenant from a fresh address')
check('result' in register(NEW[2], '198.51.100.9'), 'and another: the address is at its two')
check('too many new channels' in register(NEW[3], '198.51.100.9').get('error', {}).get('message', ''), 'control: a third new one from it waits')
check('result' in register(b, '198.51.100.9'), 'a known tenant renews from that address all the same')

# The LSP2 gateway (control): the nonce call gets the v2 data an LSP2 signer registers with, and
# replace_channel_signer_nonces is passed on.
g.lsp_api = lambda: 'new'
_, r = post('/lsp/rpc', {'jsonrpc': '2.0', 'id': 1, 'method': 'lsp_get_tenant_registry_nonce', 'params': [{'root_signer_pubkey': a}]})
check((r.get('error') or {}).get('data', {}).get('registry') == 'v2', 'LSP2 gateway: the nonce call says how the new LSP registers')
token = next(k for k, v in g.tenants.items() if v == ROOTS[a])
code, r = post('/lsp/rpc', {'jsonrpc': '2.0', 'id': 1, 'method': 'replace_channel_signer_nonces', 'params': [{}]}, token=token, device='d1')
check(code == 200 and 'result' in r, 'LSP2 gateway: replace_channel_signer_nonces is passed on')
code, r = post('/lsp/close-stuck', {'brought': True}, token=token, device='d1')
check(code == 409 and not closed, 'LSP2 gateway: no close by force for "brought" while nothing waits for a signature')

# The LSP3 gateway.
g.LSP_LINE = '3'
calls.clear()
_, r = post('/lsp/rpc', {'jsonrpc': '2.0', 'id': 1, 'method': 'lsp_get_tenant_registry_nonce', 'params': [{'root_signer_pubkey': a}]})
err = r.get('error') or {}
check(err.get('code') == -32601 and 'data' not in err and 'too old' in err.get('message', ''), 'LSP3: an LSP2 signer\'s nonce call gets a plain error, no word of the new registration')
check('lsp_get_tenant_registry_nonce' not in calls, 'and nothing of it reaches the LSP')
code, r = post('/lsp/rpc', {'jsonrpc': '2.0', 'id': 1, 'method': 'replace_channel_signer_nonces', 'params': [{}]}, token=token, device='d1')
check(code == 403 and 'replace_channel_signer_nonces' not in calls, 'LSP3: replace_channel_signer_nonces is not open to tenants')
code, r = post('/lsp/rpc', {'jsonrpc': '2.0', 'id': 1, 'method': 'list_channels', 'params': [{}]}, token=token, device='d1')
check(code == 200 and 'list_channels' in calls, 'LSP3: the other tenant methods still pass')
code, r = post('/lsp/close-stuck', {}, token=token, device='d1')
check(code == 409 and not closed, 'LSP3, control: without "brought" the rule is as before (nothing waits: refused)')
code, r = post('/lsp/close-stuck', {'brought': True}, token=token, device='d1')
check(code == 200 and r.get('closing') and closed == [('shutdown_channel', {'channel_id': '0x' + 'cc' * 32, 'force': True})],
      'LSP3: a brought channel is closed by force at its page\'s ask')
code, r = post('/lsp/close-stuck', {'brought': True}, token=token, device='d1')
check(code == 200 and len(closed) == 1, 'and asked again at once, it is not closed twice')
srv.shutdown()
if failed:
    print(f'{len(failed)} case(s) not as expected')
    sys.exit(1)
print('the LSP3 gateway renews known tenants, stops LSP2 signers and closes brought channels')
