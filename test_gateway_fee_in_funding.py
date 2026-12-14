"""The opening fee in the funding (gateway.py, OPENING_FEE_IN_FUNDING): an opening of a CKB channel
whose wallet owes the fee must pay it as an output of the funding to the LSP's own lock, of the fee now
or one said to that wallet at /capacity within the hour. Anything else is refused before the LSP is
asked, a funding the LSP built without it is not handed back, and the fee counts as paid once the
funding is on chain with that output; until then no invoice is asked for it, and the wallet's next
opening is told the fee. Each case with its control. The LSP and the chain are stand-ins.
Run: python3 test_gateway_fee_in_funding.py"""
import json, os, sys, tempfile, threading, urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'), GATEWAY_FEES=os.path.join(tmp, 'fees.json'),
                  GATEWAY_WALLETS=os.path.join(tmp, 'wallets.json'))
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

CKB = 10**8
FEE = 823 * CKB
g.save = lambda: None
g.CHANNELS_FRESH = 0
g.WALLET_BUILT_FRESH = 0
g.FEE_CHECK_SECONDS = 0


def lock_of(n):
    return {'code_hash': '0x' + 'ab' * 32, 'hash_type': 'type', 'args': '0x' + n * 20}


W, V = lock_of('cd'), lock_of('ef')
LSP = {'code_hash': '0x' + '9b' * 32, 'hash_type': 'type', 'args': '0x' + 'a2' * 20}
OTHER = {'code_hash': '0x' + '9b' * 32, 'hash_type': 'type', 'args': '0x' + 'ee' * 20}
TOKEN = {'code_hash': '0x' + '77' * 32, 'hash_type': 'type', 'args': '0x' + '01' * 32}
key = lambda s: f"{s['code_hash']}:{s['hash_type']}:{s['args']}"
active, owned, lsp_calls = {}, {}, []
built = {'drop_fee': False}
chain = {}  # funding tx hash -> its status and outputs, as the CKB node says


def operator(method, params):
    if method == 'node_info':
        return {'default_funding_lock_script': LSP}
    if method == 'lsp_list_tenants':
        return {'tenants': [{'tenant_id': t, 'private_channel_id': c} for t, c in owned.items()]}
    if method == 'list_channels':
        return {'channels': [{'channel_id': c, 'state': {'state_name': s}, 'local_balance': '0x0', 'remote_balance': '0x0',
                              'created_at': '0x0'} for c, s in active.items()]}
    if method == 'get_invoice':
        return {'status': 'Open'}
    if method == 'new_invoice':
        return {'invoice_address': 'fibt-fee', 'invoice': {'data': {'payment_hash': '0xfee'}}}
    return {'runtime_status': 'hot'}


def lsp(body, token):
    t = g.tenants[token]
    lsp_calls.append((body['method'], t))
    if body['method'] == 'open_tenant_channel':
        p = body['params'][0]
        outputs = [{'capacity': p['funding_amount'], 'lock': {'code_hash': '0x' + '33' * 32, 'hash_type': 'type', 'args': '0x'}}]
        data = ['0x']
        fee = p.get('funding_fee_output')
        if fee and not built['drop_fee']:
            outputs.append({'capacity': fee['capacity'], 'lock': fee['lock'], 'type': None})
            data.append('0x')
        outputs.append({'capacity': hex(500 * CKB), 'lock': p['funding_lock_script'], 'type': None})
        data.append('0x')
        active['c-' + t] = 'NegotiatingFunding'
        owned[t] = 'c-' + t
        return {'jsonrpc': '2.0', 'id': 1, 'result': {'channel_id': 'c-' + t, 'unsigned_funding_tx': {'outputs': outputs, 'outputs_data': data}}}
    if body['method'] == 'submit_signed_funding_tx':
        return {'jsonrpc': '2.0', 'id': 1, 'result': {'channel_id': 'c-' + t, 'funding_tx_hash': '0xf' + t[:63]}}
    return {'jsonrpc': '2.0', 'id': 1, 'result': {}}


def ckb_call(method, params):
    if method == 'get_transaction':
        h = params[0]
        if h in chain:
            return chain[h]
        # The funding's first input is a cell of the wallet the test names in `funder`.
        return {'transaction': {'outputs': [{'lock': funder['lock']}]}}
    raise AssertionError(method)


funder = {'lock': W}
g.operator = operator
g.lsp = lsp
g.ckb_call = ckb_call

failed = []


def check(cond, what):
    # Every case is said, a failed one too, so a run before the change shows each one it breaks.
    print(('ok   ' if cond else 'FAIL ') + what, flush=True)
    if not cond:
        failed.append(what)


srv = g.ThreadingHTTPServer(('127.0.0.1', 0), g.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f'http://127.0.0.1:{srv.server_address[1]}'


def http(path, body=None, token=None):
    headers = {'content-type': 'application/json', 'x-real-ip': '203.0.113.7'}
    if token:
        headers.update(authorization='Bearer ' + token, **{'x-device': 'dev-' + token})
    req = urllib.request.Request(base + path, json.dumps(body).encode() if body is not None else None, headers)
    try:
        r = urllib.request.urlopen(req)
        return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b'{}')


def tenant(name):
    t = (name * 32)[:64]
    g.tenants['tok-' + name] = t
    return t


def ask_open(name, wallet, fee_out=None, token=None):
    """`name` asks for an opening funded from `wallet`, paying `fee_out` (lock, shannons) in its funding:
    (its error or None, whether it reached the LSP)."""
    t = tenant(name)
    before = len(lsp_calls)
    p = {'funding_amount': hex(140 * CKB), 'funding_lock_script': wallet, 'shutdown_script': wallet}
    if fee_out:
        p['funding_fee_output'] = {'lock': fee_out[0], 'capacity': hex(fee_out[1])}
    if token:
        p['funding_udt_type_script'] = token
    _, body = http('/lsp/rpc', {'jsonrpc': '2.0', 'id': 1, 'method': 'open_tenant_channel', 'params': [p]}, 'tok-' + name)
    return body.get('error'), any(m == 'open_tenant_channel' and x == t for m, x in lsp_calls[before:])


def submit(name):
    t = tenant(name)
    funder['lock'] = W
    http('/lsp/rpc', {'jsonrpc': '2.0', 'id': 1, 'method': 'submit_signed_funding_tx', 'params': [{
        'signed_funding_tx': {'inputs': [{'previous_output': {'tx_hash': '0x' + 'ab' * 32, 'index': '0x0'}}]}}]}, 'tok-' + name)
    return '0xf' + t[:63]


def on_chain(h, status='committed', fee=FEE, lock=LSP):
    chain[h] = {'tx_status': {'status': status}, 'transaction': {'outputs': [
        {'capacity': hex(140 * CKB), 'lock': lock_of('33')}, {'capacity': hex(fee), 'lock': lock, 'type': None}]}}


def cap(wallet):
    return http('/lsp/capacity?wallet=' + urllib.parse.quote(key(wallet)))[1]


def fresh(on=True):
    for d in (g.fees, active, owned, g.building, g.still_building, g.waiting, chain, getattr(g, 'fee_quotes', {}), g.fee_checked):
        d.clear()
    g.opening_now.clear()
    for name in ('wallet_opened', 'wallet_asking'):
        getattr(g, name, {}).clear()
    getattr(g, 'tenant_map_seen', {})['at'] = -60.0
    built['drop_fee'] = False
    g.OPENING_FEE = FEE
    g.FEE_IN_FUNDING = on
    getattr(g, 'fee_lock_seen', {})['lock'] = None
    g.WALLET_CAP = 0


# /capacity says the lock only when the fee is taken in the funding.
fresh()
c = cap(W)
check(c.get('opening_fee') == FEE and c.get('opening_fee_lock') == LSP, '/capacity: the fee and the LSP lock it is paid to')
fresh(on=False)
check('opening_fee_lock' not in cap(W), 'control: with OPENING_FEE_IN_FUNDING off, no lock is said')

# A wallet that owes the fee: an opening without the fee output is refused before the LSP builds it.
fresh()
err, reached = ask_open('a1', W)
check(not reached and (err or {}).get('code') == -32014 and 'opening_fee_in_funding' in err.get('message', ''),
      'an opening that owes the fee and does not pay it in its funding is refused, the LSP not asked')
check(((err or {}).get('data') or {}).get('opening_fee_lock') == LSP, 'the refusal says the lock to pay')
fresh(on=False)
err, reached = ask_open('a1', W)
check(err is None and reached, 'control: with it off, the same opening reaches the LSP (the fee by invoice after)')

# The fee as said, to the LSP's lock: reaches the LSP, and the funding built goes back.
fresh()
cap(W)
err, reached = ask_open('a2', W, (LSP, FEE))
check(err is None and reached, 'the fee now, to the LSP lock: reaches the LSP and the funding goes back')

# To another lock, or another amount: refused before the LSP.
fresh()
cap(W)
err, reached = ask_open('a3', W, (OTHER, FEE))
check(not reached and (err or {}).get('code') == -32014 and "not the LSP's" in err.get('message', ''), 'the fee to another lock is refused')
err, reached = ask_open('a4', W, (LSP, FEE + 1))
check(not reached and (err or {}).get('code') == -32014, 'a bigger fee than said is refused')
err, reached = ask_open('a5', W, (LSP, FEE - CKB))
check(not reached and (err or {}).get('code') == -32014, 'a smaller fee than said is refused')
err, reached = ask_open('a6', W, (LSP, 0))
check(not reached and (err or {}).get('code') == -32014, 'a fee of nothing is refused')

# The price stepped between /capacity and the opening: the fee said to that wallet within the hour is taken.
fresh()
cap(W)
g.OPENING_FEE = FEE + 5 * CKB
err, reached = ask_open('b1', W, (LSP, FEE))
check(err is None and reached, 'the fee said to this wallet before the price stepped is taken')
err, reached = ask_open('b2', V, (LSP, FEE))
check(not reached and (err or {}).get('code') == -32014, 'control: another wallet, never told that fee, is refused it')
err, reached = ask_open('b3', W, (LSP, FEE + 5 * CKB))
check(err is None and reached, 'and the fee now is taken too')
for f in getattr(g, 'fee_quotes', {}).get(key(W).lower(), {}):
    g.fee_quotes[key(W).lower()][f] -= g.FEE_QUOTE_SECONDS + 1
err, reached = ask_open('b4', W, (LSP, FEE))
check(not reached and (err or {}).get('code') == -32014, 'a fee said more than an hour ago is refused')

# A funding the LSP built without the fee output is not handed back.
fresh()
cap(W)
built['drop_fee'] = True
err, reached = ask_open('c1', W, (LSP, FEE))
check(reached and (err or {}).get('code') == -32014 and 'does not pay the fee' in err.get('message', ''),
      'a funding built without the fee output is refused, not handed back to be signed')

# A token opening pays its fee in the token: a fee output there is refused; without one it goes on.
fresh()
g.TOKENS = {'RUSD': {**TOKEN, 'decimals': 6, 'room': 0}}
g.token_fee = lambda name, usd=None, ckb=None: 1
err, reached = ask_open('d1', W, (LSP, FEE), token=TOKEN)
check(not reached and (err or {}).get('code') == -32014, 'a token opening with a fee output is refused')
err, reached = ask_open('d2', W, token=TOKEN)
check(err is None and reached, 'control: a token opening without one goes on, its fee by invoice as before')
g.TOKENS = {}

# Funded: owed in its funding, no invoice, paid once the funding is on chain with the output.
fresh()
cap(W)
ask_open('e1', W, (LSP, FEE))
h = submit('e1')
t = tenant('e1')
e = g.fees.get(t) or {}
check(e.get('in_funding', {}).get('tx') == h and e.get('fee') == FEE and not e.get('paid'), 'submitted: the fee is kept as paid in its funding, not yet paid')
check(g.fee_due(t) == 0, 'nothing is due by invoice while the funding is not on chain')
check(http('/lsp/fee', {}, 'tok-e1')[1].get('invoice') is None, '/lsp/fee makes no invoice for it')
check(cap(W).get('opening_fee') == FEE, "the wallet's next opening is told the fee while this funding is not on chain")
on_chain(h, status='pending')
g.fee_due(t)
check(not g.fees[t].get('paid'), 'control: a funding still pending does not pay it')
on_chain(h, fee=FEE - 1)
g.fee_due(t)
check(not g.fees[t].get('paid'), 'control: a funding on chain whose fee output differs does not pay it')
on_chain(h, lock=OTHER)
g.fee_due(t)
check(not g.fees[t].get('paid'), 'control: a funding on chain whose fee goes to another lock does not pay it')
on_chain(h)
check(cap(W).get('opening_fee') == 0, 'on chain with the output: the next opening of that wallet owes nothing')
check(g.fees[t].get('paid'), 'and the fee is marked paid')
err, reached = ask_open('e2', W, (LSP, FEE))
check(not reached and 'owes no opening fee' in ((err or {}).get('message') or ''), 'a wallet that owes nothing may not pay it')
err, reached = ask_open('e3', W)
check(err is None and reached, 'control: and opens without it')

# An in-funding fee is never waived by an earlier paid one, nor asked again by invoice.
fresh()
g.fees['u0'] = {'fee': FEE, 'since': 0, 'paid': 1, 'wallet': key(W).lower()}
try:
    g.fee_owed('e4', key(W).lower(), in_funding={'fee': FEE, 'tx': '0xabc', 'index': 1, 'lock': LSP})
    check(not g.fee_waive('e4') and not g.fees['e4'].get('waived_by'), 'a fee paid in a funding is not marked waived')
except TypeError:
    check(False, 'a fee paid in a funding is not marked waived')

print(f'{len(failed)} failed' if failed else 'all ok', flush=True)
os._exit(1 if failed else 0)
