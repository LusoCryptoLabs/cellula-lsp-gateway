"""Paid from outside (gateway.py /lsp/outside): a plain invoice made by EDGE for the
tenant's own payment hash; an outside payer's payment waits at EDGE, the hub pays the tenant
through the LSP as trampoline, and EDGE's invoice is settled with the secret the hub learned. Each
case with its control. The LSP, the hub and EDGE are stand-ins, and none is asked for real.
Run: python3 test_gateway_outside.py"""
import os, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'), EDGE_RPC='http://edge', HUB_RPC='http://hub',
                  LSP_PUBKEY='03' + 'aa' * 32, GATEWAY_OUTSIDE=os.path.join(tmp, 'outside.json'))
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

T, TOKEN, PAYEE = 't' * 64, 'tok', '02' + 'bb' * 32
H = '0x' + '11' * 32
now_ms = lambda: int(time.time() * 1000)


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what)
    if not cond:
        sys.exit(1)


def tenant_invoice(amount=5 * 10**8, status='Open', made_ms=None, expiry=3600, udt=False, algo=None):
    attrs = [{'expiry_time': hex(expiry)}, {'payee_public_key': PAYEE}, {'final_htlc_minimum_expiry_delta': hex(86400000)},
             {'trampoline_route_hint': g.LSP_PUBKEY}]
    if udt:
        attrs.append({'udt_script': '0x00'})
    if algo:
        attrs.append({'hash_algorithm': algo})
    return {'status': status, 'invoice_address': 'fibt-code-' + H[2:8],
            'invoice': {'amount': hex(amount), 'data': {'timestamp': hex(made_ms or now_ms()), 'payment_hash': H, 'attrs': attrs}}}


world = {}
fnn_least = lambda amount: -(-amount * 1000 // 10**6)


def reset(**kw):
    world.clear()
    world.update(invoices={H: tenant_invoice()}, calls=[], hub_out=300 * 10**8, edge_in=400 * 10**8, edge_status='Open',
                 held_left_ms=80 * 3600 * 1000, hub_payment=None, hub_send_error=None, settle_error=None, hub_tlcs=[], hub_takes_anyway=False,
                 hub_records_refusal=False)
    world.update(kw)
    g.outside.clear()


def lsp(body, token):
    if body['method'] == 'get_invoice' and token == TOKEN and body['params'][0]['payment_hash'] in world['invoices']:
        return {'result': world['invoices'][body['params'][0]['payment_hash']]}
    return {'error': {'code': -32000, 'message': 'Invoice not found'}}


def node_call(url, method, params):
    world['calls'].append((url, method, params))
    if (url, method) == ('http://hub', 'list_channels'):
        return {'channels': [{'state': {'state_name': 'ChannelReady'}, 'local_balance': hex(world['hub_out']), 'pending_tlcs': world['hub_tlcs']}]}
    if (url, method) == ('http://edge', 'list_channels'):
        tlcs = [{'payment_hash': H, 'status': {'Inbound': 'Committed'}, 'expiry': hex(now_ms() + world['held_left_ms'])}] if world['edge_status'] == 'Received' else []
        return {'channels': [{'state': {'state_name': 'ChannelReady'}, 'remote_balance': hex(world['edge_in']), 'pending_tlcs': tlcs}]}
    if (url, method) == ('http://edge', 'new_invoice'):
        return {'invoice_address': 'fibt-edge-' + params['payment_hash'][2:8]}
    if (url, method) == ('http://edge', 'get_invoice'):
        return {'status': world['edge_status']}
    if (url, method) == ('http://edge', 'cancel_invoice'):
        world['edge_status'] = 'Cancelled'
        return {'status': 'Cancelled'}
    if (url, method) == ('http://edge', 'settle_invoice'):
        if world['settle_error']:
            raise RuntimeError('settle_invoice: ' + world['settle_error'])
        world['edge_status'] = 'Paid'
        return None
    if (url, method) == ('http://hub', 'send_payment'):
        # fnn's floor for one trampoline hop, 0.1% (graph.rs estimate_trampoline_fee).
        least = fnn_least(int(params['amount'], 16))
        error = world['hub_send_error'] or (int(params['max_fee_amount'], 16) < least and
                                            f'Failed to build route, max_fee_amount is too low for trampoline routing: recommend_minimal_fee={least}')
        if error:
            if world['hub_takes_anyway']:
                world['hub_payment'] = {'status': 'Inflight'}
            elif world['hub_records_refusal']:
                # fnn 0.9.1 on the hub keeps a refused payment as Failed.
                world['hub_payment'] = {'status': 'Failed', 'failed_error': error}
            raise RuntimeError('send_payment: ' + error)
        world['hub_payment'] = {'status': 'Inflight'}
        return {'status': 'Created'}
    if (url, method) == ('http://hub', 'get_payment'):
        if world['hub_payment'] is None:
            raise RuntimeError('get_payment: Payment session not found')
        return world['hub_payment']
    raise AssertionError((url, method))


g.lsp = lsp
g.node_call = node_call
g.outside_save = lambda: None
g.log = lambda *a: None
sent = lambda: [c for c in world['calls'] if c[:2] == ('http://hub', 'send_payment')]
made = lambda: [c for c in world['calls'] if c[:2] == ('http://edge', 'new_invoice')]

# An outside invoice for the tenant's own open invoice: same hash and amount, EDGE makes it.
reset()
code, body = g.outside_invoice(T, TOKEN, H)
check(code == 200 and body['invoice'].startswith('fibt-edge-') and body['state'] == 'open', 'an open tenant invoice gets an outside one')
p = made()[0][2]
check(p['payment_hash'] == H and int(p['amount'], 16) == 5 * 10**8 and int(p['final_expiry_delta'], 16) == g.OUTSIDE_FINAL_MS, 'same hash and amount, 72 h at least for the payer')
check(int(p['expiry'], 16) <= 3600 and 'hash_algorithm' not in p, "never offered past the tenant's own, the default hash kept")
code2, body2 = g.outside_invoice(T, TOKEN, H)
check(code2 == 200 and body2['invoice'] == body['invoice'] and len(made()) == 1, 'asked again: the same one, none made')
# Control: another tenant's token cannot have one for that hash (the LSP scopes the token).
reset()
code, _ = g.outside_invoice(T, 'other', H)
check(code == 400 and not made(), "another tenant's invoice: refused, nothing made")

# A payer on this LSP with EDGE's invoice gets the tenant's own one for the same payment
# (outside_code): only for EDGE's invoice of that hash, and only while it is open.
reset()
_, body = g.outside_invoice(T, TOKEN, H)
code, got = g.outside_code(H, body['invoice'])
check(code == 200 and got == {'invoice': 'fibt-code-' + H[2:8]}, "EDGE's invoice: the tenant's own for the same hash")
check(g.outside_code(H, 'fibt-edge-other')[0] == 404, 'control: another invoice with that hash: none')
check(g.outside_code('0x' + '99' * 32, body['invoice'])[0] == 404, 'control: a hash with no outside invoice: none')
for state in ('paying', 'settled', 'failed'):
    g.outside[H]['state'] = state
    check(g.outside_code(H, body['invoice'])[0] == 404, f'control: {state} at EDGE: none')
g.outside[H]['state'] = 'open'
del g.outside[H]['code']
check(g.outside_code(H, body['invoice'])[0] == 404, 'control: one made before codes were kept: none')
# A copy in other letter case or with spaces is the same invoice; each answer is logged with why.
reset()
_, body = g.outside_invoice(T, TOKEN, H)
said = []
g.log = lambda *a: said.append(' '.join(map(str, a)))
for copy, what in [(body['invoice'].upper(), 'upper case'), (' ' + body['invoice'] + '\n', 'spaces around'),
                   (body['invoice'][:6] + '\n' + body['invoice'][6:], 'a line break inside')]:
    check(g.outside_code(H, copy, T)[0] == 200 and said[-1].endswith('given, the copy differs in case or spaces'), f'a copy with {what}: given, logged')
check(g.outside_code(H, body['invoice'], T)[0] == 200 and said[-1] == f'outside code {T[:12]} {H[:12]} given', 'the exact one: given, logged with the tenant')
check(g.outside_code(H, body['invoice'] + 'x', T)[0] == 404 and 'none: another invoice' in said[-1], 'control: another invoice: none, logged why')
check(g.outside_code('0x' + '99' * 32, body['invoice'], T)[0] == 404 and said[-1].endswith('none: no outside invoice of that hash'), 'control: no record: none, logged why')
g.outside[H]['state'] = 'paying'
check(g.outside_code(H, body['invoice'], T)[0] == 404 and said[-1].endswith('none: it is paying'), 'control: paying: none, logged why')
g.log = lambda *a: None

# The algorithm follows the tenant's invoice; tokens, sizes and time left are refused before EDGE.
reset(invoices={H: tenant_invoice(algo='sha256')})
check(g.outside_invoice(T, TOKEN, H)[0] == 200 and made()[0][2].get('hash_algorithm') == 'sha256', 'a sha256 invoice gets a sha256 one')
for name, inv in [('a token invoice', tenant_invoice(udt=True)), ('a paid one', tenant_invoice(status='Paid')),
                  ('too much', tenant_invoice(amount=g.OUTSIDE_MOST + 1)), ('too little', tenant_invoice(amount=g.OUTSIDE_LEAST - 1)),
                  ('about to expire', tenant_invoice(made_ms=now_ms() - 3300 * 1000))]:
    reset(invoices={H: inv})
    check(g.outside_invoice(T, TOKEN, H)[0] == 400 and not made(), name + ': refused, nothing made')
reset(invoices={H: tenant_invoice(amount=g.OUTSIDE_MOST)})
check(g.outside_invoice(T, TOKEN, H)[0] == 200, 'control: the most allowed is let in')

# A wallet's 48 h code: its plain invoice lasts 48 h too; a 1 h code still gets its hour.
reset(invoices={H: tenant_invoice(expiry=2 * 86400)})
code, body = g.outside_invoice(T, TOKEN, H)
check(code == 200 and abs(int(made()[0][2]['expiry'], 16) - 2 * 86400) <= 2 and abs(body['expires'] - time.time() - 2 * 86400) <= 2, 'a 48 h code: a 48 h plain invoice')
reset(invoices={H: tenant_invoice(expiry=3 * 86400)})
g.outside_invoice(T, TOKEN, H)
check(int(made()[0][2]['expiry'], 16) <= 2 * 86400, 'a longer code: still 48 h at most')
reset(invoices={H: tenant_invoice(expiry=3600)})
g.outside_invoice(T, TOKEN, H)
check(int(made()[0][2]['expiry'], 16) <= 3600, 'control: a 1 h code, its hour only')

# No room: the hub cannot pass it in, or EDGE cannot take it.
reset(hub_out=5 * 10**8)
check(g.outside_invoice(T, TOKEN, H)[0] == 503 and not made(), 'the hub short of room toward the LSP: 503, nothing made')
reset(edge_in=4 * 10**8)
check(g.outside_invoice(T, TOKEN, H)[0] == 503 and not made(), 'EDGE short of inbound: 503, nothing made')

# A tenant holds a few at once.
reset()
for i in range(g.OUTSIDE_PER_TENANT):
    g.outside['0x%064x' % i] = {'tenant': T, 'state': 'open'}
check(g.outside_invoice(T, TOKEN, H)[0] == 429 and not made(), 'past its open ones: 429')
g.outside['0x%064x' % 0]['state'] = 'settled'
check(g.outside_invoice(T, TOKEN, H)[0] == 200, 'control: one ended, one more is let in')
# All tenants together: past OUTSIDE_OPEN_MAX, another tenant is refused too.
reset()
for i in range(g.OUTSIDE_OPEN_MAX):
    g.outside['0x%064x' % i] = {'tenant': 'o%063d' % i, 'state': 'paying' if i % 2 else 'open'}
check(g.outside_invoice(T, TOKEN, H)[0] == 429 and not made(), 'past all open ones together: 429')
g.outside['0x%064x' % 1]['state'] = 'failed'
check(g.outside_invoice(T, TOKEN, H)[0] == 200, 'control: one ended, one more is let in')

# Paid from outside, end to end: held at EDGE, the hub pays the tenant once, EDGE is settled.
reset()
g.outside_invoice(T, TOKEN, H)
r = g.outside[H]
g.outside_step(H, r)
check(r['state'] == 'open' and not sent(), 'nothing at EDGE yet: the hub pays nothing')
world['edge_status'] = 'Received'
g.outside_step(H, r)
s = sent()
check(r['state'] == 'paying' and len(s) == 1, 'held at EDGE: the hub pays the tenant')
q = s[0][2]
check(q['target_pubkey'] == PAYEE and q['payment_hash'] == H and int(q['amount'], 16) == 5 * 10**8 and q['trampoline_hops'] == [g.LSP_PUBKEY]
      and int(q['tlc_expiry_limit'], 16) == g.OUTSIDE_OUT_LIMIT_MS, 'to the payee, same hash and amount, through the LSP, bounded')
g.outside_step(H, r)
check(r['state'] == 'paying' and len(sent()) == 1, 'still under way: never a second payment')
world['hub_payment'] = {'status': 'Success', 'payment_preimage': '0x' + '22' * 32, 'fee': hex(500000)}
g.outside_step(H, r)
st = [c for c in world['calls'] if c[1] == 'settle_invoice']
check(r['state'] == 'settled' and st and st[0][2] == {'payment_hash': H, 'payment_preimage': '0x' + '22' * 32}, "EDGE settled with the hub's secret")

# A payment that came with too little time left is let go; the hub never pays it. Control above.
reset()
g.outside_invoice(T, TOKEN, H)
r = g.outside[H]
world.update(edge_status='Received', held_left_ms=g.OUTSIDE_OUT_LIMIT_MS + g.OUTSIDE_MARGIN_MS - 60000)
g.outside_step(H, r)
check(r['state'] == 'failed' and not sent() and world['edge_status'] == 'Cancelled', 'too little time left at EDGE: let go, the hub pays nothing')

# The tenant was not paid: EDGE lets the payer's payment go back.
reset()
g.outside_invoice(T, TOKEN, H)
r = g.outside[H]
world['edge_status'] = 'Received'
g.outside_step(H, r)
world['hub_payment'] = {'status': 'Failed', 'failed_error': 'no path'}
g.outside_step(H, r)
check(r['state'] == 'failed' and world['edge_status'] == 'Cancelled', 'the tenant not paid: EDGE cancels, the payer gets it back')
# The call to the hub failed, but the hub took the payment (a lost answer): never refunded while
# the hub may pay; its get_payment decides.
reset()
g.outside_invoice(T, TOKEN, H)
r = g.outside[H]
world.update(edge_status='Received', hub_send_error='timed out', hub_takes_anyway=True)
g.outside_step(H, r)
check(r['state'] == 'paying' and world['edge_status'] == 'Received', 'the call failed, the hub took it: still paying, EDGE holds')
world['hub_send_error'] = None
g.outside_step(H, r)
check(r['state'] == 'paying' and len(sent()) == 1, 'the hub says under way: not asked again')
world['hub_payment'] = {'status': 'Success', 'payment_preimage': '0x' + '44' * 32}
g.outside_step(H, r)
check(r['state'] == 'settled', 'then paid: settled')
# The hub refused to take it at all: asked again, and only after OUTSIDE_SEND_TRIES is the payer refunded.
reset()
g.outside_invoice(T, TOKEN, H)
r = g.outside[H]
world.update(edge_status='Received', hub_send_error='Failed to build route')
for i in range(g.OUTSIDE_SEND_TRIES + 2):
    g.outside_step(H, r)
check(r['state'] == 'failed' and world['edge_status'] == 'Cancelled' and len(sent()) == g.OUTSIDE_SEND_TRIES, f'refused {g.OUTSIDE_SEND_TRIES} times, no payment there: EDGE cancels')
reset()
g.outside_invoice(T, TOKEN, H)
r = g.outside[H]
world.update(edge_status='Received', hub_send_error='Failed to build route')
g.outside_step(H, r)
world['hub_send_error'] = None
g.outside_step(H, r)
check(r['state'] == 'paying' and world['edge_status'] == 'Received' and world['hub_payment'] is not None, 'control: taken the second time, still paying')
# Failed is not final while an attempt's TLC is still out: wait; removed ones do not count.
reset()
g.outside_invoice(T, TOKEN, H)
r = g.outside[H]
world['edge_status'] = 'Received'
g.outside_step(H, r)
world.update(hub_payment={'status': 'Failed', 'failed_error': 'no path'}, hub_tlcs=[{'payment_hash': H, 'status': {'Outbound': 'Committed'}}])
g.outside_step(H, r)
check(r['state'] == 'paying' and world['edge_status'] == 'Received', 'Failed with a TLC still out: waits, EDGE holds')
world['hub_payment'] = {'status': 'Failed', 'payment_preimage': '0x' + '55' * 32}
g.outside_step(H, r)
check(r['state'] == 'settled', 'that TLC fulfilled after all (a secret with Failed): settled')
reset()
g.outside_invoice(T, TOKEN, H)
r = g.outside[H]
world['edge_status'] = 'Received'
g.outside_step(H, r)
world.update(hub_payment={'status': 'Failed', 'failed_error': 'no path'}, hub_tlcs=[{'payment_hash': H, 'status': {'Outbound': 'RemoveAckConfirmed'}}])
g.outside_step(H, r)
check(r['state'] == 'failed' and world['edge_status'] == 'Cancelled', 'control: only a removed TLC listed: EDGE cancels')
# A save that fails before the hub is asked: no payment then, one on the next turn, never two.
reset()
g.outside_invoice(T, TOKEN, H)
r = g.outside[H]
world['edge_status'] = 'Received'
fails = {'n': 1}
def save_once():
    if fails['n']:
        fails['n'] -= 1
        raise OSError('disk full')
g.outside_save = save_once
try:
    g.outside_step(H, r)
    raised = False
except OSError:
    raised = True
check(raised and not sent(), 'the save failed: the hub is not asked')
g.outside_step(H, r)
g.outside_step(H, r)
check(len(sent()) == 1, 'the next turn asks it once, then never again')
g.outside_save = lambda: None

# A restart between saving "paying" and asking the hub: asked once, then never again.
reset()
g.outside_invoice(T, TOKEN, H)
r = g.outside[H]
r['state'] = 'paying'
g.outside_step(H, r)
check(len(sent()) == 1, 'no payment at the hub after a restart: asked once')
g.outside_step(H, r)
check(len(sent()) == 1, 'control: the payment is there now, not asked again')

# Settled by an earlier turn whose answer was lost: counted settled; any other refusal is retried.
reset()
g.outside_invoice(T, TOKEN, H)
r = g.outside[H]
r['state'] = 'paying'
world.update(hub_payment={'status': 'Success', 'payment_preimage': '0x' + '33' * 32}, settle_error='Invoice is already paid')
g.outside_step(H, r)
check(r['state'] == 'settled', '"already paid" from EDGE: settled')
r['state'] = 'paying'
world['settle_error'] = 'timed out'
try:
    g.outside_step(H, r)
    raised = False
except RuntimeError:
    raised = True
check(raised and r['state'] == 'paying', 'any other refusal: still paying, asked again next turn')

# The hub's fee follows the amount: a 100 CKB plain invoice was paid and the
# hub, capped at 0.01 CKB, was refused by fnn, which asks 0.1% for the trampoline hop.
for amount in (g.OUTSIDE_LEAST, 5 * 10**8, 100 * 10**8, g.OUTSIDE_MOST):
    check(g.outside_fee(amount) >= fnn_least(amount) and g.outside_fee(amount) >= g.OUTSIDE_FEE_LEAST,
          f'{amount / 10**8:g} CKB: the fee cap covers fnn\'s floor')
check(g.outside_fee(g.OUTSIDE_MOST) == g.OUTSIDE_MOST * 2 // 1000, 'the most allowed: 0.2%, not more')
check(g.OUTSIDE_FEE_LEAST < fnn_least(100 * 10**8), 'control: the old fixed 0.01 CKB is under the floor for 100 CKB')
reset(invoices={H: tenant_invoice(amount=100 * 10**8)}, hub_records_refusal=True)
g.outside_invoice(T, TOKEN, H)
r = g.outside[H]
world['edge_status'] = 'Received'
g.outside_step(H, r)
check(r['state'] == 'paying' and r.get('taken') and int(sent()[0][2]['max_fee_amount'], 16) == 2 * 10**7, '100 CKB from outside: the hub takes it, 0.2 CKB cap')
world['hub_payment'] = {'status': 'Success', 'payment_preimage': '0x' + '66' * 32}
g.outside_step(H, r)
check(r['state'] == 'settled' and world['edge_status'] == 'Paid', '100 CKB: the tenant paid, EDGE settled')
# Control, the cap before this change: refused each time, then the payer gets it back.
fee = g.outside_fee
g.outside_fee = lambda amount: g.OUTSIDE_FEE_LEAST
reset(invoices={H: tenant_invoice(amount=100 * 10**8)}, hub_records_refusal=True)
g.outside_invoice(T, TOKEN, H)
r = g.outside[H]
world['edge_status'] = 'Received'
for i in range(g.OUTSIDE_SEND_TRIES + 2):
    g.outside_step(H, r)
check(r['state'] == 'failed' and world['edge_status'] == 'Cancelled' and len(sent()) == g.OUTSIDE_SEND_TRIES, 'control: 0.01 CKB for 100 CKB: refused, the payer gets it back')
g.outside_fee = fee
# The hub's room counts the fee it pays.
amount = g.OUTSIDE_MOST
reset(invoices={H: tenant_invoice(amount=amount)}, hub_out=amount + g.OUTSIDE_FEE_LEAST)
check(g.outside_invoice(T, TOKEN, H)[0] == 503 and not made(), 'the most allowed, the hub short of its fee: 503')
reset(invoices={H: tenant_invoice(amount=amount)}, hub_out=amount + g.outside_fee(amount))
check(g.outside_invoice(T, TOKEN, H)[0] == 200, 'control: room for the amount and its fee: made')

# A refusal the hub keeps as Failed (fnn 0.9.1 does) is asked again like one it never kept.
reset(hub_records_refusal=True)
g.outside_invoice(T, TOKEN, H)
r = g.outside[H]
world.update(edge_status='Received', hub_send_error='Failed to build route')
for i in range(g.OUTSIDE_SEND_TRIES + 2):
    g.outside_step(H, r)
check(r['state'] == 'failed' and world['edge_status'] == 'Cancelled' and len(sent()) == g.OUTSIDE_SEND_TRIES, f'kept as Failed, refused {g.OUTSIDE_SEND_TRIES} times: EDGE cancels')
reset(hub_records_refusal=True)
g.outside_invoice(T, TOKEN, H)
r = g.outside[H]
world.update(edge_status='Received', hub_send_error='Failed to build route')
g.outside_step(H, r)
world['hub_send_error'] = None
g.outside_step(H, r)
check(r['state'] == 'paying' and r.get('taken') and world['hub_payment']['status'] == 'Inflight', 'control: taken the second time, still paying')
world['hub_payment'] = {'status': 'Failed', 'failed_error': 'no path'}
g.outside_step(H, r)
check(r['state'] == 'failed' and len(sent()) == 2, 'taken, then Failed: the payer gets it back, not asked a third time')

# The outside payer's TLC that the hub forwards to EDGE has the same hash: it is not the hub's
# payment, and a Failed payment with only that one out lets the payer's go.
forwarded = {'payment_hash': H, 'status': {'Outbound': 'Committed'}, 'forwarding_channel_id': '0x' + '77' * 32}
own = {'payment_hash': H, 'status': {'Outbound': 'Committed'}, 'forwarding_channel_id': None}
reset()
g.outside_invoice(T, TOKEN, H)
r = g.outside[H]
world['edge_status'] = 'Received'
g.outside_step(H, r)
world.update(hub_payment={'status': 'Failed', 'failed_error': 'no path'}, hub_tlcs=[forwarded])
g.outside_step(H, r)
check(r['state'] == 'failed' and world['edge_status'] == 'Cancelled', 'Failed, only the forward to EDGE out: EDGE cancels')
reset()
g.outside_invoice(T, TOKEN, H)
r = g.outside[H]
world['edge_status'] = 'Received'
g.outside_step(H, r)
world.update(hub_payment={'status': 'Failed', 'failed_error': 'no path'}, hub_tlcs=[forwarded, own])
g.outside_step(H, r)
check(r['state'] == 'paying' and world['edge_status'] == 'Received', "control: the hub's own TLC out too: waits")

# Not paid in time: dropped after its expiry.
reset()
g.outside_invoice(T, TOKEN, H)
r = g.outside[H]
r['expires'] = time.time() - 120
g.outside_step(H, r)
check(r['state'] == 'failed' and world['edge_status'] == 'Cancelled', 'not paid by its expiry: cancelled at EDGE')
print('all ok')
