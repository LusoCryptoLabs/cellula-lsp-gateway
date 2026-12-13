"""The price of room to receive (gateway.py). A tenant whose opening is funded
while a fee is asked owes it once; until its invoice on the LSP's node is paid, the tenant may pay
that invoice, sign, read and close, but not ask for or send any other payment. And an opening that
would take the free room past its share of the LSP's liquidity is refused. Each with its control.
The LSP is a stand-in. Run: python3 test_gateway_opening_fee.py"""
import json, os, sys, tempfile, threading, urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'))
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

CKB = 10**8
T, U = 'ab' * 32, 'cd' * 32
g.save = lambda: None
g.tenants.update({'tok': T, 'old': U})
g.live_tenants = lambda: {T, U}
g.FEE_CHECK_SECONDS = 0

lsp_calls = []
g.lsp = lambda body, token: (lsp_calls.append(body['method']), {'jsonrpc': '2.0', 'id': 1, 'result': {}})[1]
invoice = {'status': 'Open', 'made': 0, 'cancel_fails': False}
tenants_listed = [{'tenant_id': T, 'private_channel_id': 'c-t'}, {'tenant_id': U, 'private_channel_id': 'c-u'}]
channels = []


def operator(method, params):
    if method == 'get_invoice':
        return {'status': invoice['status']}
    if method == 'new_invoice':
        invoice['made'] += 1
        n = invoice['made']
        assert int(params['amount'], 16) == g.OPENING_FEE and params['hash_algorithm'] == 'ckb_hash'
        return {'invoice_address': f'fibt-fee-{n}', 'invoice': {'data': {'payment_hash': f'0xfee{n}'}}}
    if method == 'cancel_invoice':
        if invoice['cancel_fails']:
            raise RuntimeError('cancel_invoice: already paid')
        return {'status': 'Cancelled'}
    if method == 'lsp_list_tenants':
        return {'tenants': tenants_listed}
    if method == 'list_channels':
        return {'channels': channels}
    return {'runtime_status': 'hot'}


g.operator = operator


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what)
    if not cond:
        sys.exit(1)


srv = g.ThreadingHTTPServer(('127.0.0.1', 0), g.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f'http://127.0.0.1:{srv.server_address[1]}'


def http(path, body=None, token='tok'):
    headers = {'content-type': 'application/json', 'x-device': 'dev-' + (token or '')}
    if token:
        headers['authorization'] = 'Bearer ' + token
    req = urllib.request.Request(base + path, json.dumps(body).encode() if body is not None else None, headers)
    try:
        r = urllib.request.urlopen(req)
        return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b'{}')


def rpc(method, params=None, token='tok'):
    before = len(lsp_calls)
    code, body = http('/lsp/rpc', {'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': [params or {}]}, token)
    return body, len(lsp_calls) > before


http('/lsp/hello', {'backup_version': 0})
http('/lsp/hello', {'backup_version': 0}, 'old')

# The control: with no fee asked (testnet), an opening owes nothing and everything goes on.
rpc('submit_signed_funding_tx')
check(T not in g.fees and rpc('new_invoice')[1], 'no fee asked: an opening owes nothing, an invoice is made')

# A fee asked: the next opening owes it once.
g.OPENING_FEE = 500 * CKB
g.fees.pop(T, None)
rpc('submit_signed_funding_tx')
check(g.fees.get(T, {}).get('fee') == 500 * CKB, 'an opening funded while the fee is asked owes it')
check(http('/lsp/hello', {'backup_version': 0})[1].get('fee_due') == 500 * CKB, 'hello says what is due')
body, reached = rpc('new_invoice')
check(body.get('error', {}).get('code') == -32006 and not reached, 'unpaid: no invoice is made, the LSP is not asked')
body, reached = rpc('send_payment', {'invoice': 'fibt-someone-else'})
check(body.get('error', {}).get('code') == -32006 and not reached, 'unpaid: no other payment is sent')
check(rpc('get_channel_signing_status')[1] and rpc('shutdown_channel')[1] and rpc('list_channels')[1],
      'unpaid: signing, closing and reading go on')
check(U not in g.fees and rpc('new_invoice', token='old')[1], 'a tenant that opened before the fee owes nothing')

code, fee = http('/lsp/fee', {})
check(code == 200 and fee == {'due': 500 * CKB, 'invoice': 'fibt-fee-1'}, 'the fee invoice, made on the LSP node')
check(http('/lsp/fee', {})[1]['invoice'] == 'fibt-fee-1' and invoice['made'] == 1, 'asked again, the same invoice')
body, reached = rpc('send_payment', {'invoice': 'fibt-fee-1'})
check(reached and 'error' not in body, 'paying the fee invoice goes on')

invoice['status'] = 'Paid'
check(rpc('new_invoice')[1] and g.fees[T]['paid'], 'once its invoice is paid, invoices are made again')
check(http('/lsp/hello', {'backup_version': 0})[1].get('fee_due') == 0, 'hello says nothing is due')
rpc('submit_signed_funding_tx')
check(g.fees[T]['paid'] and rpc('send_payment', {'invoice': 'x'})[1], 'another opening does not owe it twice')

# An invoice near its end is made again; one paid meanwhile is not lost to the new one.
g.fees[T] = {'fee': 500 * CKB, 'since': 0, 'paid': None, 'invoice': 'fibt-fee-1', 'hash': '0xfee1', 'until': 0}
invoice['status'] = 'Open'
check(http('/lsp/fee', {})[1]['invoice'] == 'fibt-fee-2', 'an invoice near its end is made again')
g.fees[T]['until'] = 0
invoice['cancel_fails'] = True
invoice['status'] = 'Paid'
code, fee = http('/lsp/fee', {})
check(fee == {'due': 0, 'invoice': None} and g.fees[T]['paid'], 'paid as it was renewed: kept as paid, no new invoice')
invoice['cancel_fails'] = False

# The free room: an opening past FREE_ROOM_SHARE of the LSP's liquidity is refused.
g.capacity.update(side=1100 * CKB, free=2000 * CKB, fits=3)
channels[:] = [{'channel_id': 'c-t', 'local_balance': hex(1000 * CKB), 'state': {'state_name': 'ChannelReady'}},
               {'channel_id': 'c-u', 'local_balance': hex(900 * CKB), 'state': {'state_name': 'ChannelReady'}},
               {'channel_id': 'c-public', 'local_balance': hex(50000 * CKB), 'state': {'state_name': 'ChannelReady'}}]
g.channels_seen['at'] = None
g.tenant_channels_seen['at'] = -60.0
# The control: no cap (testnet) lets it through.
check(rpc('open_tenant_channel')[1], 'no cap: the opening goes to the LSP')
g.opening_now.discard(T)
g.FREE_ROOM_SHARE = 0.5
# 1,900 in tenant channels + 1,100 more = 3,000, over half of 1,900 + 2,000 (the public channel is not free room).
body, reached = rpc('open_tenant_channel')
check(body.get('error', {}).get('code') == -32007 and not reached, 'past the cap: refused before the LSP is asked')
cap = http('/lsp/capacity', None, None)[1]
check(cap['can_open'] is False and cap['free_room_full'] is True and cap['opening_fee'] == 500 * CKB and cap['room'] == 1000 * CKB
      and cap['side'] == 1100 * CKB, '/capacity says it, with the fee, the room and all the LSP puts in')
g.capacity['free'] = 10000 * CKB
check(rpc('open_tenant_channel')[1], 'with more free cells, under the cap: the opening goes on')

# Once per wallet (any channel of it, open or closed):
# /capacity?wallet=<lock> says what an opening from that wallet owes, so the page puts the fee on top
# only when it is due.
g.FREE_ROOM_SHARE = 0
W = '0x' + '11' * 32 + ':type:0x' + '22' * 20
V = '0x' + '33' * 32 + ':type:0x' + '22' * 20
g.fees['w-closed'] = {'fee': g.OPENING_FEE, 'since': 0, 'paid': 1, 'wallet': W, 'closed_at': 1.0}


def ask(wallet, ip='203.0.113.7'):
    req = urllib.request.Request(base + '/lsp/capacity?wallet=' + urllib.parse.quote(wallet), headers={'x-real-ip': ip})
    try:
        r = urllib.request.urlopen(req)
        return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b'{}')


def fee_for(wallet, ip='203.0.113.7'):
    return ask(wallet, ip)[1].get('opening_fee')


check(fee_for(W) == 0, '/capacity for a wallet whose paid channel is closed: no fee')
check(fee_for(V) == 500 * CKB, 'control: another wallet owes the fee')
check(fee_for('0x11:type:0x22') == 500 * CKB and fee_for('nonsense') == 500 * CKB, 'control: what is not a lock is the plain fee')
g.fees['w-closed']['reopened'] = 'someone'
check(fee_for(W) == 0, 'one that let another in before (the earlier rule) still owes nothing')
del g.fees['w-closed']['reopened']

# Asked often from one address (past 20 asks a minute, a wallet that had paid was once told the
# whole fee). The gateway answers from its own record, so the answer never changes.
check([fee_for(W, '198.51.100.9') for _ in range(25)] == [0] * 25, 'asked 25 times from one address, a wallet that paid: no fee each time')
check([fee_for(V, '198.51.100.9') for _ in range(4)] == [500 * CKB] * 4, 'and a wallet that never paid: the fee')
X = '0x' + '44' * 32 + ':type:0x' + '22' * 20
g.fees['x-open'] = {'fee': g.OPENING_FEE, 'since': 0, 'paid': 1, 'wallet': X}
tenants_listed.append({'tenant_id': 'x-open', 'private_channel_id': 'c-x'})
channels.append({'channel_id': 'c-x', 'local_balance': hex(0), 'state': {'state_name': 'ChannelReady'}})
code, body = ask(X, '198.51.100.9')
check(code == 200 and body.get('opening_fee') == 0, 'a wallet whose paid channel is open: no fee, a second balance opens free')
# The LSP not answering changes nothing either.
Y = '0x' + '55' * 32 + ':type:0x' + '22' * 20
g.fees['y-open'] = {'fee': g.OPENING_FEE, 'since': 0, 'paid': 1, 'wallet': Y}
real_operator = g.operator
def lsp_down(method, params):
    if method in ('lsp_list_tenants', 'list_channels'):
        raise RuntimeError('timed out')
    return real_operator(method, params)
g.operator = lsp_down
code, body = ask(Y, '198.51.100.12')
check(code == 200 and body.get('opening_fee') == 0, 'the LSP not answering: still no fee for a wallet that paid')
check(fee_for(V, '198.51.100.12') == 500 * CKB, 'control: and the fee for one that never paid')

# /lsp/fee for an opening from a wallet that paid before, with the LSP not answering: nothing due,
# no invoice made (a wallet that paid before must not pay twice).
g.fees[T] = {'fee': g.OPENING_FEE, 'since': 0, 'paid': None, 'wallet': Y}
made_before = invoice['made']
code, body = http('/lsp/fee', {})
check(code == 200 and body == {'due': 0, 'invoice': None} and invoice['made'] == made_before and g.fees[T].get('waived_by') == 'y-open',
      '/lsp/fee with the LSP not answering: waived, nothing due, no invoice')
g.operator = real_operator
invoice['status'] = 'Open'
g.fees[T] = {'fee': g.OPENING_FEE, 'since': 0, 'paid': None, 'wallet': '0x' + '66' * 32 + ':type:0x' + '22' * 20}
code, body = http('/lsp/fee', {})
check(code == 200 and body.get('due') == 500 * CKB and body.get('invoice') and invoice['made'] == made_before + 1,
      'control: a wallet that never paid gets its fee invoice')
print('all ok', flush=True)
os._exit(0)
