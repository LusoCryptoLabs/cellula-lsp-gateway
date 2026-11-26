"""An idle close at the rate the pool asks (gateway.py). A page that says it approves the
rate it is told (hello's close_fee_rates) gets its quiet channel's close at the pool's rate, fixed
IDLE_RATE_EARLY before the date, told in hello and here, and asked of the LSP at that same rate;
other pages keep 1,000, the rate they approve. At 1,000 alone a close can wait in a full pool.
Each with its control.
Run: python3 test_gateway_idle_fee.py"""
import os, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
DAY = 86400
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'),
                  IDLE_DAYS='30', IDLE_NOTICE_DAYS='7', IDLE_FORCE_DAYS='7')
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

shut = []
channels, tenants = [], []
pool = {'min_fee_rate': 1000, 'median': None, 'down': False}


def operator(method, params):
    if method == 'lsp_list_tenants':
        return {'tenants': tenants}
    if method == 'shutdown_channel':
        shut.append((params['channel_id'], params['force'], params.get('fee_rate')))
        for c in channels:
            if c['channel_id'] == params['channel_id']:
                c['state'] = {'state_name': 'ShuttingDown'}
        return None
    return {}


def ckb_call(method, params):
    if pool['down']:
        raise OSError('the node does not answer')
    if method == 'tx_pool_info':
        return {'min_fee_rate': hex(pool['min_fee_rate'])}
    if method == 'get_fee_rate_statistics':
        return None if pool['median'] is None else {'mean': hex(pool['median']), 'median': hex(pool['median'])}
    raise AssertionError(method)


g.save = lambda: None
g.idle_save = lambda: None
g.operator = operator
g.channel_list = lambda: channels
g.tell = lambda t, message: None
g.ckb_call = ckb_call


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what, flush=True)
    if not cond:
        os._exit(1)


def channel(n):
    return {'channel_id': '0x%064x' % n, 'pubkey': '02' + ('%02x' % n) * 32, 'state': {'state_name': 'ChannelReady'},
            'local_balance': hex(1000 * 10**8), 'remote_balance': hex(40 * 10**8), 'pending_tlcs': []}


def tenant(n):
    return {'tenant_id': ('%02x' % n) * 32, 'private_channel_id': '0x%064x' % n}


# The pool's rate: the least or the median, whichever is more, from 1,000 to 100,000.
check(g.pool_fee_rate() == 1000, 'a quiet pool: 1,000')
pool['median'] = 55_283
check(g.pool_fee_rate() == 55_283, 'blocks paying more than the least: their median')
pool.update(median=None, min_fee_rate=30_000)
check(g.pool_fee_rate() == 30_000, "a pool whose least is raised: its least")
pool['median'] = 10_000_000
check(g.pool_fee_rate() == 100_000, 'never past 100,000')
pool['down'] = True
check(g.pool_fee_rate() == 1000, 'a node that does not answer: 1,000')
pool.update(down=False, median=None, min_fee_rate=30_000)

T0 = 1_800_000_000
A, B = ('%02x' % 1) * 32, ('%02x' % 2) * 32  # A's page says close_fee_rates, B's does not
channels[:] = [channel(1), channel(2)]
tenants[:] = [tenant(1), tenant(2)]
g.idle_rates.add(A)
g.idle_once(T0)
g.idle_once(T0 + 23 * DAY)
close_at = T0 + 30 * DAY
check(g.idle_close_at(A) == close_at and g.idle_close_at(B) == close_at, 'both quiet channels are told their date')
check(g.idle_close_fee_rate(A, close_at - g.IDLE_RATE_EARLY - 1) is None, 'THE CONTROL: no rate fixed before IDLE_RATE_EARLY')
check(g.idle_close_fee_rate(A, close_at - g.IDLE_RATE_EARLY) == 30_000, 'then fixed at what the pool asks')
pool['min_fee_rate'] = 50_000
check(g.idle_close_fee_rate(A, close_at - 30) == 30_000, 'and kept for that close when the pool changes')
check(g.idle_close_fee_rate(B, close_at) is None, "THE CONTROL: none for a page that did not say it approves it")
real_time = g.time.time
g.time.time = lambda: close_at - 30
try:
    check(g.idle_rate_said(A) == {'idle_close_fee_rate': 30_000}, 'hello and here tell it to the page')
    check(g.idle_rate_said(B) == {}, 'THE CONTROL: and tell none to the other')
finally:
    g.time.time = real_time
g.idle_once(close_at)
asked = {cid: rate for cid, force, rate in shut if not force}
check(asked.get('0x%064x' % 1) == hex(30_000), "A's channel is asked to close at the rate its page was told")
check(asked.get('0x%064x' % 2) == '0x3e8', "THE CONTROL: B's at 1,000, the rate its page approves")
print('all idle fee checks passed')
