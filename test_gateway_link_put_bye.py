"""A pay link put after the bye wakes nothing (gateway.py, /lsp/link/put). A put
reads each invoice from the tenant, which wakes it at the LSP. One still on its way when the page
left woke the tenant after the bye's eviction, and the next payment went to a signer that was gone
instead of being held. Now a put is refused after the bye, as a call at /rpc is, and the tenant is
put to sleep again when the bye comes while the put reads. The LSP is a stand-in.
Run: python3 test_gateway_link_put_bye.py"""
import json, os, sys, tempfile, threading, time, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'))
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

T = 'ab' * 32
CHANNEL = '0x' + 'c1' * 32
HASH = '0x' + '11' * 32
reads, evicted = [], []
gate = threading.Event()
gate.set()


def operator(method, params):
    if method == 'lsp_list_tenants':
        return {'tenants': [{'tenant_id': T, 'private_channel_id': CHANNEL, 'runtime_status': 'cold'}]}
    if method == 'parse_invoice':
        data = {'payment_hash': HASH, 'timestamp': hex(int(time.time() * 1000)),
                'attrs': [{'expiry_time': hex(7 * 86400)}, {'payee_public_key': '02' + '44' * 32}]}
        return {'invoice': {'amount': hex(5 * 10**8), 'data': data}}
    if method in ('lsp_get_invoice', 'get_invoice'):
        # The read that wakes the tenant at the LSP.
        reads.append(method)
        gate.wait(5)
        return {'status': 'Open'}
    if method == 'lsp_evict_tenant':
        evicted.append(params['tenant_id'])
    return {'runtime_status': 'hot'}


g.operator = operator
g.lsp_api = lambda: 'old'
g.channel_token = lambda channel: None
g.live_tenants = lambda: {T}
g.save = lambda: None
g.links_save = lambda: None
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


put = lambda: post('/lsp/link/put', {'invoices': ['inv-1']})
hello = lambda: post('/lsp/hello', {'backup_version': 0})
bye = lambda: post('/lsp/bye', {'token': 'tok', 'device': 'dev'}, auth=False)
here = lambda: T in g.present

check(hello()[0] == 200, 'hello')
code, body = put()
check(code == 200 and body.get('invoices') == 1 and len(reads) == 1 and evicted == [], 'a put while here reads its invoice and keeps the tenant')

# A put already reading when the bye comes: once it ends, the tenant is put to sleep again.
hello()
gate.clear()
slow = threading.Thread(target=put)
slow.start()
time.sleep(0.3)
bye()
byes = len(evicted)
gate.set()
slow.join()
check(len(evicted) == byes + 1 and not here(), 'a put that outlived its bye: evicted again, not counted here')
# The control: a put that ends with no bye in between evicts nothing.
hello()
before = len(evicted)
check(put()[0] == 200 and len(evicted) == before and here(), 'control: a put with no bye in between keeps it here')

# A put that comes after the bye: refused, and nothing is read from the tenant.
bye()
n = len(reads)
code, body = put()
check(code == 409 and 'bye' in body.get('error', '') and len(reads) == n, 'a late put after the bye is refused and wakes nothing')
check(hello()[0] == 200 and put()[0] == 200 and len(reads) == n + 1, 'after hello again it goes on')
# The control: with no quiet time the late put reads the tenant, which wakes it.
g.BYE_QUIET = 0
bye()
n = len(reads)
check(put()[0] == 200 and len(reads) == n + 1, 'control: with no quiet time the late put reads the tenant')
srv.shutdown()
print('a pay link put after the bye wakes nothing')
