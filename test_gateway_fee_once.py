"""Once per wallet, on any device (gateway.py): a wallet that paid the
opening fee once never owes it again, whether its earlier channel is open or closed. A second balance
opened while the first is still open (a second device) owes
nothing, and /capacity?wallet= says 0 for it from the gateway's own record, with no ask of the LSP.
Each case with its control. The LSP and the chain are stand-ins. Run: python3 test_gateway_fee_once.py"""
import json, os, sys, tempfile, threading, urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'), GATEWAY_FEES=os.path.join(tmp, 'fees.json'))
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

CKB = 10**8
FEE = 500 * CKB
g.save = lambda: None
g.OPENING_FEE = FEE
g.FEE_CHECK_SECONDS = 0
W = '0x' + '11' * 32 + ':type:0x' + '22' * 20
V = '0x' + '33' * 32 + ':type:0x' + '22' * 20
# tenant -> its channel's state at the LSP: every channel here is open unless a case closes it
channel = {}
lsp_down = {'on': False}
lsp_calls = []


def operator(method, params):
    if method in ('lsp_list_tenants', 'list_channels'):
        if lsp_down['on']:
            raise RuntimeError('timed out')
    if method == 'lsp_list_tenants':
        return {'tenants': [{'tenant_id': t, 'private_channel_id': 'c-' + t} for t in channel]}
    if method == 'list_channels':
        return {'channels': [{'channel_id': 'c-' + t, 'state': {'state_name': s}, 'local_balance': '0x0',
                              'shutdown_transaction_hash': '0xclose-' + t if s == 'Closed' else None} for t, s in channel.items()]}
    if method == 'get_invoice':
        return {'status': 'Open'}
    if method == 'new_invoice':
        return {'invoice_address': 'fibt-fee', 'invoice': {'data': {'payment_hash': '0xfee'}}}
    return {'runtime_status': 'hot'}


def ckb_call(method, params):
    if method == 'get_transaction':
        return {'tx_status': {'status': 'committed', 'block_hash': '0xb10c'}}
    if method == 'get_header':
        return {'timestamp': hex(1_700_000_000_000)}
    raise AssertionError(method)


g.operator = operator
g.ckb_call = ckb_call
g.lsp = lambda body, token: (lsp_calls.append(body['method']), {'jsonrpc': '2.0', 'id': 1, 'result': {}})[1]


failed = []


def check(cond, what):
    # Every case is said, a failed one too, so a run before the change shows each one it breaks.
    print(('ok   ' if cond else 'FAIL ') + what, flush=True)
    if not cond:
        failed.append(what)


def fresh():
    g.fees.clear()
    channel.clear()
    lsp_down['on'] = False
    for name in ('reopen_checked', 'wallet_fee_asks'):
        getattr(g, name, {}).clear()


def paid(u, wallet):
    """`u` opened from `wallet` and its fee was paid; its channel is open."""
    g.fees[u] = {'fee': FEE, 'since': 0, 'paid': 1, 'wallet': wallet}
    channel[u] = 'ChannelReady'


def opens(t, wallet):
    """`t` is funded from `wallet`; its channel is open."""
    g.fee_owed(t, wallet)
    channel[t] = 'ChannelReady'


srv = g.ThreadingHTTPServer(('127.0.0.1', 0), g.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f'http://127.0.0.1:{srv.server_address[1]}'


def http(path, body=None, token=None, ip='203.0.113.7'):
    headers = {'content-type': 'application/json', 'x-real-ip': ip}
    if token:
        headers.update(authorization='Bearer ' + token, **{'x-device': 'dev-' + token})
    req = urllib.request.Request(base + path, json.dumps(body).encode() if body is not None else None, headers)
    try:
        r = urllib.request.urlopen(req)
        return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b'{}')


def fee_for(wallet, ip='203.0.113.7'):
    code, body = http('/lsp/capacity?wallet=' + urllib.parse.quote(wallet), ip=ip)
    return code, body.get('opening_fee')


# The control first: a wallet's first opening owes the fee, and /capacity says so before it.
fresh()
check(fee_for(W) == (200, FEE), 'control: a wallet that never opened is told the fee')
opens('u1', W)
check(g.fee_due('u1') == FEE, "control: the wallet's first opening owes it")
check(fee_for(W) == (200, FEE), 'control: and while that fee is unpaid, the next is told the fee too')
opens('t2', W)
check(g.fee_due('t2') == FEE, 'control: a second opening while the first fee is unpaid owes it')

# The second device: its first channel open and paid, a second balance owes nothing.
fresh()
paid('u1', W)
check(fee_for(W) == (200, 0), '/capacity: a wallet that paid, its channel still open, is told no fee')
opens('t2', W)
check(g.fee_due('t2') == 0 and g.fees['t2'].get('waived_by') == 'u1', 'a second balance while the first is open owes nothing')
opens('t3', W)
check(g.fee_due('t3') == 0, 'and a third, with both open')
check(fee_for(V) == (200, FEE), 'control: another wallet is told the fee')
opens('v1', V)
check(g.fee_due('v1') == FEE, 'control: and its opening owes it')
opens('x1', None)
check(g.fee_due('x1') == FEE, 'control: an opening whose wallet is not known owes it')

# Through the gateway as a page sees it: hello says nothing is due, and invoices are made at once.
fresh()
paid('u1', W)
TB, TV = 'b1' * 32, 'c1' * 32
g.tenants.update({'tok-b': TB, 'tok-v': TV})
g.live_tenants = lambda: {TB, TV}
opens(TB, W)
opens(TV, V)
check(http('/lsp/hello', {'backup_version': 0}, 'tok-b')[1].get('fee_due') == 0, 'hello on the second device: nothing due')
before = len(lsp_calls)
code, body = http('/lsp/rpc', {'jsonrpc': '2.0', 'id': 1, 'method': 'new_invoice', 'params': [{}]}, 'tok-b')
check('error' not in body and len(lsp_calls) > before, 'and an invoice is made, not held for a fee')
check(http('/lsp/fee', {}, 'tok-b')[1] == {'due': 0, 'invoice': None}, '/lsp/fee: nothing due, no invoice')
check(http('/lsp/hello', {'backup_version': 0}, 'tok-v')[1].get('fee_due') == FEE, 'control: hello for another wallet says the fee')
code, body = http('/lsp/rpc', {'jsonrpc': '2.0', 'id': 1, 'method': 'new_invoice', 'params': [{}]}, 'tok-v')
check(body.get('error', {}).get('code') == -32006, 'control: and its invoices wait for the fee')

# No ask of the LSP: the gateway's record says it, so the LSP not answering, or many asks from one
# address, change nothing.
fresh()
paid('u1', W)
lsp_down['on'] = True
check(fee_for(W, '198.51.100.9') == (200, 0), 'the LSP not answering: still no fee')
check([fee_for(W, '198.51.100.9') for _ in range(25)] == [(200, 0)] * 25, 'asked 25 times a minute from one address: no fee each time')
opens('t2', W)
check(g.fee_due('t2') == 0, 'and the second opening is waived with the LSP down')
lsp_down['on'] = False

# Closed or open makes no difference: a channel closed before lets every later one in.
fresh()
paid('u1', W)
channel['u1'] = 'Closed'
opens('t2', W)
check(g.fee_due('t2') == 0, 'a reopening after the paid channel closed owes nothing')
opens('t3', W)
check(g.fee_due('t3') == 0, 'and one more while that one is open')
channel['t2'] = channel['t3'] = 'Closed'
opens('t4', W)
check(g.fee_due('t4') == 0 and fee_for(W) == (200, 0), 'and after both closed, the next: the fee is never owed again')

# An invoice already made is not waived: it may be paid (the two openings raced, neither paid yet).
fresh()
opens('u1', W)
opens('t2', W)
g.fees['t2'].update(hash='0xfee2', invoice='fibt-fee-2')
g.fees['u1']['paid'] = 1
check(g.fee_due('t2') == FEE, 'an opening whose fee invoice was made before the wallet paid still owes it')

# With no fee asked (testnet's default), nothing is owed or recorded.
fresh()
g.OPENING_FEE = 0
opens('t', W)
check('t' not in g.fees and g.fee_due('t') == 0 and fee_for(W) == (200, 0), 'control: no fee asked, nothing owed')
g.OPENING_FEE = FEE
print(f'{len(failed)} failed' if failed else 'all ok', flush=True)
os._exit(1 if failed else 0)
