"""A signature's answer brings the channel's next signing request (gateway.py next_request): read
at once, or once the tenant's next change comes within the page's x-next-wait-ms; nothing for a page
that does not ask for it. The LSP and its changes are stand-ins here.
Run: python3 test_gateway_next_request.py"""
import json, os, sys, tempfile, threading, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'))
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402
import tenant_events  # noqa: E402

g.save = lambda: None
g.live_lately = lambda: None
T = 'a' * 64
g.tenants['toka'] = T
CH = '0x' + 'ab' * 32
NONE = {'channel_id': CH, 'status': {'type': 'NoSignatureRequired'}}
ASKED = {'channel_id': CH, 'status': {'type': 'SignatureRequired', 'request_id': '0x' + '01' * 32}}
lsp_said = {'status': NONE}
reads = []


def lsp(body, token):
    if body['method'] == 'submit_channel_signature':
        return {'jsonrpc': '2.0', 'id': body.get('id'), 'result': 'Applied'}
    if body['method'] == 'get_channel_signing_status':
        reads.append((time.monotonic(), body['params'][0]['channel_id'], token))
        return {'jsonrpc': '2.0', 'id': body.get('id'), 'result': lsp_said['status']}
    return {'jsonrpc': '2.0', 'id': body.get('id'), 'result': {}}


g.lsp = lsp


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what)
    if not cond:
        sys.exit(1)


srv = g.ThreadingHTTPServer(('127.0.0.1', 0), g.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f'http://127.0.0.1:{srv.server_address[1]}'


def submit(wait_ms=None):
    headers = {'content-type': 'application/json', 'authorization': 'Bearer toka', 'x-device': 'dev-a'}
    if wait_ms is not None:
        headers['x-next-wait-ms'] = str(wait_ms)
    req = urllib.request.Request(base + '/lsp/rpc', json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'submit_channel_signature',
                                 'params': [{'channel_id': CH, 'request_id': '0x02', 'partial_signature': '0x' + '00' * 32}]}).encode(), headers)
    t0 = time.monotonic()
    body = json.loads(urllib.request.urlopen(req).read())
    return body, time.monotonic() - t0


body, took = submit()
check(body == {'jsonrpc': '2.0', 'id': 1, 'result': 'Applied'} and not reads, 'a page that does not ask: the answer as before, nothing read')

lsp_said['status'] = ASKED
body, took = submit(200)
check(body.get('next_status', {}).get('result') == ASKED and took < 0.15, 'the next request already made: in the answer, at once')
check(reads[-1][1:] == (CH, 'toka'), "read with the tenant's own token, for that channel")

# Not made yet and nothing heard: one read, the answer at once, saying none.
lsp_said['status'] = NONE
n = len(reads)
body, took = submit(200)
check(body['next_status']['result'] == NONE and len(reads) == n + 1 and took < 0.15, 'nothing heard: read once, at once')

g.activity = tenant_events.Activity('http://127.0.0.1:9', 'x', lambda *a: None)
g.activity.live = True


def made_later():
    lsp_said['status'] = ASKED
    g.activity.bump(T)


lsp_said['status'] = NONE
threading.Timer(0.025, made_later).start()
body, took = submit(200)
check(body['next_status']['result'] == ASKED and 0.02 < took < 0.1, 'made 25 ms later: read again on its change, and in the answer')
check(20 <= body.get('served_ms', -1) <= took * 1000 + 5, f"and how long it was served here, the wait included ({body.get('served_ms')} ms)")

lsp_said['status'] = NONE
body, took = submit(30)
check(body['next_status']['result'] == NONE and 0.025 < took < 0.1, 'not made within the wait the page asks: none, after it')

body, took = submit(5000)
check(g.NEXT_WAIT_MAX_MS == 50 and 0.045 < took < 0.15, f'the wait is capped at {g.NEXT_WAIT_MAX_MS} ms whatever the page asks ({took:.2f} s)')

lsp_said['status'] = NONE
threading.Timer(0.12, made_later).start()
body, took = submit(200)
check(body['next_status']['result'] == NONE and took < 0.1, 'control: made past the cap, not waited for')
time.sleep(0.1)
lsp_said['status'] = NONE

g.activity.live = False
body, took = submit(200)
check(body['next_status']['result'] == NONE and took < 0.1, 'changes not heard: read once, no wait')
srv.shutdown()
print('all passed')
