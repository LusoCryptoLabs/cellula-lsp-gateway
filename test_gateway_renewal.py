"""The opening fee renewed (gateway.py, OPENING_FEE_RENEW_DAYS; 2026-11-26). A wallet's paid fee
covers a period; after it a wallet with a channel open owes the renewal, once per wallet, and a
wallet with none owes it as the fee of its next opening. Each rule with its control: off changes
nothing; 364 days owes nothing and 366 owes one; two years unpaid owes one, not two; told ahead and
at the date; what waits and what does not; the CKB owed is kept; paid ahead runs from the date, paid
late from the payment; two devices pay once; a closed channel owes nothing until the next opening;
rent held by a renewal is given back. The LSP and the clock are stand-ins.
Run: python3 test_gateway_renewal.py"""
import json, os, sys, tempfile, threading, time as real_time, urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'), GATEWAY_FEES=os.path.join(tmp, 'fees.json'),
                  GATEWAY_RENEWALS=os.path.join(tmp, 'renewals.json'), GATEWAY_RENTS=os.path.join(tmp, 'rents.json'))
for name in [k for k in os.environ if k.startswith('OPENING_FEE')]:
    os.environ.pop(name)
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

CKB, DAY = 10**8, 86400
FEE, RENEWAL = 500 * CKB, 300 * CKB


class Clock:
    """The time module with a clock the test moves: `off` seconds ahead of the real one."""
    off = 0

    def time(self):
        return real_time.time() + self.off

    def monotonic(self):
        return real_time.monotonic() + self.off

    def __getattr__(self, name):
        return getattr(real_time, name)


clock = Clock()
g.time = clock
g.save = lambda: None
g.FEE_CHECK_SECONDS = 0
W = '0x' + '11' * 32 + ':type:0x' + '22' * 20
V = '0x' + '33' * 32 + ':type:0x' + '22' * 20
channel = {}  # tenant -> its channel's state at the LSP
invoices, paid_hashes, cancelled, lsp_calls, pushes = [], set(), [], [], []


def operator(method, params):
    if method == 'get_invoice':
        return {'status': 'Paid' if params['payment_hash'] in paid_hashes else 'Open'}
    if method == 'new_invoice':
        n = len(invoices)
        invoices.append({'invoice': f'fibt-{n}', 'hash': f'0xh{n}', 'amount': int(params['amount'], 16), 'what': params['description'],
                         'token': params.get('udt_type_script')})
        return {'invoice_address': f'fibt-{n}', 'invoice': {'data': {'payment_hash': f'0xh{n}'}}}
    if method == 'cancel_invoice':
        if params['payment_hash'] in paid_hashes:
            raise RuntimeError('paid')
        cancelled.append(params['payment_hash'])
        return {}
    return {'runtime_status': 'hot'}


g.operator = operator
g.tenant_list = lambda fresh=False: [{'tenant_id': t, 'private_channel_id': 'c-' + t} for t in channel]
g.channel_list = lambda: [{'channel_id': 'c-' + t, 'state': {'state_name': s}, 'local_balance': '0x0'} for t, s in channel.items()]
g.tenant_info = lambda t, need: {'invoice_pubkey': '02' + t[:2] * 32}
g.live_tenants = lambda: set(channel)
g.live_lately = lambda: set(channel)
g.tell = lambda t, message: pushes.append((t, message))
g.ckb_call = lambda method, params: None
g.rent_apply = lambda: None
g.lsp = lambda body, token: (lsp_calls.append(body['method']), {'jsonrpc': '2.0', 'id': 1, 'result': {}})[1]

failed = []


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what, flush=True)
    if not cond:
        failed.append(what)


def setting(days=365, notice=14, gate='aware'):
    g.OPENING_FEE, g.RENEW, g.RENEW_NOTICE, g.RENEW_FEE, g.RENEW_GATE = FEE, int(days * DAY), int(notice * DAY), RENEWAL, gate


def fresh():
    for x in (g.fees, g.renewals, g.rents, channel, g.renew_aware, g.renew_checked, g.fee_checked, g.leases, paid_hashes):
        x.clear()
    for x in (invoices, cancelled, lsp_calls, pushes):
        del x[:]
    g.tenants.clear()
    clock.off = 0
    setting()


def paid(u, wallet, token=None):
    """`u` opened from `wallet` now and paid its opening fee; its channel is open."""
    g.fees[u] = {'fee': FEE, 'since': int(clock.time()), 'paid': int(clock.time()), 'wallet': wallet}
    g.tenants['tok-' + u] = u
    channel[u] = 'ChannelReady'


def second(u, first, wallet):
    """`u`: a second balance of `wallet`, waived by `first`'s paid fee; its channel is open."""
    g.fees[u] = {'fee': FEE, 'since': int(clock.time()), 'paid': int(clock.time()), 'wallet': wallet, 'waived_by': first}
    g.tenants['tok-' + u] = u
    channel[u] = 'ChannelReady'


def days(n):
    """Move the clock to `n` days after the start, with a round as the gateway's watch makes."""
    clock.off = n * DAY
    g.renew_once()


srv = g.ThreadingHTTPServer(('127.0.0.1', 0), g.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f'http://127.0.0.1:{srv.server_address[1]}'


def http(path, body=None, tenant=None):
    headers = {'content-type': 'application/json', 'x-real-ip': '203.0.113.7'}
    if tenant:
        headers.update(authorization='Bearer tok-' + tenant, **{'x-device': 'dev-' + tenant})
    req = urllib.request.Request(base + path, json.dumps(body).encode() if body is not None else None, headers)
    try:
        r = urllib.request.urlopen(req)
        return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b'{}')


def hello(t, aware=True):
    return http('/lsp/hello', {'backup_version': 0, **({'renewals': True} if aware else {})}, t)[1]


def rpc(t, method, **first):
    """The error code the gateway answers a tenant's call with, or None when it went to the LSP."""
    before = len(lsp_calls)
    body = http('/lsp/rpc', {'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': [first]}, t)[1]
    code = body.get('error', {}).get('code')
    assert code is not None or len(lsp_calls) > before, body
    return code


def capacity(wallet):
    return http('/lsp/capacity?wallet=' + urllib.parse.quote(wallet))[1]


def renewal(t):
    return http('/lsp/renewal', {}, t)[1]


def pay(invoice):
    paid_hashes.add(next(x['hash'] for x in invoices if x['invoice'] == invoice))


A, B, N, M = 'a1' * 32, 'b2' * 32, 'c3' * 32, 'd4' * 32

# Off (the default): a wallet whose fee was paid long ago is told and owes nothing, and the answers
# are the ones from before, key for key. The control is the same state with the setting on.
fresh()
g.RENEW = 0
paid(A, W)
days(800)
HELLO_KEYS = ['runtime_status', 'tenant_id', 'backup_version', 'fee_due', 'idle_close_at']
CAPACITY_KEYS = ['channels_left', 'can_open', 'checked', 'opening', 'waiting', 'opening_fee', 'room', 'side', 'outside_most', 'free_room_full',
                 'wallet_open', 'wallet_most']
check(list(hello(A)) == HELLO_KEYS, 'off: hello says what it said before, no key more')
check(list(capacity(W)) == CAPACITY_KEYS and capacity(W)['opening_fee'] == 0, 'off: /capacity too, and a wallet that paid opens free for ever')
check(rpc(A, 'new_invoice') is None and rpc(A, 'send_payment', invoice='x') is None, 'off: nothing waits')
check(http('/lsp/renewal', {}, A)[0] == 404, 'off: there is no renewal to ask for')
check(not pushes and not g.renewals and not os.path.exists(os.environ['GATEWAY_RENEWALS']), 'off: nobody is told, nothing is recorded')
g.fee_owed(N, W)
check(g.fee_due(N) == 0 and 'kind' not in g.fees[N], 'off: a later opening of that wallet is waived, as before')
setting()
g.renew_once()
check(set(hello(A)) > set(HELLO_KEYS) and 'renew_seconds' in capacity(W) and pushes, 'THE CONTROL: on, the same wallet is told and the answers say so')

# One wallet, one channel, through its first year.
fresh()
paid(A, W)
days(300)
check(not pushes and list(hello(A)) == HELLO_KEYS, 'THE CONTROL: at 300 days nobody is told and hello says nothing of a renewal')
days(351)
check([(t, m['kind']) for t, m in pushes] == [(A, 'renewal')], 'at 351 days, 14 before the year, the person is told by a push')
said = hello(A)
check(said['renewal_at'] == g.fees[A]['paid'] + 365 * DAY and said['renewal_due'] == 0 and said['renewal_fee'] == RENEWAL,
      'and hello says the date, the amount, and that nothing is owed yet')
check(pushes[0][1]['renews'] == real_time.strftime('%Y-%m-%d', real_time.gmtime(said['renewal_at'])), 'the push names the date')
days(364)
check(len(pushes) == 1, 'told once, not every round')
check(g.renew_due(A) == 0 and rpc(A, 'new_invoice') is None and rpc(A, 'send_payment', invoice='x') is None,
      'at 364 days the wallet owes nothing and nothing waits')
check(capacity(W)['opening_fee'] == 0, 'and another opening of it is still free')
days(366)
check(g.renew_due(A) == RENEWAL, 'at 366 days it owes one renewal')
check([m['kind'] for _, m in pushes] == ['renewal', 'renewal_due'] and pushes[1][1]['ckb'] == '300', 'and is told at that moment, with the CKB')
said = hello(A)
check(said['renewal_due'] == RENEWAL and said['fee_due'] == 0, 'hello says it as a renewal, not as the opening fee')
check(rpc(A, 'new_invoice') == -32012 and rpc(A, 'send_payment', invoice='fibt-someone') == -32012, 'a new invoice and a new payment wait for it')
check(rpc(A, 'shutdown_channel') is None and rpc(A, 'list_channels') is None and rpc(A, 'get_payment') is None,
      'closing, reading and what is under way do not wait: the CKB can always be taken out')
due = renewal(A)
check(due['invoice'] == 'fibt-0' and invoices[0]['amount'] == RENEWAL and invoices[0]['what'] == 'Renewal', '/lsp/renewal hands out its invoice, on the LSP node')
check(rpc(A, 'send_payment', invoice='fibt-0') is None, "and the renewal's own payment goes through")
check(http('/lsp/fee', {}, A)[1] == {'due': 0, 'invoice': None}, '/lsp/fee still says nothing is due: a page from before pays nothing it was not told')

# The CKB owed is kept, however the price or the setting moves.
g.RENEW_FEE = 900 * CKB
check(g.renew_due(A) == RENEWAL and renewal(A)['renewal_due'] == RENEWAL, 'the renewal owed keeps the CKB it was owed in')

# Two years unpaid: one renewal, not two; and paid late, the next year runs from the payment.
days(800)
check(g.renew_due(A) == RENEWAL and len([m for _, m in pushes if m['kind'] == 'renewal_due']) == 1, 'after two years unpaid it owes one renewal, said once')
invoice = renewal(A)['invoice']
pay(invoice)
at = int(clock.time())
check(g.renew_due(A) == 0 and rpc(A, 'new_invoice') is None, 'paid: nothing owed, nothing waits')
check(abs(g.renewals[W]['until'] - (at + 365 * DAY)) <= 2 and len(g.renewals[W]['paid']) == 1, 'paid late, it is covered a year from the payment, one renewal charged')
check('renewal_at' not in hello(A), 'and hello says nothing of a renewal again')
g.RENEW_FEE = RENEWAL
days(800 + 300)
check(len(pushes) == 2, 'THE CONTROL: 300 days after that payment nobody is told')
days(800 + 366)
days(800 + 366 + 15)
check(g.renew_due(A) == RENEWAL and len(g.renewals[W]['paid']) == 1, 'and a year after it the next one is owed')

# A page from before renewals: not held by what it cannot pay, unless the gate is set to all.
fresh()
paid(A, W)
days(351)
days(366)
hello(A, aware=False)
check(g.renew_due(A) == RENEWAL and rpc(A, 'new_invoice') is None, 'a page that never said `renewals` is not held (gate: aware)')
g.RENEW_GATE = 'all'
check(rpc(A, 'new_invoice') == -32012 and rpc(A, 'shutdown_channel') is None, 'with the gate at all it waits too, and can still close')
g.RENEW_GATE = 'aware'
hello(A)
check(rpc(A, 'new_invoice') == -32012, 'THE CONTROL: the same tenant once its page said `renewals` waits')

# Paid ahead: from the day it is told, and the year runs from the date, so nothing is lost.
fresh()
paid(A, W)
first = g.fees[A]['paid']
days(340)
check(renewal(A) == {'invoice': None, 'renewal_due': 0}, 'THE CONTROL: before it is told there is no invoice to pay ahead')
days(351)
hello(A)
ahead = renewal(A)
check(ahead['invoice'] and ahead['renewal_due'] == 0 and rpc(A, 'new_invoice') is None, 'told, it may be paid ahead, and nothing waits meanwhile')
pay(ahead['invoice'])
check(g.renew_due(A) == 0 and g.renewals[W]['until'] == first + 2 * 365 * DAY, 'paid ahead, the next year runs from the date, not from the payment')
days(366)
check(g.renew_due(A) == 0 and rpc(A, 'new_invoice') is None and len(pushes) == 1, 'and at the date nothing is owed or said')

# Two devices: one wallet, two channels, one renewal.
fresh()
paid(A, W)
second(B, A, W)
days(351)
check(sorted(t for t, _ in pushes) == sorted([A, B]), 'both devices of the wallet are told')
days(366)
hello(A), hello(B)
check(rpc(A, 'new_invoice') == -32012 and rpc(B, 'new_invoice') == -32012, 'both wait for the one renewal')
ia, ib = renewal(A)['invoice'], renewal(B)['invoice']
check(ia == ib and len(invoices) == 1, 'and are handed the same invoice, so it is paid once')
pay(ia)
check(rpc(B, 'new_invoice') is None and rpc(A, 'new_invoice') is None and len(g.renewals[W]['paid']) == 1, 'paid from one, neither waits: once per wallet')
paid(N, V)
check(g.renew_due(N) == 0 and 'renewal_at' not in hello(N), 'THE CONTROL: another wallet, paid today, is told and owes nothing')

# A wallet with no channel open owes nothing until it opens again; then the opening owes it.
fresh()
paid(A, W)
channel[A] = 'Closed'
days(351)
days(364)
check(not pushes and W not in g.renewals, 'a wallet with no open channel is not told')
check(capacity(W)['opening_fee'] == 0 and 'opening_fee_kind' not in capacity(W), 'THE CONTROL: at 364 days its next opening is free')
days(366)
days(800)
check(not pushes and W not in g.renewals, 'and past its year, with no channel, it owes nothing and is told nothing')
said = capacity(W)
check(said['opening_fee'] == RENEWAL and said['opening_fee_kind'] == 'renewal' and said['renewal_fee'] == RENEWAL, '/capacity says its next opening owes the renewal, by name')
check(capacity(V)['opening_fee'] == FEE and 'opening_fee_kind' not in capacity(V), 'THE CONTROL: a wallet that never paid is told the opening fee')
g.fee_owed(N, W)
g.tenants['tok-' + N] = N
channel[N] = 'ChannelReady'
check(g.fees[N]['fee'] == RENEWAL and g.fees[N]['kind'] == 'renewal' and g.fee_due(N) == RENEWAL, 'the opening owes the renewal as its fee')
said = hello(N)
check(said['fee_due'] == RENEWAL and said['fee_kind'] == 'renewal' and rpc(N, 'new_invoice') == -32006, 'hello says it as the fee of that opening, and it is paid first as one is')
fee = http('/lsp/fee', {}, N)[1]
pay(fee['invoice'])
at = int(clock.time())
check(g.fee_due(N) == 0 and abs(g.renewals[W]['until'] - (at + 365 * DAY)) <= 2, 'paid, the wallet is covered a year from then')
g.fee_owed(M, W)
check(g.fee_due(M) == 0 and capacity(W)['opening_fee'] == 0, 'and its next opening is free again')
g.renew_once()
check(g.renew_due(N) == 0 and not pushes, 'nothing more is owed for the channel just opened')

# Owed with a channel open, then closed and opened again: the same CKB, owed once.
fresh()
paid(A, W)
days(351)
days(366)
g.RENEW_FEE = 900 * CKB
channel[A] = 'Closed'
g.fee_owed(N, W)
g.tenants['tok-' + N] = N
channel[N] = 'ChannelReady'
check(g.fees[N]['fee'] == RENEWAL, 'a renewal owed keeps its CKB when it becomes the fee of the next opening')
check(g.renew_due(N) == 0 and g.fee_due(N) == RENEWAL, 'and that opening owes it once, not as a fee and a renewal')
pay(http('/lsp/fee', {}, N)[1]['invoice'])
check(g.fee_due(N) == 0 and 'owed' not in g.renewals[W] and g.renew_due(A) == 0, 'paid there, nothing stays owed for the wallet')

# An opening and the open channel both asked: paying one puts the other's invoice away.
fresh()
paid(A, W)
days(351)
days(366)
hello(A)
g.fee_owed(N, W)
g.tenants['tok-' + N] = N
channel[N] = 'ChannelReady'
at_opening = http('/lsp/fee', {}, N)[1]['invoice']
at_wallet = renewal(A)['invoice']
check(at_opening and at_wallet and at_opening != at_wallet, 'THE CONTROL: the open channel and a new opening each hold an invoice for the renewal')
pay(at_wallet)
check(g.renew_due(A) == 0 and g.fee_due(N) == 0 and g.fees[N].get('waived_by'), "the renewal paid, the opening's fee for it is waived")
check(next(x['hash'] for x in invoices if x['invoice'] == at_opening) in cancelled, 'and its invoice is cancelled, so it cannot be paid as well')

# First turned on with fees paid long ago: nobody owes before the notice has run.
fresh()
g.RENEW = 0
paid(A, W)
clock.off = 800 * DAY
setting()
g.renew_once()
hello(A)
check([m['kind'] for _, m in pushes] == ['renewal'] and g.renew_due(A) == 0 and rpc(A, 'new_invoice') is None,
      'turned on with a fee paid 800 days ago, the person is told and nothing waits')
check(abs(hello(A)['renewal_at'] - (clock.time() + 14 * DAY)) <= 2, 'the date is the notice from now')
days(800 + 13)
check(g.renew_due(A) == 0, 'THE CONTROL: 13 days later nothing is owed')
days(800 + 15)
check(g.renew_due(A) == RENEWAL, 'and after the notice it is')

# Rent is another price and neither pays the other; the days a renewal held are given back to it.
fresh()
paid(A, W)
paid(N, V)
start = int(clock.time())
g.rents['0xr1'] = {'pubkey': '02' + A[:2] * 32, 'room': 5000 * CKB, 'paid': start + 360 * DAY, 'start': start + 360 * DAY, 'until': start + 390 * DAY}
g.rents['0xr2'] = {'pubkey': '02' + N[:2] * 32, 'room': 5000 * CKB, 'paid': start + 360 * DAY, 'start': start + 360 * DAY, 'until': start + 390 * DAY}
days(351)
days(366)
check(g.renew_due(A) == RENEWAL, 'a rent paid and running does not pay or put off the renewal')
days(375)
hello(A)
pay(renewal(A)['invoice'])
check(g.renew_due(A) == 0, 'the renewal paid 10 days late')
back = g.rents['0xr1']['until'] - (start + 390 * DAY)
check(abs(back - 10 * DAY) <= 5, 'the 10 days its payments waited are added back to its rent')
check(g.rents['0xr2']['until'] == start + 390 * DAY, "THE CONTROL: another wallet's rent is as it was")
check(len(g.renewals[W]['paid']) == 1 and 'paid' not in g.renewals[V] and g.renew_due(N) == RENEWAL, 'and no rent counted as a renewal')

# A tenant from before the fee, or whose wallet could not be read, owes no renewal.
fresh()
g.fees[A] = {'fee': FEE, 'since': 0, 'paid': int(clock.time()), 'wallet': None}
g.tenants['tok-' + A] = A
channel[A] = 'ChannelReady'
channel[B] = 'ChannelReady'
g.tenants['tok-' + B] = B
days(800)
check(not pushes and g.renew_due(A) == 0 and g.renew_due(B) == 0 and rpc(B, 'new_invoice') is None, 'no wallet on record: never told, never owes')

# A channel in a token pays the renewal in the token; the wallet's CKB channel in CKB; paid once.
fresh()
TOK = {'code_hash': '0x' + 'aa' * 32, 'hash_type': 'type', 'args': '0x' + 'bb' * 20, 'usd': 1, 'decimals': 8, 'room': 10**9}
g.TOKENS['TOK'] = TOK
g.RENEW_USD = 0.5
paid(A, W)
g.fees[A].update(token='TOK', token_fee=10**8)
second(B, A, W)
days(351)
days(366)
said = hello(A)
check(said['renewal_token'] == 'TOK' and said['renewal_fee_token'] == 5 * 10**7 and said['renewal_due'] == RENEWAL,
      'a channel in a token is told the renewal in it: US$0.50 is 0.5 of a dollar token')
hello(B)
ia, ib = renewal(A)['invoice'], renewal(B)['invoice']
made = {x['invoice']: x for x in invoices}
check(made[ia]['amount'] == 5 * 10**7 and made[ia]['token'] == {k: TOK[k] for k in ('code_hash', 'hash_type', 'args')}, 'its invoice is in the token')
check(ia != ib and made[ib]['amount'] == RENEWAL and made[ib]['token'] is None, "THE CONTROL: the wallet's CKB channel is handed one in CKB")
check(rpc(A, 'new_invoice') == -32012 and 'TOK' in http('/lsp/rpc', {'jsonrpc': '2.0', 'id': 1, 'method': 'new_invoice', 'params': [{}]}, A)[1]['error']['message'],
      'and its calls wait, told the amount in the token')
pay(ia)
check(g.renew_due(A) == 0 and g.renew_due(B) == 0 and len(g.renewals[W]['paid']) == 1, 'paid in the token, the wallet owes nothing in CKB either')
check(made[ib]['hash'] in cancelled, 'and the CKB invoice is cancelled')
g.TOKENS.clear()
g.RENEW_USD = 0

# The amount: its own setting, in dollars at the kept price within the fee's floor and ceiling.
fresh()
g.spend_price = {'usd': 0.00075, 'at': int(clock.time()), 'from': 'test'}
g.RENEW_USD, g.OPENING_FEE_FLOOR_CKB, g.OPENING_FEE_CEILING_CKB = 0.5, 200, 3000
check(g.renew_fee_now() == 667 * CKB, 'US$0.50 at US$0.00075 a CKB is 667 CKB, a whole CKB up')
g.spend_price = None
check(g.renew_fee_now() == RENEWAL, 'with no price kept it is OPENING_FEE_RENEW_CKB')
g.spend_price = {'usd': 0.00001, 'at': int(clock.time()), 'from': 'test'}
check(g.renew_fee_now() == 3000 * CKB, "and never past the opening fee's ceiling")
g.RENEW_USD, g.spend_price = 0, None

print(f'{len(failed)} failed' if failed else 'all ok', flush=True)
os._exit(1 if failed else 0)
