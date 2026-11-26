"""Bringing a quick balance to another device (gateway.py, /lsp/backup/find): the wallet's channel
still in use, not the one that backed up last. A phone and a PC: the phone's balance,
taken out, kept backing up; the index named it alone, and "Bring it here" brought it back instead
of the one open on the PC. A real gateway process runs against a stand-in for the LSP.
Run: python3 test_gateway_find_live.py"""
import hashlib, json, os, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 18302
FAKE = 18303
OPEN_T = 'b3' * 32
CLOSED_T = '0b' * 32
OWNER = '0x' + '11' * 32
ACCESS = '5e' * 32
ACCESS_HASH = hashlib.sha256(bytes.fromhex(ACCESS)).hexdigest()
LSP_DOWN = threading.Event()


class Stand(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['content-length'])))
        m = body['method']
        if LSP_DOWN.is_set() and m in ('list_channels', 'lsp_list_tenants'):
            return self.answer({'jsonrpc': '2.0', 'id': 1, 'error': {'code': -1, 'message': 'down'}})
        result = {}
        if m == 'lsp_list_tenants':
            result = {'tenants': [{'tenant_id': OPEN_T, 'private_channel_id': '0x' + 'aa' * 32, 'runtime_status': 'cold'},
                                  {'tenant_id': CLOSED_T, 'private_channel_id': '0x' + 'cc' * 32, 'runtime_status': 'cold'}]}
        elif m == 'list_channels':
            result = {'channels': [{'channel_id': '0x' + 'aa' * 32, 'state': {'state_name': 'ChannelReady'}, 'local_balance': '0x0'},
                                   {'channel_id': '0x' + 'cc' * 32, 'state': {'state_name': 'Closed', 'state_flags': 'COOPERATIVE'}, 'local_balance': '0x0'}]}
        self.answer({'jsonrpc': '2.0', 'id': body.get('id', 1), 'result': result})

    def answer(self, data):
        raw = json.dumps(data).encode()
        self.send_response(200)
        self.send_header('content-type', 'application/json')
        self.send_header('content-length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass


def call(path, body, token=None):
    headers = {'content-type': 'application/json', 'x-device': 'dev-1'}
    if token:
        headers['authorization'] = 'Bearer ' + token
    req = urllib.request.Request(f'http://127.0.0.1:{PORT}/lsp{path}', json.dumps(body).encode(), headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def main():
    stand = HTTPServer(('127.0.0.1', FAKE), Stand)
    threading.Thread(target=stand.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory() as tmp:
        state = os.path.join(tmp, 'tenants.json')
        backups = os.path.join(tmp, 'backups')
        json.dump({'tok-open': OPEN_T, 'tok-closed': CLOSED_T}, open(state, 'w'))
        open(os.path.join(tmp, 'operator.token'), 'w').write('x')
        env = dict(os.environ, GATEWAY_STATE=state, GATEWAY_BACKUPS=backups, GATEWAY_PORT=str(PORT),
                   LSP_RPC=f'http://127.0.0.1:{FAKE}', CKB_RPC=f'http://127.0.0.1:{FAKE}', HUB_RPC=f'http://127.0.0.1:{FAKE}',
                   LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'operator.token'))
        gw = subprocess.Popen([sys.executable, os.path.join(HERE, 'gateway.py')], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                try:
                    urllib.request.urlopen(f'http://127.0.0.1:{PORT}/lsp/capacity', timeout=1)
                    break
                except Exception:
                    time.sleep(0.2)
            sealed = {'iv': 'aXY=', 'ciphertext': 'Y2lwaGVy'}
            # The PC's balance backs up, then the phone's, taken out, backs up last.
            assert call('/backup/put', {'version': 1, **sealed, 'owner': OWNER, 'access_hash': ACCESS_HASH}, 'tok-open')[0] == 200
            assert call('/backup/put', {'version': 1, **sealed, 'owner': OWNER, 'access_hash': ACCESS_HASH}, 'tok-closed')[0] == 200
            status, body = call('/backup/find', {'owner': OWNER, 'access': ACCESS})
            assert status == 200 and body['tenant_id'] == OPEN_T, (status, body)
            print('ok the open channel is found, not the one taken out that backed up last')

            assert call('/backup/find', {'owner': OWNER})[0] == 404
            assert call('/backup/find', {'owner': OWNER, 'access': '00' * 32})[0] == 404
            print('ok still nothing without the access code, or with another')

            # An index kept before: one tenant a wallet, the last to back up.
            p = os.path.join(backups, 'owners.json')
            owners = json.load(open(p))
            owners = {k: CLOSED_T for k in owners}
            json.dump(owners, open(p, 'w'))
            status, body = call('/backup/find', {'owner': OWNER, 'access': ACCESS})
            assert status == 200 and body['tenant_id'] == OPEN_T, (status, body)
            print('ok an index kept before finds the open one by its access code')

            LSP_DOWN.set()
            # find takes the LSP's channel list from the last LIVE_FOR seconds: wait it out.
            time.sleep(16)
            status, body = call('/backup/find', {'owner': OWNER, 'access': ACCESS})
            assert status == 200 and body['tenant_id'] == CLOSED_T, (status, body)
            print('ok with the LSP not answering, the newest, as before')
        finally:
            gw.terminate()
            gw.wait(5)
            stand.shutdown()


if __name__ == '__main__':
    main()
