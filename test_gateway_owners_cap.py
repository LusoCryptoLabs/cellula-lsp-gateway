"""The wallet index has a bound (gateway.py, owners.json). Each backup
filed under an owner it had not used added a key, and the whole file was written again each time,
so one tenant could grow it without end. Now a tenant is filed under the key of its last backup
only, and past OWNERS_MAX the keys whose channels backed up longest ago leave first. Starts
gateway.py on a spare port with its state in a temporary folder, as test_gateway_backup.py does.
Run: python3 test_gateway_owners_cap.py"""
import hashlib, json, os, subprocess, sys, tempfile, time, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 18276
OWNERS_MAX = 5000  # gateway.py's OWNERS_MAX
VICTIM, SPAMMER, LATEST = 'ab' * 32, 'ef' * 32, '12' * 32
CODES = {VICTIM: '5e' * 32, SPAMMER: '6f' * 32, LATEST: '7a' * 32}
SEALED = {'iv': 'aXY=', 'ciphertext': 'Y2lwaGVy'}


def code_hash(t):
    return hashlib.sha256(bytes.fromhex(CODES[t])).hexdigest()


def call(path, body, token=None, device='dev-1'):
    headers = {'content-type': 'application/json', 'x-device': device}
    if token:
        headers['authorization'] = 'Bearer ' + token
    req = urllib.request.Request(f'http://127.0.0.1:{PORT}/lsp{path}', json.dumps(body).encode(), headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def owner(i):
    return '0x' + '%064x' % (i + 1)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        state = os.path.join(tmp, 'tenants.json')
        backups = os.path.join(tmp, 'backups')
        index = os.path.join(backups, 'owners.json')
        json.dump({'tok-victim': VICTIM, 'tok-spammer': SPAMMER, 'tok-latest': LATEST}, open(state, 'w'))
        open(os.path.join(tmp, 'operator.token'), 'w').write('x')
        env = dict(os.environ, GATEWAY_STATE=state, GATEWAY_BACKUPS=backups, GATEWAY_PORT=str(PORT),
                   LSP_RPC='http://127.0.0.1:9', LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'operator.token'))
        gw = subprocess.Popen([sys.executable, os.path.join(HERE, 'gateway.py')], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(50):
                try:
                    urllib.request.urlopen(f'http://127.0.0.1:{PORT}/lsp/capacity', timeout=1)
                    break
                except Exception:
                    time.sleep(0.2)
            status, _ = call('/backup/put', {'version': 1, **SEALED, 'owner': owner(1000), 'access_hash': code_hash(VICTIM)}, 'tok-victim')
            assert status == 200, status
            # The index one short of full: the victim and keys of channels with no backup left.
            owners = json.load(open(index))
            for i in range(OWNERS_MAX - 1 - len(owners)):
                owners[hashlib.sha256(b'gone %d' % i).hexdigest()] = ['%064x' % (i + 1)]
            json.dump(owners, open(index, 'w'))

            # One tenant backs up under thirty owners, one after the other.
            for i in range(30):
                status, _ = call('/backup/put', {'version': i + 1, **SEALED, 'owner': owner(i), 'access_hash': code_hash(SPAMMER)}, 'tok-spammer')
                assert status == 200, status
            n = len(json.load(open(index)))
            assert n <= OWNERS_MAX, ('one tenant grew the index', n)
            status, body = call('/backup/find', {'owner': owner(29), 'access': CODES[SPAMMER]})
            assert status == 200 and body['tenant_id'] == SPAMMER, (status, body)
            status, body = call('/backup/find', {'owner': owner(0), 'access': CODES[SPAMMER]})
            assert status == 404, ('a tenant stays filed under its last key only', status, body)
            print('ok a tenant backing up under many owners keeps one key in the index')

            # A new wallet past the bound: the index stays bounded, the oldest keys leave, and
            # the wallets with backups are all still found.
            status, _ = call('/backup/put', {'version': 1, **SEALED, 'owner': owner(2000), 'access_hash': code_hash(LATEST)}, 'tok-latest')
            assert status == 200, status
            n = len(json.load(open(index)))
            assert n <= OWNERS_MAX, ('the index grew past its bound', n)
            for t, o in ((LATEST, owner(2000)), (VICTIM, owner(1000)), (SPAMMER, owner(29))):
                status, body = call('/backup/find', {'owner': o, 'access': CODES[t]})
                assert status == 200 and body['tenant_id'] == t, (t[:4], status, body)
            print('ok past the bound the index keeps', n, 'keys, and the newest wallet and the others are found')
        finally:
            gw.terminate()
            gw.wait(5)


if __name__ == '__main__':
    main()
