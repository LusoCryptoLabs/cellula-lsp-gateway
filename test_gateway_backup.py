"""A real gateway process: the backup routes answer nothing without the passkey's
access code. Starts gateway.py on a spare port with its state in a temporary folder (no LSP
needed for these routes; the LSP calls it makes in the background just fail). Run:
python3 test_gateway_backup.py"""
import hashlib, json, os, socket, subprocess, sys, tempfile, time, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))


def free_port():
    # A fixed port (18251) once met a tunnel to a running gateway, and the test then asked that
    # gateway: any free port instead.
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


PORT = free_port()
TENANT = 'ab' * 32
LEGACY = 'cd' * 32
OWNER = '0x' + '11' * 32
ACCESS = '5e' * 32
ACCESS_HASH = hashlib.sha256(bytes.fromhex(ACCESS)).hexdigest()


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
        json.dump({'tok-a': TENANT, 'tok-b': LEGACY}, open(state, 'w'))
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
            assert call('/backup/put', {'version': 1, **sealed, 'owner': OWNER, 'access_hash': ACCESS_HASH}, 'tok-a')[0] == 200
            # A later backup without the hash keeps the one kept before.
            assert call('/backup/put', {'version': 2, **sealed, 'owner': OWNER}, 'tok-a')[0] == 200

            status, _ = call('/backup/get', {'tenant_id': TENANT})
            assert status == 403, status
            status, _ = call('/backup/get', {'tenant_id': TENANT, 'access': '00' * 32})
            assert status == 403, status
            status, body = call('/backup/get', {'tenant_id': TENANT, 'access': ACCESS})
            assert status == 200 and body['version'] == 2 and 'access_hash' not in body, (status, body)
            print('ok get: refused without the code and with a wrong one, served with it')

            status, body = call('/backup/find', {'owner': OWNER})
            assert status == 404 and 'tenant_id' not in body, (status, body)
            status, body = call('/backup/find', {'owner': OWNER, 'access': ACCESS})
            assert status == 200 and body['tenant_id'] == TENANT, (status, body)
            print('ok find: says nothing without the code')

            owners = json.load(open(os.path.join(backups, 'owners.json')))
            assert OWNER not in owners and OWNER[2:] not in json.dumps(owners), owners
            print('ok the wallet index holds no wallet hash in the clear')

            assert call('/backup/put', {'version': 1, **sealed}, 'tok-b')[0] == 200
            status, body = call('/backup/get', {'tenant_id': LEGACY, 'access': ACCESS})
            assert status == 403 and 'keep it again' in body['error'], (status, body)
            print('ok a backup kept before access codes is not handed out')
        finally:
            gw.terminate()
            gw.wait(5)


if __name__ == '__main__':
    main()
