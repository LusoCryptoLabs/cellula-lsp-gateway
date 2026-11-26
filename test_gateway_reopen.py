"""A reopening (gateway.py): the opening fee is owed once per wallet. A new channel funded
from a wallet that paid the fee before opens free, its earlier channel closed or not (before,
each closed channel let one in); test_gateway_fee_once.py has the second device. Each case
with its control. The LSP and the chain are stand-ins, and neither is asked.
Run: python3 test_gateway_reopen.py"""
import os, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'), GATEWAY_FEES=os.path.join(tmp, 'fees.json'))
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

g.save = lambda: None
g.OPENING_FEE = 500 * 10**8
W, V = 'code:type:0x01', 'code:type:0x02'
now = time.time()
# tenant -> when its channel closed (seconds); None while open
closed = {}
asked = []  # what the LSP and the chain were asked about a channel's state
down = {'on': False}
made = []


def operator(method, params):
    if method in ('lsp_list_tenants', 'list_channels'):
        asked.append(method)
        if down['on']:
            raise RuntimeError('timed out')
        if method == 'lsp_list_tenants':
            return {'tenants': [{'tenant_id': t, 'private_channel_id': 'c-' + t} for t in closed]}
        return {'channels': [{'channel_id': 'c-' + t, 'state': {'state_name': 'Closed' if at else 'ChannelReady'},
                              'shutdown_transaction_hash': '0xclose-' + t if at else None} for t, at in closed.items()]}
    if method == 'get_invoice':
        return {'status': 'Open'}
    if method == 'new_invoice':
        made.append(params)
        return {'invoice_address': 'fibt-fee', 'invoice': {'data': {'payment_hash': '0xfee'}}}
    raise AssertionError(method)


def ckb_call(method, params):
    asked.append(method)
    if method == 'get_transaction':
        return {'tx_status': {'status': 'committed', 'block_hash': '0xblock-' + params[0].removeprefix('0xclose-')}}
    if method == 'get_header':
        return {'timestamp': hex(int(closed[params[0].removeprefix('0xblock-')] * 1000))}
    raise AssertionError(method)


g.operator = operator
g.ckb_call = ckb_call


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what)
    if not cond:
        sys.exit(1)


def fresh():
    g.fees.clear()
    closed.clear()
    asked.clear()
    made.clear()
    down['on'] = False


def paid(u, wallet, closed_days_ago):
    g.fees[u] = {'fee': g.OPENING_FEE, 'since': 0, 'paid': 1, 'wallet': wallet}
    closed[u] = None if closed_days_ago is None else now - closed_days_ago * 86400


def opens(t, wallet):
    """`t` is funded from `wallet`; its channel is open."""
    g.fee_owed(t, wallet)
    closed[t] = None


fresh()
paid('u1', W, 5)
opens('t1', W)
check(g.fee_due('t1') == 0, 'a reopening five days after a paid channel closed owes nothing')
check(g.fees['t1'].get('waived_by') == 'u1', 'and says whose fee let it in')
opens('t2', W)
check(g.fee_due('t2') == 0 and g.fees['t2'].get('waived_by') == 'u1', 'a second channel while the free one is open owes nothing too')
closed['t1'] = closed['t2'] = now - 60
opens('t3', W)
check(g.fee_due('t3') == 0, 'and the next after both closed: one fee for the wallet')
check(not asked, 'no channel state was asked of the LSP or the chain')

fresh()
paid('u', W, 400)
opens('t', W)
check(g.fee_due('t') == 0, 'a channel closed 400 days ago still lets one in: no window')
fresh()
paid('u', W, None)
opens('t', W)
check(g.fee_due('t') == 0, 'and one still open lets one in')

for case, (days, wallet) in {
    'another wallet': (5, V),
    'a wallet not known': (5, None),
}.items():
    fresh()
    paid('u', W, days)
    opens('t', wallet)
    check(g.fee_due('t') == g.OPENING_FEE, f'control: {case} owes the fee')

fresh()
g.fees['u'] = {'fee': g.OPENING_FEE, 'since': 0, 'paid': None, 'wallet': W}
closed['u'] = now - 86400
opens('t', W)
check(g.fee_due('t') == g.OPENING_FEE, 'control: a closed channel whose fee was never paid lets nobody in')

fresh()
paid('u', W, 5)
opens('t', W)
g.fees['t']['hash'] = '0xfee1'
check(g.fee_due('t') == g.OPENING_FEE and not g.fees['t'].get('waived_by'),
      'an invoice already made is not waived (it may be paid)')

fresh()
g.OPENING_FEE, before = 0, g.OPENING_FEE
paid('u', W, 5)
opens('t', W)
check('t' not in g.fees and g.fee_due('t') == 0, 'control: with no fee asked, nothing is owed or waived')
g.OPENING_FEE = before

# The LSP failing (when the rule asked it whether the earlier channel was closed): it is not
# asked now, so a wallet that paid before is waived all the same and no fee invoice is made.
fresh()
paid('u', W, None)
opens('t', W)
down['on'] = True
check(g.fee_invoice('t') is None and not made and g.fees['t'].get('waived_by') == 'u', 'the LSP failing: waived all the same, no invoice')
check(g.fee_due('t') == 0, 'nothing due')
fresh()
opens('t', W)
down['on'] = True
check(g.fee_due('t') == g.OPENING_FEE, 'control: a wallet that never paid owes it with the LSP failing too')
check(g.fee_invoice('t') == 'fibt-fee' and len(made) == 1, 'control: and its invoice is made')

g.ckb_call = lambda m, p: {'transaction': {'outputs': [{'lock': {}}, {'lock': {'code_hash': '0xc0de', 'hash_type': 'type', 'args': '0xa1'}}]}}
body = {'params': [{'channel_id': '0x1', 'signed_funding_tx': {'inputs': [{'previous_output': {'tx_hash': '0xprev', 'index': '0x1'}}]}}]}
check(g.funding_wallet(body) == '0xc0de:type:0xa1', 'the funding wallet is the lock of the first input')
check(g.funding_wallet({'params': [{}]}) is None, 'control: no transaction, no wallet')
print('all ok')
