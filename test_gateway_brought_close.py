"""A channel brought from its backup is closed as soon as the LSP accepts the signer's replacement of its per-channel state, and a
page stuck on a signature it cannot give asks for a close by force (gateway.py close_brought,
close_stuck; a phone's payment stuck after the wallet was brought to a PC). Also what
/lsp/backup/get tells a device before it brings a channel, and a call refused for its bye no longer
holding the signer's lease. The LSP is a stand-in. Run: python3 test_gateway_brought_close.py"""
import hashlib, json, os, sys, tempfile, threading, time, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'), CLOSE_BROUGHT_FORCE='1')
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

T = 'ab' * 32
CH = '0x' + 'cd' * 32
ACCESS = '11' * 32
g.save = lambda: None
g.live_tenants = lambda: {T}
g.tenants['tok'] = T
g.tenant_info = lambda t, need: {'private_channel_id': CH} if t == T else None

lsp_state = {'tlcs': [], 'open': True, 'asked': 'SignatureRequired', 'replace': {'result': None}, 'name': 'ChannelReady'}
closes = []


def operator(method, params):
    if method == 'list_channels':
        return {'channels': [{'channel_id': CH, 'state': {'state_name': lsp_state['name']}, 'pending_tlcs': lsp_state['tlcs']}] if lsp_state['open'] else []}
    if method == 'shutdown_channel':
        closes.append((params['channel_id'], params['force']))
        return None
    return {'runtime_status': 'hot'}


def lsp(body, token):
    if body['method'] == 'replace_channel_signer_nonces':
        return {'jsonrpc': '2.0', 'id': body.get('id'), **lsp_state['replace']}
    if body['method'] == 'get_channel_signing_status':
        return {'jsonrpc': '2.0', 'id': 1, 'result': {'channel_id': CH, 'status': {'type': lsp_state['asked']}}}
    return {'jsonrpc': '2.0', 'id': body.get('id'), 'result': {}}


g.operator = operator
g.lsp = lsp


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what)
    if not cond:
        sys.exit(1)


srv = g.ThreadingHTTPServer(('127.0.0.1', 0), g.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f'http://127.0.0.1:{srv.server_address[1]}'


def post(path, body, device='dev-a', auth=True):
    headers = {'content-type': 'application/json', 'x-device': device}
    if auth:
        headers['authorization'] = 'Bearer tok'
    req = urllib.request.Request(base + path, json.dumps(body).encode(), headers)
    try:
        r = urllib.request.urlopen(req)
        return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b'{}')


def replace(device='dev-a'):
    return post('/lsp/rpc', {'jsonrpc': '2.0', 'id': 1, 'method': 'replace_channel_signer_nonces',
                             'params': [{'channel_id': CH, 'retired': [], 'fresh': []}]}, device)


def until(what, seconds=3):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not what():
        time.sleep(0.02)
    return what()


check(post('/lsp/hello', {'backup_version': 0})[0] == 200, 'hello')

# Brought, nothing in it: closed together, then by force when the close together does not end.
code, body = replace()
check(code == 200 and 'result' in body, 'the LSP takes the replacement')
check(until(lambda: closes[:1] == [(CH, False)]), f'the channel is closed together with its signer ({closes})')
check(until(lambda: closes[1:2] == [(CH, True)], 3), f'and by force once the close together has not ended ({closes})')
closes.clear()
with g.lock:
    g.closing_brought.clear()
g.CLOSE_BROUGHT_FORCE = 1
lsp_state['open'] = False
replace()
time.sleep(1.5)
check(closes == [], 'control: a channel already closed is not closed again')

# Brought with a payment in it: by force at once.
lsp_state.update(open=True, tlcs=[{'status': {'Inbound': 'Committed'}}])
replace()
check(until(lambda: closes == [(CH, True)]), f'a payment in it: closed by force at once ({closes})')
closes.clear()
# Only a payment that failed and was removed on both sides, still listed: closed together (it was
# closed by force once, and the phone's CKB waited for the delay).
lsp_state.update(open=True, tlcs=[{'status': {'Inbound': 'RemoveAckConfirmed'}}, {'status': {'Outbound': 'RemoveAckConfirmed'}}])
replace()
check(until(lambda: closes[:1] == [(CH, False)]), f'only removed payments in it: closed together ({closes})')
with g.lock:
    g.closing_brought.clear()
closes.clear()
lsp_state.update(open=True, tlcs=[{'status': {'Inbound': 'RemoveAckConfirmed'}}, {'status': {'Outbound': 'Committed'}}])
replace()
check(until(lambda: closes == [(CH, True)]), f'control: one still in it beside a removed one: by force ({closes})')
closes.clear()

# The LSP refused the replacement: nothing closed.
lsp_state['replace'] = {'error': {'code': -1, 'message': 'no'}}
replace()
time.sleep(0.3)
check(closes == [], 'control: a replacement the LSP refused closes nothing')
lsp_state['replace'] = {'result': None}

# A page stuck on a signature asks for the close by force.
code, body = post('/lsp/close-stuck', {})
check(code == 200 and body == {'closing': True} and closes == [(CH, True)], 'a signature waits: closed by force at its ask')
code, body = post('/lsp/close-stuck', {})
check(code == 200 and closes == [(CH, True)], 'asked again soon after: said closing, not closed twice')
closes.clear()
with g.lock:
    g.stuck_closed.clear()
lsp_state['asked'] = 'NoSignatureRequired'
code, body = post('/lsp/close-stuck', {})
check(code == 409 and closes == [], 'control: nothing waits for a signature, so no close by force')
lsp_state['asked'] = 'SignatureRequired'
code, body = post('/lsp/close-stuck', {}, device='dev-b')
check(code == 409 and closes == [], 'another device, while this one holds the signer: refused')
code, body = post('/lsp/close-stuck', {}, auth=False)
check(code == 401, 'no token: refused')
# Closed by force already (a brought channel): its tenant still sees the request for about a minute.
lsp_state['name'] = 'ShuttingDown'
code, body = post('/lsp/close-stuck', {})
check(code == 200 and body == {'closing': True} and closes == [], 'the LSP closes it already: said closing, not asked again')
lsp_state.update(name='ChannelReady', open=False)
code, body = post('/lsp/close-stuck', {})
check(code == 200 and body == {'closing': True} and closes == [], 'closed already: said closing')
lsp_state['open'] = True

# What /lsp/backup/get tells a device about to bring it here.
os.makedirs(g.BACKUPS, exist_ok=True)
json.dump({'version': 3, 'iv': 'aXY=', 'ciphertext': 'Yw==', 'access_hash': hashlib.sha256(bytes.fromhex(ACCESS)).hexdigest()},
          open(g.backup_path(T), 'w'))
code, body = post('/lsp/backup/get', {'tenant_id': T, 'access': ACCESS}, auth=False)
check(code == 200 and body['version'] == 3 and body['in_use'] is True and body['settling'] is True,
      f'in use on another device, a payment in it ({body})')
with g.lock:
    g.leases.pop(T, None)
lsp_state['tlcs'] = []
code, body = post('/lsp/backup/get', {'tenant_id': T, 'access': ACCESS}, auth=False)
check(body['in_use'] is False and body['settling'] is False, 'control: no device signs it, nothing in it')
code, body = post('/lsp/backup/get', {'tenant_id': T, 'access': '22' * 32}, auth=False)
check(code == 403 and 'in_use' not in body, 'without the access code it says nothing')

# A call refused for its bye does not hold the signer: another device says hello at once.
check(post('/lsp/hello', {'backup_version': 3})[0] == 200, 'dev-a says hello')
post('/lsp/bye', {'token': 'tok', 'device': 'dev-a'}, auth=False)
code, body = post('/lsp/rpc', {'jsonrpc': '2.0', 'id': 1, 'method': 'get_channel_signing_status', 'params': [{}]})
check(code == 409 and body['error']['code'] == -32005, "dev-a's late call is refused for its bye")
check(post('/lsp/hello', {'backup_version': 3}, device='dev-b')[0] == 200, 'and dev-b takes the signer at once')
srv.shutdown()
print('all passed')
