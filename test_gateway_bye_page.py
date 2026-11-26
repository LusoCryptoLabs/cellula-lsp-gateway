"""A page's bye ends only that page's hello (gateway.py).
On a reload the page that goes says bye with a beacon, and the page that comes says hello with the
same tenant and device: the beacon reached the gateway after the new page's hello, which it undid, so
the new page's next calls were refused ("this page said bye: say hello again", 409) and its tenant was
evicted at the LSP until its next hello. Each page names itself in hello and bye now, and a bye from a
page other than the one greeted last is let go. The LSP is a stand-in. Run: python3 test_gateway_bye_page.py
(TEST_PORT picks the port; 0, any free one, by default)."""
import json, os, sys, tempfile, threading, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'))
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

g.save = lambda: None
evicted = []
g.operator = lambda method, params: (evicted.append(method) if method == 'lsp_evict_tenant' else None) or {'runtime_status': 'hot'}
g.lsp = lambda body, token: {'jsonrpc': '2.0', 'id': 1, 'result': {}}
g.live_tenants = lambda: {T}
T = 'cd' * 32
g.tenants['tok'] = T


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what)
    if not cond:
        sys.exit(1)


srv = g.ThreadingHTTPServer(('127.0.0.1', int(os.environ.get('TEST_PORT', '0'))), g.Handler)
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
bye = lambda page=None: post('/lsp/bye', {'token': 'tok', 'device': 'dev', **({'page': page} if page else {})}, auth=False)

# A reload: page A was here, page B says hello, then A's beacon arrives.
check(post('/lsp/hello', {'backup_version': 0, 'page': 'A'})[0] == 200, 'page A says hello')
check(post('/lsp/hello', {'backup_version': 0, 'page': 'B'})[0] == 200, 'page B, the reload, says hello')
n = evicted.count('lsp_evict_tenant')
check(bye('A')[0] == 200, "page A's late bye is answered")
code, body = call()
check(code == 200, f"page B's next call goes on (was 409 -32005): {code} {body}")
check(evicted.count('lsp_evict_tenant') == n, 'and its tenant was not evicted')
with g.lock:
    check(T in g.present, 'page B is still counted here')
# Page B's own bye is a bye.
bye('B')
code, body = call()
check(code == 409 and body['error']['code'] == -32005 and evicted.count('lsp_evict_tenant') == n + 1, "page B's own bye ends it, as before")
# A hidden page says bye and hello again: its own bye, then its own hello.
post('/lsp/hello', {'backup_version': 0, 'page': 'B'})
bye('B')
check(call()[0] == 409, 'the same page hidden: its bye counts')
check(post('/lsp/hello', {'backup_version': 0, 'page': 'B'})[0] == 200 and call()[0] == 200, 'and back: its hello again')
# Pages from before this change name no page: their bye is a bye, whatever page was greeted.
bye()
check(call()[0] == 409, 'a bye with no page counts, as before')
post('/lsp/hello', {'backup_version': 0})
bye('A')
check(call()[0] == 409, 'after a hello with no page, any bye counts, as before')
# The control: without the page in the bye, the reload's late beacon undoes the new hello (the bug).
post('/lsp/hello', {'backup_version': 0, 'page': 'C'})
bye()
check(call()[0] == 409, 'control: a late bye that names no page still refuses the new page')
srv.shutdown()
print("a page's bye ends only that page's hello")
