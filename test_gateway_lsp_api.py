"""The gateway speaks the LSP's old API and its new one (gateway.py, lsp_api).
The old API named one private_channel_id per tenant, read invoices with lsp_get_invoice, opened a
tenant's channel with open_tenant_channel and registered tenants after lsp_get_tenant_registry_nonce.
The new one (the upstream lsp-support branch) lists `channels`, reads invoices with get_invoice and a
tenant_id, opens with open_channel_with_external_funding (same params, same answer) and has no
registry call; a method it has no rule for is answered -32999 Unauthorized, whatever the token.
The rules are read out of the module with the LSP stubbed, then a real gateway process runs against
a stand-in LSP that is switched from old to new under it.
Control: GATEWAY_PY=<gateway.py before this change> python3 test_gateway_lsp_api.py fails at the
first new LSP check, and with ONLY=process at the registration check.
Run: python3 test_gateway_lsp_api.py"""
import importlib.util, json, os, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
GATEWAY = os.environ.get('GATEWAY_PY', os.path.join(HERE, 'gateway.py'))
PORT = 18296
FAKE = 18297
CKB = 10**8
T = 'ab' * 32
OLD_CH = '0x' + 'c1' * 32
NEW_CH = '0x' + 'c2' * 32
CLOSED_CH = '0x' + 'c0' * 32
OPENED = '0x' + '77' * 32
NONCE = '0x' + '11' * 32
OLD_ONLY = {'lsp_get_invoice', 'open_tenant_channel', 'lsp_get_tenant_registry_nonce'}
NEW_ONLY = {'open_channel_with_external_funding'}
api = {'now': 'old'}
calls = []  # (method, params) the LSP was asked


def respond(method, params):
    """The LSP's answer, old or new as api['now'] says (and the CKB node's, for the opening's checks)."""
    new = api['now'] == 'new'
    if (new and method in OLD_ONLY) or (not new and method in NEW_ONLY):
        return {'error': {'code': -32999, 'message': 'Unauthorized'}}
    if method == 'lsp_list_tenants':
        if new:
            # Closed first, in channel id order as the LSP lists them; neither online.
            return {'result': {'tenants': [{'tenant_id': T, 'runtime_status': 'cold', 'channels': [
                {'channel_id': CLOSED_CH, 'funding_udt_type_script': None, 'online': False},
                {'channel_id': NEW_CH, 'funding_udt_type_script': None, 'online': False}]}]}}
        return {'result': {'tenants': [{'tenant_id': T, 'runtime_status': 'cold', 'private_channel_id': OLD_CH, 'channel_online': False}]}}
    if method == 'list_channels':
        return {'result': {'channels': [{'channel_id': CLOSED_CH, 'state': {'state_name': 'Closed'}},
                                        {'channel_id': NEW_CH, 'state': {'state_name': 'ChannelReady'}},
                                        {'channel_id': OLD_CH, 'state': {'state_name': 'ChannelReady'}}]}}
    if method in ('lsp_get_invoice', 'get_invoice'):
        return {'result': {'status': 'Paid' if params.get('tenant_id') == T else 'Open'}}
    if method == 'lsp_get_tenant_registry_nonce':
        return {'result': {'nonce': NONCE}}
    if method in ('open_tenant_channel', 'open_channel_with_external_funding'):
        return {'result': {'channel_id': OPENED, 'unsigned_funding_tx': {}, 'opening_context': {}}}
    if method == 'node_info':
        return {'result': {'auto_accept_channel_ckb_funding_amount': hex(1000 * CKB),
                           'default_funding_lock_script': {'code_hash': '0x' + '00' * 32, 'hash_type': 'type', 'args': '0x'}}}
    if method == 'get_cells':
        return {'result': {'objects': [{'output': {'capacity': hex(8000 * CKB)}}], 'last_cursor': '0x'}}
    return {'result': {}}


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what, flush=True)
    if not cond:
        raise SystemExit(1)


def module():
    os.environ.update(GATEWAY_STATE=os.path.join(tempfile.mkdtemp(), 'tenants.json'), LSP_API_TTL_SECONDS='0',
                      TENANTS_TTL_SECONDS='0', LSP_OPERATOR_TOKEN_FILE=__file__)
    spec = importlib.util.spec_from_file_location('gateway_under_test', GATEWAY)
    g = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(g)
    asked = []

    def lsp(body, token):
        asked.append(body['method'])
        return {'jsonrpc': '2.0', 'id': body.get('id'), **respond(body['method'], (body.get('params') or [{}])[0])}

    def operator(method, params):
        r = lsp({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': [params]}, 'op')
        if 'error' in r:
            raise RuntimeError(r['error'])
        return r['result']

    g.lsp, g.operator = lsp, operator
    for now, want, every in (('old', OLD_CH, {OLD_CH}), ('new', NEW_CH, {CLOSED_CH, NEW_CH})):
        api['now'] = now
        g.tenant_list(fresh=True)
        check(g.channel_of(T) == want, f'{now} LSP: the tenant\'s channel is the one not closed ({want[:8]}..)')
        check({c for c, t in g.idle_owners().items() if t == T} == every, f'{now} LSP: every channel of the tenant maps to it')
        del asked[:]
        check(g.invoice_status(T, '0x' + '22' * 32) == 'Paid', f'{now} LSP: the tenant\'s invoice is read')
        method = 'get_invoice' if now == 'new' else 'lsp_get_invoice'
        check(asked[-1:] == [method], f'{now} LSP: read with {method}')
    tenants = g.live_tenants()
    check(tenants == {T}, 'new LSP: a tenant with one channel open of two is live')
    # Switched while the gateway still holds 'old' for LSP_API_TTL: the LSP refuses the old name
    # before running it, and the opening is sent once more the new way.
    g.LSP_API_TTL = 3600
    api['now'] = 'old'
    g.lsp_api_seen.update(at=None, api=None)
    check(g.lsp_api() == 'old', 'control: the gateway holds old')
    api['now'] = 'new'
    del asked[:]
    r = g.open_on_lsp({'jsonrpc': '2.0', 'id': 1, 'method': 'open_tenant_channel', 'params': [{}]}, 'tok-a')
    check(r.get('result', {}).get('channel_id') == OPENED and asked[0] == 'open_tenant_channel'
          and asked[-1] == 'open_channel_with_external_funding',
          'switched under a cached old: the refused opening is sent again as open_channel_with_external_funding')


class Stand(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['content-length'])))
        params = (body.get('params') or [{}])[0]
        calls.append((body['method'], params))
        raw = json.dumps({'jsonrpc': '2.0', 'id': body.get('id', 1), **respond(body['method'], params)}).encode()
        self.send_response(200)
        self.send_header('content-type', 'application/json')
        self.send_header('content-length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass


def rpc(method, params, token=None):
    headers = {'content-type': 'application/json', 'x-device': 'dev-1'}
    if token:
        headers['authorization'] = 'Bearer ' + token
    req = urllib.request.Request(f'http://127.0.0.1:{PORT}/lsp/rpc', json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': [params]}).encode(), headers)
    try:
        return json.load(urllib.request.urlopen(req, timeout=10))
    except urllib.error.HTTPError as e:
        return json.load(e)


def process():
    stand = HTTPServer(('127.0.0.1', FAKE), Stand)
    threading.Thread(target=stand.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory() as tmp:
        state = os.path.join(tmp, 'tenants.json')
        json.dump({'tok-a': T}, open(state, 'w'))
        open(os.path.join(tmp, 'operator.token'), 'w').write('x')
        env = dict(os.environ, GATEWAY_STATE=state, GATEWAY_BACKUPS=os.path.join(tmp, 'backups'), GATEWAY_PORT=str(PORT),
                   LSP_RPC=f'http://127.0.0.1:{FAKE}', CKB_RPC=f'http://127.0.0.1:{FAKE}', HUB_RPC=f'http://127.0.0.1:{FAKE}',
                   LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'operator.token'), GATEWAY_FEES=os.path.join(tmp, 'fees.json'),
                   GATEWAY_WALLETS=os.path.join(tmp, 'wallets.json'), TENANTS_TTL_SECONDS='0', LSP_API_TTL_SECONDS='0',
                   PYTHONPATH=HERE)  # the modules gateway.py imports, when GATEWAY_PY is a copy elsewhere
        gw = subprocess.Popen([sys.executable, GATEWAY], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                try:
                    urllib.request.urlopen(f'http://127.0.0.1:{PORT}/lsp/capacity', timeout=2)
                    break
                except Exception:
                    time.sleep(0.2)
            opening = {'funding_amount': hex(139 * CKB)}

            api['now'] = 'old'
            n = len(calls)
            r = rpc('lsp_get_tenant_registry_nonce', {'root_signer_pubkey': '02' + '33' * 32})
            check(r.get('result', {}).get('nonce') == NONCE, 'old LSP: the registry nonce is asked of the LSP and given back')
            r = rpc('open_tenant_channel', opening, 'tok-a')
            methods = [m for m, _ in calls[n:]]
            check(r.get('result', {}).get('channel_id') == OPENED and 'open_tenant_channel' in methods
                  and 'open_channel_with_external_funding' not in methods, 'old LSP: an opening goes as open_tenant_channel')
            rpc('submit_signed_funding_tx', {}, 'tok-a')

            # Switched under the gateway.
            api['now'] = 'new'
            r = rpc('lsp_get_tenant_registry_nonce', {'root_signer_pubkey': '02' + '33' * 32})
            err = r.get('error') or {}
            data = err.get('data') or {}
            check(err.get('code') == -32601 and data.get('registry') == 'v2' and len(data.get('lsp_node_id', '')) == 66,
                  'new LSP: a signer asking for a registry nonce is told registration is v2, with the LSP node id')
            n = len(calls)
            r = rpc('open_tenant_channel', opening, 'tok-a')
            check(r.get('result', {}).get('channel_id') == OPENED, "new LSP: a page's open_tenant_channel is opened")
            new_sends = [p for m, p in calls[n:] if m == 'open_channel_with_external_funding']
            check(new_sends and new_sends[-1] == opening, 'new LSP: sent as open_channel_with_external_funding with the same params')
        finally:
            gw.terminate()
            gw.wait(5)
            stand.shutdown()


if __name__ == '__main__':
    only = os.environ.get('ONLY')
    if only != 'process':
        module()
    if only != 'module':
        process()
    print('all lsp api checks passed')
