"""A signature with its backup in one request (gateway.py sign): the backup is kept before the
signature reaches the LSP, a backup refused sends nothing on, and the answer is the signature's as
/rpc gives it, beside the version kept. The LSP is a stand-in here.
Run: python3 test_gateway_sign.py"""
import http.client, json, os, sys, tempfile, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'), GATEWAY_HTTP11='1')
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

g.save = lambda: None
g.live_lately = lambda: None
g.funded_tenants = lambda: None
T = 'a' * 64
g.tenants['toka'] = T
CH = '0x' + 'ab' * 32
OWNER = '0x' + '11' * 32
ACCESS_HASH = '5e' * 32
NEXT = {'channel_id': CH, 'status': {'type': 'SignatureRequired', 'request_id': '0x' + '01' * 32}}
heard = []  # (method, the backup's version on disk when the LSP heard it)
fail = {'submit': False}


def lsp(body, token):
    saved = g.backup_load(T)
    heard.append((body['method'], saved and saved['version']))
    if body['method'] == 'submit_channel_signature':
        if fail['submit']:
            raise OSError('the LSP did not answer')
        return {'jsonrpc': '2.0', 'id': body.get('id'), 'result': 'Applied'}
    if body['method'] == 'get_channel_signing_status':
        return {'jsonrpc': '2.0', 'id': body.get('id'), 'result': NEXT}
    return {'jsonrpc': '2.0', 'id': body.get('id'), 'result': {}}


g.lsp = lsp


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what)
    if not cond:
        sys.exit(1)


srv = g.ThreadingHTTPServer(('127.0.0.1', 0), g.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
conn = http.client.HTTPConnection('127.0.0.1', srv.server_address[1])


def post(path, body, device='dev-a', token='toka', more=None):
    headers = {'content-type': 'application/json', 'x-device': device, **({'authorization': 'Bearer ' + token} if token else {}), **(more or {})}
    conn.request('POST', '/lsp' + path, json.dumps(body), headers)
    r = conn.getresponse()
    return r.status, json.loads(r.read())


def signature(rid='0x02'):
    return {'jsonrpc': '2.0', 'id': 7, 'method': 'submit_channel_signature',
            'params': [{'channel_id': CH, 'request_id': rid, 'partial_signature': '0x' + '00' * 32}]}


def backup(version, text='Y2lwaGVy'):
    return {'version': version, 'iv': 'aXY=', 'ciphertext': text, 'owner': OWNER, 'access_hash': ACCESS_HASH}


with g.lock:
    g.present[T] = time.monotonic()

status, body = post('/sign', {'backup': backup(1), 'rpc': signature()})
check(status == 200 and body == {'backup_version': 1, 'answer': {'jsonrpc': '2.0', 'id': 7, 'result': 'Applied'}}, 'the signature\'s answer, beside the version kept')
check(heard == [('submit_channel_signature', 1)], 'the LSP heard the signature once the backup was on disk')
check(g.backup_load(T)['access_hash'] == ACCESS_HASH, 'kept as /backup/put keeps it, with its access hash')

# The same connection, kept alive: the next request's answer is its own, not wrapped.
status, body = post('/rpc', signature('0x03'))
check(status == 200 and body == {'jsonrpc': '2.0', 'id': 7, 'result': 'Applied'}, 'the next request on the connection answered plain')

status, body = post('/sign', {'backup': backup(2), 'rpc': signature('0x04')}, more={'x-next-wait-ms': '30'})
check(status == 200 and body['backup_version'] == 2 and body['answer'].get('next_status', {}).get('result') == NEXT, 'the next request comes in the answer, as from /rpc')

heard.clear()
status, body = post('/sign', {'backup': backup(2, 'b3RoZXI='), 'rpc': signature('0x05')})
check(status == 409 and 'backup_version' not in body and 'not newer' in body['error'], 'a backup not newer: refused')
check(heard == [], 'and its signature not sent on')

status, body = post('/sign', {'backup': backup(2, 'Y2lwaGVy'), 'rpc': signature('0x04')})
check(status == 200 and body['backup_version'] == 2, 'the same copy again (its answer lost): kept already, the signature sent')
# Only the very same bytes: another seal of that version (another device, another iv) is refused.
heard.clear()
status, body = post('/sign', {'backup': {**backup(2, 'Y2lwaGVy'), 'iv': 'b3RoZXI='}, 'rpc': signature('0x05')})
check(status == 409 and heard == [], 'the same version and text under another iv: refused, nothing sent')
status, body = post('/backup/put', {**backup(2, 'Y2lwaGVy'), 'iv': 'b3RoZXI='})
check(status == 409, 'and the same at /backup/put')

status, body = post('/sign', {'backup': backup(3), 'rpc': signature('0x06')}, device='dev-b')
check(status == 409 and 'another device' in body['error'] and g.backup_load(T)['version'] == 2, 'another device signs: nothing kept')
check(heard == [], 'nothing sent on for it')

status, body = post('/sign', {'backup': backup(3), 'rpc': {**signature(), 'method': 'send_payment'}})
check(status == 400 and g.backup_load(T)['version'] == 2, 'only a signature goes this way')

fail['submit'] = True
status, body = post('/sign', {'backup': backup(3), 'rpc': signature('0x07')})
check(status == 500 and body.get('backup_version') == 3 and 'error' in body['answer'], 'the LSP failing after the backup is kept: the version is said all the same')
fail['submit'] = False

# A page that said bye takes nothing, the lease neither: the device it is brought to keeps its copy.
with g.lock:
    g.present.pop(T, None)
    g.left[T] = time.monotonic()
g.leases.pop(T, None)
heard.clear()
status, body = post('/sign', {'backup': backup(4), 'rpc': signature('0x08')})
check(status == 409 and 'bye' in body.get('error', '') and heard == [] and g.backup_load(T)['version'] == 3, 'said bye: nothing kept, nothing sent')
status, body = post('/backup/put', backup(4), device='dev-b')
check(status == 200, 'and another device keeps its copy at once')

status, body = post('/sign', {'backup': backup(5), 'rpc': signature()}, token='nobody')
check(status == 401 and 'backup_version' not in body, 'an unknown token: refused')
srv.shutdown()
print('all passed')
