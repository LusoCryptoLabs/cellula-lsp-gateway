"""A recovery under way is told outside the app (gateway.py, /lsp/recovery/watch):
the gateway watches a wallet's settings cell for the browsers that asked, and pushes
once per recovery pending there. The chain is a list of cells given to the look, and the push
service a function that records what it was sent, so nothing leaves this machine.
Run: python3 test_gateway_recovery_watch.py"""
import json, os, sys, tempfile, threading, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'))
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

TYPE_ID = '0x00000000000000000000000000000000000000000000000000545950455f4944'
SETTINGS_TYPE = {'code_hash': TYPE_ID, 'hash_type': 'type', 'args': '0x' + '33' * 32}
ACCOUNT = '0x3d7daf75d71103217998f85492c25fee20e44a8bee3e9ca52457a5a17a48ba1f'  # its hash, from CCC
SUB = {'endpoint': 'https://fcm.googleapis.com/fcm/send/abc', 'keys': {'p256dh': 'BAABAgMEBQYHCAkKCwwNDg8QERITFBUWFxgZGhscHR4fICEiIyQlJicoKSorLC0uLzAxMjM0NTY3ODk6Ozw9Pj8', 'auth': 'AAECAwQFBgcICQoLDA0ODw'}}
sent = []
codes = {}
g.send_push = lambda sub, message: (sent.append((sub['endpoint'], message)), codes.get(sub['endpoint'], 201))[1]
g.push_save = lambda: None


def settings(root=None):
    head = '01' + '01' + '01' + '00' * 7 + '0d'  # version, thresholds, the delay
    pending = ('01' + root[2:]) if root else '00' * 33
    return '0x' + head + pending + '01' + '00' * 61 + '01' + '00' * 61


def cells(root=None):
    # The settings cell, and a token under the same lock that the look must pass over.
    token = {'output': {'type': {'code_hash': '0x' + '55' * 32, 'hash_type': 'type', 'args': '0x' + '66' * 32}}, 'output_data': settings('0x' + '99' * 32)}
    return [token, {'output': {'type': SETTINGS_TYPE}, 'output_data': settings(root)}]


R1, R2 = '0x' + 'a1' * 32, '0x' + 'b2' * 32


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what)
    if not cond:
        sys.exit(1)


# A script's hash, as CCC gives it.
check(g.script_hash(TYPE_ID, 'type', '0x' + '33' * 32) == ACCOUNT, 'a type id script hash matches CCC')
check(g.script_hash(TYPE_ID, 'type', '0x' + '01' * 32) == '0x946f717cf6324bcd09ebfbdfabab3cd41d49d6b2091f4c529d58ea3aa8356b5b', 'another')
check(g.script_hash('0x' + '11' * 32, 'type', '0x' + 'ab' * 32) == '0x7d6a04b2887f53b7b594d5d2f9b305b908244e51d7d02f253a89d29cf61a870a', 'a lock')
check(g.pending_root(settings(R1)) == R1 and g.pending_root(settings()) is None and g.pending_root('0x01') is None, 'the pending root read from settings data')

# The look: told once per recovery, and only those who asked.
check(g.recovery_look(ACCOUNT, cells(R1)) == 0, 'nobody asked: nobody told')
g.recovery_watch_put(ACCOUNT, SUB)
check(g.recovery_look(ACCOUNT, cells()) == 0 and not sent, 'no recovery: nothing sent')
check(g.recovery_look(ACCOUNT, cells(R1)) == 1 and len(sent) == 1, 'a recovery pending: told')
check(sent[0][1]['title'] == 'A recovery of your wallet started' and sent[0][1]['url'] == '/', 'with what to do, opening the wallet')
check(g.recovery_look(ACCOUNT, cells(R1)) == 0 and len(sent) == 1, 'the same recovery: not told again')
check(g.recovery_look(ACCOUNT, cells(R2)) == 1 and len(sent) == 2, 'another recovery: told again')
check(g.recovery_look(ACCOUNT, cells()) == 0, 'stopped: nothing to tell')
check(g.recovery_look(ACCOUNT, cells(R2)) == 1 and len(sent) == 3, 'started again after a stop: told')
# The control: another account's settings cell under the lock is not this account's recovery.
other = [{'output': {'type': {**SETTINGS_TYPE, 'args': '0x' + '44' * 32}}, 'output_data': settings(R1)}]
g.recovery_look(ACCOUNT, cells())
check(g.recovery_look(ACCOUNT, other) == 0, "another wallet's recovery is not this one's")

# The same new passkey asked again after a stop no look saw (asked 16 and 5 blocks after the
# stop, within one round of looks). The node gives each cell with its out point
# and block, as get_cells does: each ask is a new settings cell, so it is told, once.
def at_block(tx, block, root=None):
    return [{'block_number': hex(block), 'out_point': {'tx_hash': '0x' + tx * 32, 'index': '0x0'},
             'output': {'type': SETTINGS_TYPE}, 'output_data': settings(root)}]


g.push['recovery'][ACCOUNT] = {'subs': [dict(SUB)], 'root': None}
n = len(sent)
check(g.recovery_look(ACCOUNT, at_block('c4', 100, R1)) == 1 and len(sent) == n + 1, 'a recovery asked: told')
check(g.recovery_look(ACCOUNT, at_block('c4', 100, R1)) == 0 and len(sent) == n + 1, 'the same ask: not told again')
# Stopped at block 108, which no look saw, then asked again for the same new passkey.
check(g.recovery_look(ACCOUNT, at_block('2b', 116, R1)) == 1 and len(sent) == n + 2, 'asked again after a stop no look saw: told')
check(g.recovery_look(ACCOUNT, at_block('2b', 116, R1)) == 0 and len(sent) == n + 2, 'and told once')
check(g.recovery_look(ACCOUNT, at_block('c4', 100, R1)) == 0 and len(sent) == n + 2, 'a node behind, with the first ask: not told again')
check(g.recovery_look(ACCOUNT, at_block('8a', 121)) == 0, 'stopped, and seen')
check(g.recovery_look(ACCOUNT, at_block('2b', 116, R1)) == 0 and len(sent) == n + 2, 'a node behind, with the ask before that stop: not told again')
check(g.recovery_look(ACCOUNT, at_block('91', 126, R1)) == 1 and len(sent) == n + 3, 'asked again after a stop seen: told')
g.recovery_look(ACCOUNT, [])
check(g.recovery_look(ACCOUNT, at_block('91', 126, R1)) == 0 and len(sent) == n + 3, 'a look whose node gave no settings cell: not told again')

# A push service that says the subscription is gone: dropped.
codes[SUB['endpoint']] = 410
g.recovery_look(ACCOUNT, cells(R1))
check(g.push['recovery'][ACCOUNT]['subs'] == [], 'a subscription the push service dropped is dropped')
codes.clear()

# A browser whose push fails outright does not keep the next from being told.
two = [{**SUB, 'endpoint': 'https://fcm.googleapis.com/fcm/send/broken'}, {**SUB, 'endpoint': 'https://fcm.googleapis.com/fcm/send/fine'}]
g.push['recovery'][ACCOUNT] = {'subs': two, 'root': None}
before = len(sent)
real = g.send_push
def flaky(sub, message):
    if sub['endpoint'].endswith('broken'):
        raise RuntimeError('cannot encrypt')
    return real(sub, message)
g.send_push = flaky
check(g.recovery_look(ACCOUNT, cells(R1)) == 2 and sent[-1][0].endswith('fine') and len(sent) == before + 1, 'one push failing, the next still sent')
g.send_push = real

# Bounds: three browsers a wallet. One not shown to be the holder's only takes a free place, so
# nobody can push the holder's browsers out; the holder's takes the place of
# one that is not.
g.push['recovery'].pop(ACCOUNT, None)
at = lambda i: {**SUB, 'endpoint': f'https://fcm.googleapis.com/fcm/send/{i}'}
taken = [g.recovery_watch_put(ACCOUNT, at(i)) for i in range(5)]
ends = lambda: [s['endpoint'][-1] for s in g.push['recovery'][ACCOUNT]['subs']]
check(taken == [True, True, True, False, False] and ends() == ['0', '1', '2'], "three browsers a wallet; a fourth not the holder's is refused")
check(g.recovery_watch_put(ACCOUNT, at(0)), 'one already there is refreshed')
check(g.recovery_watch_put(ACCOUNT, at(5), owner=True) and ends() == ['2', '0', '5'], "the holder's browser takes the place of the oldest that is not")
check(not g.recovery_watch_put(ACCOUNT, at(6)) and '5' in ends(), "and nobody else's ask pushes it out")
g.recovery_watch_put(ACCOUNT, at(7), owner=True)
g.recovery_watch_put(ACCOUNT, at(8), owner=True)
check(g.recovery_watch_put(ACCOUNT, at(9), owner=True) and ends() == ['7', '8', '9'], "the holder's own, when all are, the oldest first")
g.push['recovery'].clear()
g.RECOVERY_WATCH_ALL = 3
A, B, C, D = ('0x' + c * 64 for c in 'abcd')
g.recovery_watch_put(A, SUB, owner=True)
for a in (B, C):
    g.recovery_watch_put(a, SUB)
g.recovery_watch_put(D, SUB)
check(set(g.push['recovery']) == {A, C, D}, "full: a wallet with no holder's browser leaves first, though the holder's is older")
g.recovery_watch_put(C, SUB)  # C opened again
g.recovery_watch_put(B, SUB)
check(set(g.push['recovery']) == {A, C, B}, 'then the one not refreshed longest')
g.recovery_watch_off(A, SUB['endpoint'])
check(A not in g.push['recovery'], 'turned off: its last browser gone, the wallet too')
g.push['recovery'].clear()
g.RECOVERY_WATCH_ALL = 2000

# Over HTTP: what is taken, and from whom.
srv = g.ThreadingHTTPServer(('127.0.0.1', 0), g.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = f'http://127.0.0.1:{srv.server_address[1]}/lsp/recovery/watch'


def post(body, ip='203.0.113.7'):
    req = urllib.request.Request(url, json.dumps(body).encode(), {'content-type': 'application/json', 'x-real-ip': ip})
    try:
        return urllib.request.urlopen(req).status
    except urllib.error.HTTPError as e:
        return e.code


# The chain: the wallet's settings cell names one passkey, made here.
import base64, hashlib
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils
key = ec.generate_private_key(ec.SECP256R1())
pub = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)[1:]
key_hash = hashlib.blake2b(pub, digest_size=32, person=b'ckb-default-hash').digest()[:20].hex()


def with_key(root=None):
    # n_auth at byte 44 (hex offset 2 + 88), then the record: algo 0xFE and the key's blake160.
    data = settings(root)
    at = 2 + 90
    return data[:at] + 'fe' + key_hash + data[at + 42:]


g.settings_cells = lambda a: [{'output': {'type': SETTINGS_TYPE}, 'output_data': with_key()}] if a == ACCOUNT else []


def proof(endpoint, account=ACCOUNT, signer=key, rp='wallet.testnet.cellula.id', flags=0x05, origin='https://wallet.testnet.cellula.id'):
    auth = hashlib.sha256(rp.encode()).digest() + bytes([flags]) + bytes([0, 0, 0, 1])
    challenge = base64.urlsafe_b64encode(g.rw.proof_challenge(account, endpoint)).rstrip(b'=').decode()
    client = json.dumps({'type': 'webauthn.get', 'challenge': challenge, 'origin': origin}).encode()
    r, s_ = utils.decode_dss_signature(signer.sign(auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256())))
    field = len(auth).to_bytes(2, 'big') + auth + len(client).to_bytes(2, 'big') + client + pub + r.to_bytes(32, 'big') + s_.to_bytes(32, 'big')
    return field.hex()


data = bytes.fromhex(with_key()[2:])
check(g.rw.passkey_hashes(data) == {key_hash}, 'the passkey read from the settings data')
check(g.rw.proof_ok(ACCOUNT, 'e', proof('e'), data, g.RECOVERY_RP_IDS, g.RECOVERY_ORIGINS), "a proof from the wallet's passkey holds")
# The testnet wallet also runs at app.testnet.cellula.id.
APP = 'https://app.testnet.cellula.id'
check(g.rw.proof_ok(ACCOUNT, 'e', proof('e', origin=APP), data, g.RECOVERY_RP_IDS, g.RECOVERY_ORIGINS), 'from the app host, a wallet made on the first host (related origins): holds')
check(g.rw.proof_ok(ACCOUNT, 'e', proof('e', rp='app.testnet.cellula.id', origin=APP), data, g.RECOVERY_RP_IDS, g.RECOVERY_ORIGINS), 'from the app host, a wallet made there: holds')
check(g.rw.proof_ok(ACCOUNT, 'e', proof('e', rp='testnet.cellula.id', origin=APP), data, g.RECOVERY_RP_IDS, g.RECOVERY_ORIGINS), 'from the app host, an older wallet: holds')
check(not g.rw.proof_ok(ACCOUNT, 'e', proof('e', origin='https://maria.testnet.cellula.id'), data, g.RECOVERY_RP_IDS, g.RECOVERY_ORIGINS), "control: from a name's own page it does not")
check(not g.rw.proof_ok(ACCOUNT, 'e', proof('e', origin='https://app.testnet.cellula.id.evil.example'), data, g.RECOVERY_RP_IDS, g.RECOVERY_ORIGINS), 'control: nor from a host that only starts like the app host')
OLD_ONLY = (['wallet.testnet.cellula.id', 'testnet.cellula.id'], ['https://wallet.testnet.cellula.id', 'https://testnet.cellula.id'])
check(not g.rw.proof_ok(ACCOUNT, 'e', proof('e', origin=APP), data, *OLD_ONLY), 'control: with the lists as they were, the app host is refused')
check(g.names(' a, b ,,c ') == ['a', 'b', 'c'], 'a list written with blanks is read without them')
other = ec.generate_private_key(ec.SECP256R1())
for bad, what in ((proof('f'), 'for another browser'), (proof('e', account='0x' + '12' * 32), 'for another wallet'),
                  (proof('e', signer=other), 'signed by another key'), (proof('e', rp='evil.example'), 'for another site'),
                  (proof('e', flags=0x01), 'without the user verified')):
    check(not g.rw.proof_ok(ACCOUNT, 'e', bad, data, g.RECOVERY_RP_IDS, g.RECOVERY_ORIGINS), 'a proof ' + what + ' does not')

g.vapid = None
check(post({'account': ACCOUNT, 'subscription': SUB}) == 503, 'notifications off on the gateway: 503')
g.vapid = object()
check(post({'account': 'nonsense', 'subscription': SUB}) == 400, 'not an account id: 400')
check(post({'account': ACCOUNT, 'subscription': {**SUB, 'endpoint': 'https://evil.example/x'}}) == 400, 'not a push service: 400')
check(post({'account': ACCOUNT, 'subscription': SUB}) == 200, 'a wallet and a browser: watched')
check(post({'account': ACCOUNT, 'subscription': {**SUB, 'endpoint': 'https://jmt17.google.com/fcm/send/x'}}) == 200, "Chrome's newer push host: watched")
check(post({'account': ACCOUNT, 'subscription': {**SUB, 'endpoint': 'https://google.com.evil.example/x'}}) == 400, 'a host that only starts like it: 400')
for _ in range(g.RECOVERY_PER_CLIENT - 4):
    post({'account': ACCOUNT, 'subscription': SUB})
check(post({'account': ACCOUNT, 'subscription': SUB}) == 429, 'too many asks from one client: 429')
check(post({'account': ACCOUNT, 'subscription': SUB}, ip='203.0.113.8') == 200, 'another client is not held back')
check(post({'account': '0x' + '12' * 32, 'subscription': SUB}, ip='203.0.113.9') == 404, 'a wallet not on chain: 404')
third = {**SUB, 'endpoint': 'https://fcm.googleapis.com/fcm/send/third'}
fourth = {**SUB, 'endpoint': 'https://fcm.googleapis.com/fcm/send/fourth'}
check(post({'account': ACCOUNT, 'subscription': third}, ip='203.0.113.9') == 200, 'a third browser: watched')
check(post({'account': ACCOUNT, 'subscription': fourth}, ip='203.0.113.9') == 409, "a fourth, not shown to be the holder's: 409")
check(post({'account': ACCOUNT, 'subscription': fourth, 'proof': proof(third['endpoint'])}, ip='203.0.113.9') == 403, 'with a proof for another browser: 403')
check(post({'account': ACCOUNT, 'subscription': fourth, 'proof': proof(fourth['endpoint'])}, ip='203.0.113.9') == 200, "with the wallet's passkey answering for it: watched")
check(any(x['endpoint'].endswith('fourth') and x['owner'] for x in g.push['recovery'][ACCOUNT]['subs']), "and kept as the holder's")
srv.shutdown()
print('a recovery is told once, to the browsers that asked')
