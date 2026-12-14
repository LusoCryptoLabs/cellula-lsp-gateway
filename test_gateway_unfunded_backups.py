"""Tenants that never had a channel cannot fill the disk with copies (gateway.py).
Registrations are free and each could keep a megabyte for ever; now a tenant whose channel
the LSP has never known keeps a small copy, only for its first hours, and the copy goes after. The
index trim reads file times instead of loading every copy under the lock. The LSP is a stand-in.
Run: python3 test_gateway_unfunded_backups.py"""
import hashlib, json, os, sys, tempfile, threading, time, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'))
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

g.save = lambda: None
F, U, V, W = 'f1' * 32, 'a1' * 32, 'b1' * 32, 'c1' * 32  # funded, unfunded, unfunded and recent, kept before
for name, t in (('f', F), ('u', U), ('v', V), ('w', W)):
    g.tenants['tok' + name] = t


def operator(method, params):
    if method == 'list_channels':
        return {'channels': [{'channel_id': '0xc1'}]}
    if method == 'lsp_list_tenants':
        return {'tenants': [{'tenant_id': F, 'private_channel_id': '0xc1'}, {'tenant_id': U, 'private_channel_id': None},
                            {'tenant_id': V}]}
    return {}


g.operator = operator


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what)
    if not cond:
        sys.exit(1)


srv = g.ThreadingHTTPServer(('127.0.0.1', 0), g.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f'http://127.0.0.1:{srv.server_address[1]}'
ACCESS = hashlib.sha256(bytes.fromhex('5e' * 32)).hexdigest()


def put(name, version, size, owner=None):
    body = {'version': version, 'iv': 'aXY=', 'ciphertext': 'A' * size, 'access_hash': ACCESS}
    if owner:
        body['owner'] = owner
    req = urllib.request.Request(base + '/lsp/backup/put', json.dumps(body).encode(),
                                 {'content-type': 'application/json', 'authorization': 'Bearer tok' + name, 'x-device': 'dev-' + name})
    try:
        return urllib.request.urlopen(req).status
    except urllib.error.HTTPError as e:
        return e.code


def age(t, seconds):
    p = g.backup_path(t)
    saved = json.load(open(p))
    saved['created'] -= seconds
    json.dump(saved, open(p, 'w'))


def run(limits):
    # A copy kept before the rule says nothing of openings: it may be all that is left of an
    # aborted funding the LSP forgot (F5), so it stays whatever its age.
    os.makedirs(g.BACKUPS, exist_ok=True)
    json.dump({'version': 8, 'iv': 'aXY=', 'ciphertext': 'A', 'access_hash': ACCESS, 'updated': 1}, open(g.backup_path(W), 'w'))
    check(put('u', 1, 20_000, '0x' + '11' * 32) == 200, 'a new tenant with no channel keeps a small copy')
    # A fresh signer's state as a wallet seals it before its first opening (testnet, 2026-12-14).
    check(put('u', 2, 66_580) == 200, 'a fresh signer state of 66,580 characters is kept')
    check(put('u', 3, 300_000) == (403 if limits else 200), 'a large one ' + ('is refused' if limits else 'is kept (control)'))
    check(put('f', 1, 300_000) == 200, 'a tenant with a channel keeps a large one')
    age(U, 3 * 3600)
    check(put('u', 4, 20_000) == (403 if limits else 200), 'hours on, still no channel: ' + ('refused' if limits else 'kept (control)'))
    check(put('v', 1, 20_000) == 200, 'another, new, keeps its small copy')
    gone = g.prune_unfunded_once()
    check(gone == ([U] if limits else []), 'the old copy without a channel ' + ('goes' if limits else 'stays (control)'))
    check(os.path.exists(g.backup_path(F)) and os.path.exists(g.backup_path(V)), 'the funded one and the new one stay')
    check(os.path.exists(g.backup_path(W)) and put('w', 9, 20_000) == 200, 'a copy kept before the rule stays, and is kept again')
    owners = g.owners_load()
    check(all(U not in g.owner_tenants(owners, k) for k in owners) == limits, 'the index ' + ('forgets it too' if limits else 'keeps it (control)'))


run(True)
# The control: the same with the limits lifted, as the gateway was before.
for t in (F, U, V, W):
    if os.path.exists(g.backup_path(t)):
        os.remove(g.backup_path(t))
g.UNFUNDED_BACKUP_MAX = 10 ** 9
g.UNFUNDED_KEEP = 10 ** 9
run(False)

# The trim reads file times: past the bound it leaves nine tenths, the newest key kept.
g.OWNERS_MAX = 10
owners = {hashlib.sha256(b'%d' % i).hexdigest(): ['%064x' % (i + 1)] for i in range(11)}
for i in range(11):
    open(g.backup_path('%064x' % (i + 1)), 'w').write('{}')
    os.utime(g.backup_path('%064x' % (i + 1)), (time.time() - 1000 + i, time.time() - 1000 + i))
keep = hashlib.sha256(b'0').hexdigest()
g.owners_trim(owners, keep)
check(len(owners) == 9 and keep in owners and hashlib.sha256(b'10').hexdigest() in owners and hashlib.sha256(b'1').hexdigest() not in owners,
      'past the bound the oldest keys leave, down to nine tenths; the one asked for stays')
srv.shutdown()
print('copies of tenants with no channel are small and short-lived')
