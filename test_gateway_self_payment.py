"""A tenant paying an invoice of its own pay link is refused with a code, and the invoice goes back
to the link without counting against the payer's address (gateway.py self_payment_refusal; a
phone paying its own name: fnn refused "allow_self_payment is not enabled", and after two
takes the gateway said too many were taken from its network). The LSP is a stand-in.
Run: python3 test_gateway_self_payment.py"""
import json, os, sys, tempfile, threading, time, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'), GATEWAY_LINKS=os.path.join(tmp, 'links.json'))
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

T = 'ab' * 32
OTHER = 'cd' * 32
g.save = lambda: None
g.links_save = lambda: None
g.live_tenants = lambda: {T, OTHER}
g.tenants.update({'tok': T, 'other': OTHER})
g.operator = lambda method, params: {'runtime_status': 'hot'}
sent = []


def lsp(body, token):
    if body['method'] == 'send_payment':
        sent.append(body['params'][0]['invoice'])
    return {'jsonrpc': '2.0', 'id': body.get('id'), 'result': {}}


g.lsp = lsp
now = int(time.time())
own = {'invoice': 'fibt-own-1', 'hash': '0x' + '11' * 32, 'amount': 10**8, 'expires': now + 2 * 86400, 'taken': now}
g.links[T[:12]] = {'tenant': T, 'channel': '0x' + 'ee' * 32, 'invoices': [own, {'invoice': 'fibt-own-2', 'hash': '0x' + '22' * 32, 'amount': 10**8, 'expires': now + 2 * 86400}]}
g.held[(T[:12], '10.0.0.7')] = {own['hash']: now}


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what)
    if not cond:
        sys.exit(1)


srv = g.ThreadingHTTPServer(('127.0.0.1', 0), g.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f'http://127.0.0.1:{srv.server_address[1]}'


def post(path, body, token='tok', device='dev'):
    headers = {'content-type': 'application/json', 'x-device': device, 'authorization': 'Bearer ' + token}
    req = urllib.request.Request(base + path, json.dumps(body).encode(), headers)
    try:
        r = urllib.request.urlopen(req)
        return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b'{}')


pay = lambda invoice, token='tok', device='dev': post('/lsp/rpc', {'jsonrpc': '2.0', 'id': 7, 'method': 'send_payment', 'params': [{'invoice': invoice}]}, token, device)
check(post('/lsp/hello', {'backup_version': 0})[0] == 200, 'the tenant says hello')
code, body = pay('fibt-own-1')
check(code == 200 and body.get('error', {}).get('code') == -32010 and body['error']['message'].startswith('self:'),
      f'paying its own link: refused with the self code ({body})')
check(sent == [], 'nothing reached the LSP')
check('taken' not in own and g.usable(own, time.time()), 'the invoice is back in its link')
check((T[:12], '10.0.0.7') not in g.held, "and no longer held for the payer's address")
code, body = pay('fibt-someone-else')
check(code == 200 and 'result' in body and sent == ['fibt-someone-else'], "control: another's invoice goes to the LSP")
check(post('/lsp/hello', {'backup_version': 0}, token='other', device='dev-2')[0] == 200, 'another tenant says hello')
code, body = pay('fibt-own-2', token='other', device='dev-2')
check(code == 200 and 'result' in body and sent[-1] == 'fibt-own-2', "control: another tenant paying this link's invoice goes to the LSP")
srv.shutdown()
print('all passed')
