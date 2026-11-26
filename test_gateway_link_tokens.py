"""A pay link in a token (gateway.py, /lsp/link: every name takes what its
owner's Fiber balance holds). A link takes what its channel holds, every invoice of a put in it, in
each whole unit up to the token's link_most; its offer says the token and its figures under `token`,
and none in CKB, so a payer that reads no token pays none of it; a take names the token. Each with
its control. A real gateway process runs against a stand-in for the LSP.
Run: python3 test_gateway_link_tokens.py"""
import json, os, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 18272
FAKE = 18273
UNIT = 10**8
A, B = 'ab' * 32, 'ba' * 32
CH_A, CH_B = '0x' + 'cd' * 32, '0x' + 'dc' * 32
SIG = '0x' + '33' * 65
RUSD = {'code_hash': '0x1142755a044bf2ee358cba9f2da187ce928c91cd4dc8692ded0337efa677d21a', 'hash_type': 'type',
        'args': '0x878fcc6f1f08d48e87bb1c3b3d5083f23f8a39c5d5c764f253b55b998526439b'}
OTHER = {'code_hash': '0x' + '77' * 32, 'hash_type': 'type', 'args': '0x' + '88' * 32}


def packed(script):
    """A Script as molecule packs it, as fnn's parse_invoice gives an invoice's udt_script."""
    code = bytes.fromhex(script['code_hash'][2:])
    args = bytes.fromhex(script['args'][2:])
    body = code + bytes([{'data': 0, 'type': 1, 'data1': 2}[script['hash_type']]]) + len(args).to_bytes(4, 'little') + args
    total = 16 + len(body)
    return '0x' + (total.to_bytes(4, 'little') + (16).to_bytes(4, 'little') + (48).to_bytes(4, 'little') + (49).to_bytes(4, 'little') + body).hex()


# The stand-in's invoices: name -> (amount, token script or None).
INVOICES = {'r5': (5 * UNIT, RUSD), 'r1': (1 * UNIT, RUSD), 'ro': (0, RUSD), 'c5': (5 * UNIT, None), 'x5': (5 * UNIT, OTHER),
            'r30': (30 * UNIT, RUSD), 'rhalf': (UNIT // 2, RUSD)}


class Stand(BaseHTTPRequestHandler):
    """The LSP, as the link routes ask it: its tenants, their invoices and channels."""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['content-length'])))
        m, params = body['method'], (body.get('params') or [{}])[0]
        result = {}
        if m == 'lsp_list_tenants':
            result = {'tenants': [{'tenant_id': A, 'private_channel_id': CH_A, 'runtime_status': 'cold'},
                                  {'tenant_id': B, 'private_channel_id': CH_B, 'runtime_status': 'cold'}]}
        elif m == 'parse_invoice':
            name = params['invoice']
            amount, token = INVOICES[name.split('@')[0]]
            attrs = [{'expiry_time': hex(7 * 86400)}, {'payee_public_key': '02' + '44' * 32}] + ([{'udt_script': packed(token)}] if token else [])
            data = {'payment_hash': '0x' + name.encode().hex().ljust(64, '0'), 'timestamp': hex(int(time.time() * 1000)), 'attrs': attrs}
            result = {'invoice': {'amount': hex(amount) if amount else None, 'data': data}}
        elif m == 'lsp_get_invoice':
            result = {'status': 'Open'}
        elif m == 'list_channels':
            result = {'channels': [{'channel_id': CH_A, 'local_balance': hex(10 * UNIT), 'state': {'state_name': 'ChannelReady'}, 'funding_udt_type_script': RUSD},
                                   {'channel_id': CH_B, 'local_balance': hex(1000 * UNIT), 'state': {'state_name': 'ChannelReady'}}]}
        elif m == 'lsp_get_payment_delivery':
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


def call(method, path, body=None, token=None, device='dev-1'):
    headers = {'content-type': 'application/json', 'x-device': device}
    if token:
        headers['authorization'] = 'Bearer ' + token
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f'http://127.0.0.1:{PORT}/lsp{path}', data, headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def put(tenant, names):
    return call('POST', '/link/put', {'invoices': [{'invoice': n, 'sig': SIG} for n in names]}, tenant)


def main():
    stand = HTTPServer(('127.0.0.1', FAKE), Stand)
    threading.Thread(target=stand.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory() as tmp:
        state = os.path.join(tmp, 'tenants.json')
        json.dump({'tok-a': A, 'tok-b': B}, open(state, 'w'))
        open(os.path.join(tmp, 'operator.token'), 'w').write('x')
        env = dict(os.environ, GATEWAY_STATE=state, GATEWAY_BACKUPS=os.path.join(tmp, 'backups'), GATEWAY_PORT=str(PORT),
                   LSP_RPC=f'http://127.0.0.1:{FAKE}', CKB_RPC=f'http://127.0.0.1:{FAKE}', HUB_RPC=f'http://127.0.0.1:{FAKE}',
                   LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'operator.token'), LAB_HUB='1',
                   FIBER_TOKENS=json.dumps({'RUSD': {**RUSD, 'usd': 1, 'decimals': 8, 'room': 10 * UNIT}}))
        gw = subprocess.Popen([sys.executable, os.path.join(HERE, 'gateway.py')], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                try:
                    urllib.request.urlopen(f'http://127.0.0.1:{PORT}/lsp/capacity', timeout=1)
                    break
                except Exception:
                    time.sleep(0.2)

            # Puts: the channel's token only, one per put, whole units up to link_most.
            status, body = put('tok-a', ['c5'])
            assert status == 400 and 'channel holds RUSD' in body['error'], (status, body)
            status, body = put('tok-a', ['x5'])
            assert status == 400 and 'opens no Fiber balance' in body['error'], (status, body)
            status, body = put('tok-a', ['r30'])
            assert status == 400 and 'from 1 to 25' in body['error'], (status, body)
            status, body = put('tok-a', ['rhalf'])
            assert status == 400, 'half an RUSD is no set amount'
            status, body = put('tok-b', ['r5'])
            assert status == 400 and 'channel holds CKB' in body['error'], (status, body)
            print('ok a link takes its channel token only: CKB, another token, 30 and 0.5 RUSD refused')
            status, body = put('tok-a', ['r5', 'r1', 'ro'])
            assert status == 200 and body['invoices'] == 3, (status, body)
            status, body = put('tok-b', ['c5'])
            assert status == 200 and body['invoices'] == 1, (status, body)
            print('ok control: RUSD invoices into the RUSD channel, CKB into the CKB one')

            # The offer: in the token, under `token`; nothing in CKB.
            status, info = call('GET', '/link/' + A[:12])
            tk = info['token']
            assert status == 200 and info['amounts'] == [] and info['open']['available'] == 0 and info['receivable'] == '0', info
            assert tk['name'] == 'RUSD' and tk['script'] == RUSD and tk['decimals'] == 8, tk
            assert [a['amount'] for a in tk['amounts']] == [str(k * UNIT) for k in range(1, 26)], tk['amounts']
            five = next(a for a in tk['amounts'] if a['amount'] == str(5 * UNIT))
            assert five['available'] == 1 and five['fits'], five
            assert tk['open'] == {'available': 1, 'least': str(UNIT // 100), 'most': str(25 * UNIT)}, tk['open']
            assert tk['receivable'] == str(10 * UNIT), tk['receivable']
            print('ok the offer says RUSD, 1 to 25 of it, open 0.01 to 25, room 10; and nothing in CKB')
            status, ckb = call('GET', '/link/' + B[:12])
            assert status == 200 and 'token' not in ckb and len(ckb['amounts']) == 61 and ckb['open']['most'] == str(60 * UNIT), ckb
            print('ok control: a CKB link offers as before, and says no token')

            # Takes: in what the link takes.
            status, body = call('POST', f'/link/{A[:12]}/take', {'amount': str(5 * UNIT)})
            assert status == 409 and body['token'] == 'RUSD', (status, body)
            status, body = call('POST', f'/link/{B[:12]}/take', {'amount': str(5 * UNIT), 'token': 'RUSD'})
            assert status == 409 and body['token'] is None, (status, body)
            print('ok a take that does not name what the link takes gets none')
            status, taken = call('POST', f'/link/{A[:12]}/take', {'amount': str(5 * UNIT), 'token': 'RUSD'})
            assert status == 200 and taken['invoice'] == 'r5' and taken['open'] is False, taken
            status, taken = call('POST', f'/link/{A[:12]}/take', {'amount': str(37 * 10**6), 'token': 'RUSD'})
            assert status == 200 and taken['invoice'] == 'ro' and taken['open'] is True, taken
            status, _ = call('POST', f'/link/{A[:12]}/take', {'amount': str(11 * UNIT), 'token': 'RUSD'})
            assert status == 400, 'more than its room of 10 RUSD'
            status, taken = call('POST', f'/link/{B[:12]}/take', {'amount': str(5 * UNIT)})
            assert status == 200 and taken['invoice'] == 'c5', taken
            print('ok 5 RUSD and 0.37 RUSD taken from the RUSD link, room kept; control: 5 CKB from the CKB link')

            status, body = call('POST', f'/link/{A[:12]}/hub-pay', {'payment_hash': '0x' + b'r1'.hex().ljust(64, '0')})
            assert status == 400 and 'takes RUSD' in body['error'], (status, body)
            print('ok the lab hub pays a CKB link only')
            print('all passed')
        finally:
            gw.terminate()
            gw.wait(5)
            stand.shutdown()


if __name__ == '__main__':
    main()
