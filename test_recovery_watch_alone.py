"""The recovery watch alone (recovery-watch.py, for mainnet): its answers over HTTP, and a look that
reads the wallet's cells from a node, told once per recovery. The node is a local server answering
get_cells, and the push service a function that records what it was sent, so nothing leaves this
machine. Run: python3 test_recovery_watch_alone.py"""
import importlib.util, json, os, sys, tempfile, threading, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
LOCK = '0x' + '8f' * 32
TYPE_ID = '0x00000000000000000000000000000000000000000000000000545950455f4944'
ACCOUNT = '0x3d7daf75d71103217998f85492c25fee20e44a8bee3e9ca52457a5a17a48ba1f'  # the type id below, hashed
SETTINGS_TYPE = {'code_hash': TYPE_ID, 'hash_type': 'type', 'args': '0x' + '33' * 32}
SUB = {'endpoint': 'https://fcm.googleapis.com/fcm/send/abc', 'keys': {'p256dh': 'BAABAgMEBQYHCAkKCwwNDg8QERITFBUWFxgZGhscHR4fICEiIyQlJicoKSorLC0uLzAxMjM0NTY3ODk6Ozw9Pj8', 'auth': 'AAECAwQFBgcICQoLDA0ODw'}}
chain = {'root': None}
asked = []


def settings(root):
    head = '01' + '01' + '01' + '00' * 7 + '0d'
    pending = ('01' + root[2:]) if root else '00' * 33
    return '0x' + head + pending + '01' + '00' * 61 + '01' + '00' * 61


class Node(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers['content-length'])))
        asked.append(req['params'][0]['script'])
        cells = [{'output': {'type': SETTINGS_TYPE}, 'output_data': settings(chain['root'])}]
        data = json.dumps({'jsonrpc': '2.0', 'id': 1, 'result': {'objects': cells}}).encode()
        self.send_response(200)
        self.send_header('content-length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


node = ThreadingHTTPServer(('127.0.0.1', 0), Node)
threading.Thread(target=node.serve_forever, daemon=True).start()
os.environ.update(CKB_RPC=f'http://127.0.0.1:{node.server_port}/', ACCOUNT_LOCK_CODE_HASH=LOCK, WATCH_STATE=os.path.join(tmp, 'watch.json'))
sys.path.insert(0, HERE)
spec = importlib.util.spec_from_file_location('alone', os.path.join(HERE, 'recovery-watch.py'))
w = importlib.util.module_from_spec(spec)
spec.loader.exec_module(w)
import recovery_watch as rw  # noqa: E402
import webpush  # noqa: E402

w.vapid = webpush.load_vapid(os.path.join(tmp, 'vapid.pem'))
sent = []
w.watch.send = lambda sub, message: (sent.append((sub['endpoint'], message)), 201)[1]
server = w.Server(('127.0.0.1', 0), w.Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f'http://127.0.0.1:{server.server_port}'


def call(path, body=None, ip='203.0.113.7'):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data, {'content-type': 'application/json', 'x-real-ip': ip})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what)
    if not cond:
        sys.exit(1)


look = lambda: w.watch.look(ACCOUNT, rw.settings_cells(w.CKB_RPC, w.ACCOUNT_LOCK, ACCOUNT))

check(call('/health') == (200, {'ok': True, 'watching': 0}), 'health, nothing watched')
s, k = call('/push/key')
check(s == 200 and len(webpush.unb64u(k['key'])) == 65, 'the VAPID key a page subscribes with')
check(call('/recovery/watch', {'account': 'nope', 'subscription': SUB})[0] == 400, 'a wallet id that is not one is refused')
check(call('/recovery/watch', {'account': ACCOUNT, 'subscription': {**SUB, 'endpoint': 'https://evil.example/x'}})[0] == 400, 'a push service not known is refused')
check(call('/recovery/watch', {'account': ACCOUNT, 'subscription': {**SUB, 'keys': {'p256dh': 'x' * 2000, 'auth': SUB['keys']['auth']}}})[0] == 400, 'a key that is not a P-256 key is refused')
check(call('/recovery/watch', {'account': ACCOUNT, 'subscription': {**SUB, 'endpoint': SUB['endpoint'] + 'a' * 600}})[0] == 400, 'an endpoint longer than 512 characters is refused')
check(call('/recovery/watch', {'account': ACCOUNT, 'subscription': SUB, 'proof': '00' * 200})[0] == 403, 'a proof that is not the wallet passkey is refused')
check(call('/recovery/watch', {'account': ACCOUNT, 'subscription': SUB}) == (200, {'watching': True, 'owner': False}), 'a browser asks to be told')
check(call('/health')[1]['watching'] == 1 and json.load(open(w.STATE))[ACCOUNT]['subs'][0]['endpoint'] == SUB['endpoint'], 'kept on disk')

check(look() == 0 and not sent, 'no recovery: nothing sent')
check(asked[-1] == {'code_hash': LOCK, 'hash_type': 'type', 'args': ACCOUNT}, 'the node is asked for the cells under that wallet')
chain['root'] = '0x' + 'a1' * 32
check(look() == 1 and len(sent) == 1 and sent[0][1]['title'] == 'A recovery of your wallet started', 'a recovery pending: told')
check(look() == 0 and len(sent) == 1, 'the same recovery: not told again')
# A push that did not land is asked again the next round, and only that one.
fails = {'n': 1}
def once_failing(sub, message):
    if fails['n']:
        fails['n'] -= 1
        return 500
    sent.append((sub['endpoint'], message))
    return 201
w.watch.send = once_failing
chain['root'] = '0x' + 'c3' * 32
check(look() == 1 and len(sent) == 1, 'a new recovery, its push refused by the service: not counted as told')
check(look() == 1 and len(sent) == 2, 'asked again the next round, and told')
check(look() == 0 and len(sent) == 2, 'then not again')
w.watch.send = lambda sub, message: (sent.append((sub['endpoint'], message)), 201)[1]
chain['root'] = None
look()
chain['root'] = '0x' + 'b2' * 32
check(look() == 1 and len(sent) == 3, 'a later recovery: told again')

check(call('/recovery/watch', {'account': ACCOUNT, 'off': True, 'endpoint': SUB['endpoint']}) == (200, {'watching': False}), 'the browser asks to stop')
check(call('/health')[1]['watching'] == 0, 'nothing watched once its last browser left')

codes = [call('/recovery/watch', {'account': ACCOUNT, 'subscription': SUB}, ip='198.51.100.9')[0] for _ in range(12)]
check(codes.count(200) == rw.PER_CLIENT and codes[-1] == 429, 'ten asks a minute from one client')
check(call('/recovery/watch', {'account': ACCOUNT, 'subscription': SUB}, ip='198.51.100.10')[0] == 200, 'another client still asks')
# IPv6: a /64 is one client, whichever of its addresses asks; the next /64 is another.
v6 = [call('/recovery/watch', {'account': ACCOUNT, 'subscription': SUB}, ip=f'2001:db8:1:2::{i:x}')[0] for i in range(12)]
check(v6.count(200) == rw.PER_CLIENT and v6[-1] == 429, 'the addresses of one IPv6 /64 are one client')
check(call('/recovery/watch', {'account': ACCOUNT, 'subscription': SUB}, ip='2001:db8:1:3::1')[0] == 200, 'the next /64 is another client')
check(rw.client_key('::ffff:198.51.100.9') == '198.51.100.9' and rw.client_key('203.0.113.7') == '203.0.113.7', 'IPv4, plain or mapped, as is')
print('all ok')
