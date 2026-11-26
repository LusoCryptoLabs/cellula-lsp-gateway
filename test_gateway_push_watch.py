"""A payment watched for one tenant stays theirs (gateway.py, /lsp/push/watch).
The watch list is kept by payment hash for all tenants together, so any tenant could
watch another's hash and take the entry, and the payee was never told; and since each take of a
pay link adds one, the list had no bound across tenants. A real gateway process runs against a
stand-in for the LSP that knows no delivery, so no push is ever sent.
Run: python3 test_gateway_push_watch.py"""
import json, os, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 18274
FAKE = 18275
CKB = 10**8
PAYEE = 'ab' * 32
OTHER = 'ef' * 32
SEEDED = 'cc' * 32
WATCH_ALL = 1000  # gateway.py's PUSH_WATCH_ALL
H1 = '0x' + '77' * 32
HA = '0x' + '11' * 32  # the payee's pay link invoice


class Stand(BaseHTTPRequestHandler):
    """The LSP: the payee's channel and its one 5 CKB invoice; no payment has reached it."""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['content-length'])))
        m = body['method']
        result = {}
        if m == 'lsp_list_tenants':
            result = {'tenants': [{'tenant_id': PAYEE, 'private_channel_id': '0x' + 'c1' * 32, 'runtime_status': 'cold'}]}
        elif m == 'parse_invoice':
            data = {'payment_hash': HA, 'timestamp': hex(int(time.time() * 1000)),
                    'attrs': [{'expiry_time': hex(7 * 86400)}, {'payee_public_key': '02' + '44' * 32}]}
            result = {'invoice': {'amount': hex(5 * CKB), 'data': data}}
        elif m == 'lsp_get_invoice':
            result = {'status': 'Open'}
        elif m == 'list_channels':
            result = {'channels': [{'channel_id': '0x' + 'c1' * 32, 'local_balance': hex(1000 * CKB), 'state': {'state_name': 'ChannelReady'}}]}
        else:
            return self.answer({'jsonrpc': '2.0', 'id': 1, 'error': {'code': -1, 'message': 'not found'}})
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


def call(method, path, body=None, token=None):
    headers = {'content-type': 'application/json', 'x-device': 'dev-1'}
    if token:
        headers['authorization'] = 'Bearer ' + token
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f'http://127.0.0.1:{PORT}/lsp{path}', data, headers, method=method)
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
        json.dump({'tok-payee': PAYEE, 'tok-other': OTHER}, open(state, 'w'))
        open(os.path.join(tmp, 'operator.token'), 'w').write('x')
        # The list is one short of full with another tenant's payments, the oldest first.
        seeded = ['0x' + '%064x' % i for i in range(WATCH_ALL - 1)]
        now = int(time.time())
        json.dump({'subs': {}, 'watch': {h: {'tenant': SEEDED, 'amount': CKB, 'since': now, 'told': False} for h in seeded}},
                  open(os.path.join(tmp, 'push.json'), 'w'))
        env = dict(os.environ, GATEWAY_STATE=state, GATEWAY_BACKUPS=os.path.join(tmp, 'backups'), GATEWAY_PORT=str(PORT),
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
            watched = lambda: json.load(open(os.path.join(tmp, 'push.json')))['watch']
            for token, end in (('tok-payee', 'a'), ('tok-other', 'b')):
                sub = {'endpoint': f'https://fcm.googleapis.com/fcm/send/{end}', 'keys': {'p256dh': 'BAABAgMEBQYHCAkKCwwNDg8QERITFBUWFxgZGhscHR4fICEiIyQlJicoKSorLC0uLzAxMjM0NTY3ODk6Ozw9Pj8', 'auth': 'AAECAwQFBgcICQoLDA0ODw'}}
                status, body = call('POST', '/push/subscribe', {'subscription': sub}, token)
                assert status == 200, (status, body)

            status, body = call('POST', '/push/watch', {'payment_hash': H1, 'amount': str(CKB)}, 'tok-payee')
            assert status == 200, (status, body)
            status, body = call('POST', '/push/watch', {'payment_hash': H1, 'amount': str(CKB)}, 'tok-other')
            assert status == 409, ("another tenant took the payee's watch", status, body)
            assert watched()[H1]['tenant'] == PAYEE, watched()[H1]
            print("ok a tenant cannot take another's watched payment")

            # Watched first by someone else, the payee's own link invoice still comes back to it
            # when a payer takes it: the gateway knows that invoice is the payee's.
            status, body = call('POST', '/link/put', {'invoices': ['a-5']}, 'tok-payee')
            assert status == 200, (status, body)
            status, body = call('POST', '/push/watch', {'payment_hash': HA, 'amount': str(5 * CKB)}, 'tok-other')
            assert status == 200, (status, body)
            status, body = call('POST', f'/link/{PAYEE[:12]}/take', {'amount': str(5 * CKB)})
            assert status == 200 and body['payment_hash'] == HA, (status, body)
            assert watched()[HA]['tenant'] == PAYEE, watched()[HA]
            print("ok a payee's link invoice taken by a payer is watched for the payee")

            w = watched()
            assert len(w) <= WATCH_ALL, ('the list grew past its bound', len(w))
            assert seeded[0] not in w and seeded[-1] in w and H1 in w and HA in w, len(w)
            print('ok the list is bounded for all tenants together, the oldest out first')
        finally:
            gw.terminate()
            gw.wait(5)
            stand.shutdown()


if __name__ == '__main__':
    main()
