"""A wallet's channel stays findable whatever other tenants write (gateway.py). The
owner key a backup is filed under is public (it comes from the wallet's lock hash), and any tenant
can register and back up; eight of them filing under the victim's owner pushed the victim's own
channel out of the index, so /backup/find answered 404 to the right passkey. Starts gateway.py on a
spare port with its state in a temporary folder, as test_gateway_backup.py does. Run:
python3 test_gateway_owner_index.py"""
import hashlib, json, os, subprocess, sys, tempfile, time, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 18252
VICTIM = 'ab' * 32
OWNER = '0x' + '11' * 32
ACCESS = '5e' * 32
ACCESS_HASH = hashlib.sha256(bytes.fromhex(ACCESS)).hexdigest()
STRANGERS = [f'{i:02x}' * 32 for i in range(16, 26)]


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


def main():
    with tempfile.TemporaryDirectory() as tmp:
        state = os.path.join(tmp, 'tenants.json')
        backups = os.path.join(tmp, 'backups')
        tokens = {'tok-victim': VICTIM, **{f'tok-{i}': t for i, t in enumerate(STRANGERS)}}
        json.dump(tokens, open(state, 'w'))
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
            sealed = {'iv': 'aXY=', 'ciphertext': 'Y2lwaGVy'}
            assert call('/backup/put', {'version': 1, **sealed, 'owner': OWNER, 'access_hash': ACCESS_HASH}, 'tok-victim')[0] == 200
            status, body = call('/backup/find', {'owner': OWNER, 'access': ACCESS})
            assert status == 200 and body['tenant_id'] == VICTIM, (status, body)
            # Ten strangers file their own backups under the victim's owner, each with a code of its own.
            for i, t in enumerate(STRANGERS):
                theirs = hashlib.sha256(bytes([i]) * 32).hexdigest()
                assert call('/backup/put', {'version': 1, **sealed, 'owner': OWNER, 'access_hash': theirs}, f'tok-{i}')[0] == 200
            status, body = call('/backup/find', {'owner': OWNER, 'access': ACCESS})
            assert status == 200 and body.get('tenant_id') == VICTIM, ('the victim lost its channel', status, body)
            print('ok strangers filing under a wallet do not hide its channel from its passkey')
            # A code nobody kept with finds nothing; a stranger's own code finds only its own.
            for code in ('ee' * 32, 'ff' * 32):
                status, body = call('/backup/find', {'owner': OWNER, 'access': code})
                assert status == 404, (status, body)
            status, body = call('/backup/find', {'owner': OWNER, 'access': '00' * 32})
            assert status == 200 and body['tenant_id'] == STRANGERS[0], (status, body)
            print("ok a code nobody kept finds nothing, and a stranger's code finds only its own")
        finally:
            gw.terminate()
            gw.wait(5)


if __name__ == '__main__':
    main()
