"""Fiber balances of a token (gateway.py FIBER_TOKENS). An opening of a token not
named here is refused before the LSP builds it; one of a named token whose wallet owes the opening fee
and no price can say it is refused too. The fee of a token channel is owed in the token, the same
dollars as the CKB fee, once per wallet: its invoice is made in the token. The free room counts CKB
channels only, and /lsp/capacity says each token's fee, room, cap and how many openings the LSP's own
token can still fund, by its cells and less those under way. Each with its control. The LSP is a stand-in. Run: python3 test_gateway_tokens.py"""
import json, os, sys, tempfile, threading, time, urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
RUSD = {'code_hash': '0x1142755a044bf2ee358cba9f2da187ce928c91cd4dc8692ded0337efa677d21a', 'hash_type': 'type',
        'args': '0x878fcc6f1f08d48e87bb1c3b3d5083f23f8a39c5d5c764f253b55b998526439b'}
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'), OPENING_FEE_CKB='500', SPEND_USD='25',
                  FIBER_TOKENS=json.dumps({'RUSD': {**RUSD, 'usd': 1, 'decimals': 8, 'room': 10 * 10**8}}))
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

CKB = 10**8
T = 'ab' * 32
WALLET = '0x' + '9b' * 32 + ':type:0x' + '81' * 20
g.save = lambda: None
g.tenants.update({'tok': T})
g.live_tenants = lambda: {T}
g.FEE_CHECK_SECONDS = 0
g.WALLET_CAP = 0
g.funding_wallet = lambda body: WALLET

lsp_calls = []
g.lsp = lambda body, token: (lsp_calls.append(body['method']), {'jsonrpc': '2.0', 'id': 1, 'result': {'channel_id': '0xc'}})[1]
made = []
channels = []


def operator(method, params):
    if method == 'get_invoice':
        return {'status': 'Open'}
    if method == 'new_invoice':
        made.append(params)
        return {'invoice_address': f'fibt-fee-{len(made)}', 'invoice': {'data': {'payment_hash': f'0xfee{len(made)}'}}}
    if method == 'cancel_invoice':
        return {'status': 'Cancelled'}
    if method == 'lsp_list_tenants':
        return {'tenants': [{'tenant_id': T, 'private_channel_id': 'c-t'}]}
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


def rpc(method, params=None):
    before = len(lsp_calls)
    code, body = http('/lsp/rpc', {'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': [params or {}]})
    return body, len(lsp_calls) > before


lock = {'code_hash': WALLET.split(':')[0], 'hash_type': 'type', 'args': WALLET.split(':')[2]}


def opening(token=None):
    return {'pubkey': g.LSP_PUBKEY, 'funding_amount': hex(5 * CKB), 'funding_lock_script': lock,
            **({'funding_udt_type_script': token} if token else {})}


def settle():
    with g.lock:
        g.opening_now.discard(T)
        g.building.pop(T, None)
        g.still_building.pop(T, None)


http('/lsp/hello', {'backup_version': 0})

# Which token an opening asks for.
check(g.opening_token({'params': [opening()]}) is None, 'a CKB opening asks for no token')
check(g.opening_token({'params': [opening(RUSD)]}) == 'RUSD', 'an RUSD opening is named RUSD')
OTHER = {**RUSD, 'args': '0x' + '00' * 32}
check(g.opening_token({'params': [opening(OTHER)]}) == '', 'another xUDT is not a token named here')

# The fee in a token: the CKB fee's dollars, rounded up to a cent of the token.
now = int(time.time())
g.spend_price = {'usd': 0.001386, 'at': now, 'from': {}}
check(g.token_fee('RUSD') == 70_000_000, f'500 CKB at $0.001386 is $0.693: 0.70 RUSD ({g.token_fee("RUSD")})')
g.spend_price = {'usd': 0.0014, 'at': now, 'from': {}}
check(g.token_fee('RUSD') == 70_000_000, 'at $0.0014, exactly 0.70 RUSD')
g.spend_price = {'usd': 0.0014, 'at': now - g.SPEND_STALE - 1, 'from': {}}
check(g.token_fee('RUSD') is None, 'a stale price prices no fee')
check(g.token_spend_max('RUSD') == 25 * 10**8, 'the cap in RUSD is SPEND_USD of it: 25 RUSD')

# An opening of a token not named here: refused before the LSP is asked; control, RUSD goes on.
g.spend_price = {'usd': 0.0014, 'at': now, 'from': {}}
body, reached = rpc('open_tenant_channel', opening(OTHER))
check(body.get('error', {}).get('code') == -32010 and not reached, 'a token not named here: refused, the LSP not asked')
settle()
body, reached = rpc('open_tenant_channel', opening(RUSD))
check(reached and 'error' not in body, 'control: an RUSD opening goes to the LSP')
check(g.wallet_opened[T].get('token') == 'RUSD' and g.wallet_opened[T].get('token_fee') == 70_000_000,
      'its token and its fee as priced at the opening are kept')
settle()

# A wallet that owes the fee, with no price for it in the token: refused; control, CKB goes on.
g.spend_price = None
body, reached = rpc('open_tenant_channel', opening(RUSD))
check(body.get('error', {}).get('code') == -32011 and not reached, 'no price for the fee in RUSD: refused before the LSP')
settle()
body, reached = rpc('open_tenant_channel', opening())
check(reached and 'error' not in body, 'control: a CKB opening needs no price and goes on')
settle()

# Funded, the RUSD channel owes its fee in RUSD; its invoice is made in RUSD.
g.spend_price = {'usd': 0.0014, 'at': now, 'from': {}}
g.wallet_opened[T] = {'key': 'k', 'channel': '0xc', 'funded': 5 * CKB, 'at': now, 'token': 'RUSD', 'token_fee': 70_000_000}
rpc('submit_signed_funding_tx')
check(g.fees.get(T, {}).get('token') == 'RUSD' and g.fees[T]['token_fee'] == 70_000_000, 'a funded RUSD channel owes the fee in RUSD')
hello = http('/lsp/hello', {'backup_version': 0})[1]
check(hello.get('fee_token') == 'RUSD' and hello.get('fee_due_token') == 70_000_000 and hello.get('fee_due') == 500 * CKB,
      'hello says the fee in RUSD, beside the CKB it stands for')
code, fee = http('/lsp/fee', {})
inv = made[-1]
check(code == 200 and fee.get('invoice') == f'fibt-fee-{len(made)}' and fee.get('fee_token') == 'RUSD',
      '/lsp/fee hands over the fee invoice, said in RUSD')
check(int(inv['amount'], 16) == 70_000_000 and inv.get('udt_type_script') == RUSD, 'the invoice is 0.70 RUSD, of the RUSD script')
body, reached = rpc('new_invoice')
check(body.get('error', {}).get('code') == -32006 and 'RUSD' in body['error']['message'] and not reached,
      'unpaid: no other invoice, and the refusal names the fee in RUSD')

# Control: a CKB channel's fee invoice is in CKB, with no token.
g.fees.pop(T)
g.wallet_opened[T] = {'key': 'k', 'channel': '0xd', 'funded': 140 * CKB, 'at': now}
rpc('submit_signed_funding_tx')
http('/lsp/fee', {})
check(int(made[-1]['amount'], 16) == 500 * CKB and 'udt_type_script' not in made[-1], 'control: a CKB fee invoice is 500 CKB, no token')

# Once per wallet, whichever it was paid in: the wallet paid its fee in RUSD, a CKB opening owes none.
g.fees[T] = {'fee': 500 * CKB, 'since': 0, 'paid': 1, 'wallet': WALLET, 'token': 'RUSD', 'token_fee': 70_000_000}
check(g.opening_fee_for(WALLET) == 0, 'a wallet that paid its fee in RUSD owes none in CKB')
code, cap = http('/lsp/capacity?wallet=' + urllib.parse.quote(WALLET), None, None)
check(cap['opening_fee'] == 0 and cap['tokens']['RUSD']['opening_fee'] == 0, '/capacity: nothing owed in either')

# /capacity per token: room, cap, what the LSP holds and the openings it funds. Read after the RUSD
# opening above was submitted: it is on chain, no longer under way.
g.capacity.update(side=299 * CKB, free=5000 * CKB, fits=10, tokens={'RUSD': 25 * 10**8}, checked=int(time.time()) + g.TOKEN_SEEN_AFTER + 1)
code, cap = http('/lsp/capacity', None, None)
r = cap['tokens']['RUSD']
check(r['room'] == 10 * 10**8 and r['spend_max'] == 25 * 10**8 and r['held'] == 25 * 10**8 and r['channels_left'] == 2
      and r['can_open'] and r['opening_fee'] == 70_000_000 and r['script'] == RUSD and r['decimals'] == 8,
      '/capacity says RUSD: 10 room, 25 cap, 25 held, 2 openings left, the fee 0.70')
g.capacity['tokens'] = {'RUSD': 9 * 10**8}
r = http('/lsp/capacity', None, None)[1]['tokens']['RUSD']
check(r['channels_left'] == 0 and r['can_open'] is False, 'with less RUSD than one room: no RUSD opening')
check(http('/lsp/capacity', None, None)[1]['can_open'], 'control: a CKB opening still can')

# By its cells too: one cell funds one opening at a time (30 RUSD in one cell once said 3
# openings left, and of two asked at once the second was aborted by the LSP).
check(g.token_openings_fit([30 * 10**8], 10 * 10**8) == 1 and g.token_openings_fit([10 * 10**8] * 3, 10 * 10**8) == 3
      and g.token_openings_fit([5 * 10**8, 5 * 10**8, 10 * 10**8], 10 * 10**8) == 2 and g.token_openings_fit([], 10 * 10**8) == 0,
      'openings that fit at once are counted by cells, two small ones making one')
g.capacity.update(tokens={'RUSD': 30 * 10**8}, token_fits={'RUSD': 1}, checked=int(time.time()))
r = http('/lsp/capacity', None, None)[1]['tokens']['RUSD']
check(r['channels_left'] == 1 and r['can_open'], '30 RUSD in one cell: 1 opening left, not 3')
g.capacity['token_fits'] = {'RUSD': 3}
check(http('/lsp/capacity', None, None)[1]['tokens']['RUSD']['channels_left'] == 3, 'control: in three cells of 10, 3')
# Less those under way: one being built, then one submitted until a capacity read sees the chain after it.
T2, T3 = 'cd' * 32, 'ef' * 32
g.building[T2] = time.monotonic()
g.wallet_opened[T2] = {'token': 'RUSD'}
check(http('/lsp/capacity', None, None)[1]['tokens']['RUSD']['channels_left'] == 2, 'an RUSD opening being built holds its cells: 2')
g.wallet_opened[T2] = {}
check(http('/lsp/capacity', None, None)[1]['tokens']['RUSD']['channels_left'] == 3, 'control: a CKB opening being built holds no RUSD')
del g.building[T2]
now = int(time.time())
g.token_submitted[T3] = ('RUSD', now)
g.capacity['checked'] = now
check(http('/lsp/capacity', None, None)[1]['tokens']['RUSD']['channels_left'] == 2, 'an RUSD opening submitted, not read on chain since: 2')
g.capacity['checked'] = now + g.TOKEN_SEEN_AFTER + 1
check(http('/lsp/capacity', None, None)[1]['tokens']['RUSD']['channels_left'] == 3 and T3 not in g.token_submitted,
      'once a capacity read comes after it, the chain counts it: 3')
g.capacity.pop('token_fits')

# The free room counts CKB channels only: a token channel's balance is in the token.
g.FREE_ROOM_SHARE = 0.5
# One more opening (1,000) against half of 5,000 free: fits, unless 10,000 CKB more are in use.
g.capacity.update(side=1000 * CKB, free=5000 * CKB)
channels[:] = [{'channel_id': 'c-t', 'local_balance': hex(10**12), 'state': {'state_name': 'ChannelReady'},
                'funding_udt_type_script': RUSD}]
g.channels_seen['at'] = None
g.tenant_channels_seen['at'] = -60.0
check(not g.free_room_full(), 'a token channel with a large balance takes no CKB free room')
channels[0].pop('funding_udt_type_script')
g.channels_seen['at'] = None
check(g.free_room_full(), 'control: the same balance in a CKB channel does')

# An invoice's token, as fnn's parse_invoice packs it (molecule), read back.
def packed(script):
    code, args = bytes.fromhex(script['code_hash'][2:]), bytes.fromhex(script['args'][2:])
    body = code + bytes([{'data': 0, 'type': 1, 'data1': 2}[script['hash_type']]]) + len(args).to_bytes(4, 'little') + args
    return '0x' + ((16 + len(body)).to_bytes(4, 'little') + (16).to_bytes(4, 'little') + (48).to_bytes(4, 'little') + (49).to_bytes(4, 'little') + body).hex()


real = '0x550000001000000030000000310000001142755a044bf2ee358cba9f2da187ce928c91cd4dc8692ded0337efa677d21a0120000000878fcc6f1f08d48e87bb1c3b3d5083f23f8a39c5d5c764f253b55b998526439b'
check(g.script_unpacked(real) == RUSD and g.script_unpacked(packed(RUSD)) == RUSD, 'an invoice udt_script reads as RUSD (one from a test LSP)')
other = {'code_hash': '0x' + '77' * 32, 'hash_type': 'data1', 'args': '0x'}
check(g.script_unpacked(packed(other)) == other and g.script_unpacked('0x1234') is None and g.script_unpacked(real[:-2]) is None,
      'any script reads back, a cut one does not')
check(g.invoice_token({'udt_script': real}) == 'RUSD' and g.invoice_token({'udt_script': packed(other)}) == '' and g.invoice_token({}) is None,
      'an invoice asks RUSD, a token not opened here, or CKB')

# The notices say what a balance holds.
n = g.held_notice('0x' + 'aa' * 32, 5 * 10**8, 'RUSD')
check(n['body'].startswith('5 RUSD is held') and n['unit'] == 'RUSD' and n['amount'] == '5' and 'ckb' not in n, 'a payment held in RUSD is said in RUSD')
check(g.held_notice('0x' + 'aa' * 32, 5 * 10**8)['ckb'] == '5', 'control: one in CKB as before')
check('what it holds goes back' in g.idle_notice(0, 'RUSD')['body'] and 'its CKB go back' in g.idle_notice(0)['body'],
      'an unused balance in RUSD: what it holds goes back; control: in CKB its CKB')

# /capacity says how a token's code is found, for the signer, and what its pay links offer.
g.TOKENS['RUSD']['cell_dep'] = {'type_id_args': '0x97d30b723c0b2c66e9cb8d4d0df4ab5d7222cbb00d4a9a2055ce2e5d7f0d8b0f'}
r = http('/lsp/capacity', None, None)[1]['tokens']['RUSD']
check(r['cell_dep'] == g.TOKENS['RUSD']['cell_dep'] and r['link_most'] == 25, '/capacity says the code cell and 25 whole RUSD a link offers')
print('all passed')
