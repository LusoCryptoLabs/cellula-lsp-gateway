"""At most WALLET_CAP Fiber balances of one wallet open at once (gateway.py: a
phone and a computer). A further opening is refused before the LSP is asked, with `code` wallet_cap and
how many are open, and /capacity?wallet= says so before the tap. A channel closed, or an opening the
LSP refused, answered without building or dropped, does not count, nor one waiting its turn; one with
the LSP or built does; another wallet is not affected; a count the LSP cannot give refuses rather than
opens. Each case with its control. The LSP and the chain are
stand-ins. Run: python3 test_gateway_wallet_cap.py"""
import json, os, sys, tempfile, threading, time, urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'), GATEWAY_FEES=os.path.join(tmp, 'fees.json'),
                  GATEWAY_WALLETS=os.path.join(tmp, 'wallets.json'))
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

CKB = 10**8
FEE = 500 * CKB
g.save = lambda: None
g.CHANNELS_FRESH = 0
g.WALLET_BUILT_FRESH = 0


def lock_of(n):
    return {'code_hash': '0x' + 'ab' * 32, 'hash_type': 'type', 'args': '0x' + n * 20}


W, V = lock_of('cd'), lock_of('ef')
key = lambda s: f"{s['code_hash']}:{s['hash_type']}:{s['args']}"
active = {}  # channel id -> its state at the LSP, for channels not closed
created = {}  # channel id -> when the LSP made it (ms)
owned = {}  # tenant -> its channel, as lsp_list_tenants says
lsp_down = {'on': False}
opening = {'mode': 'built'}
lsp_calls = []
# The LSP's words when it cannot build an opening's funding from the wallet's coins, as a test
# LSP said them (fnn "Failed to build unsigned funding tx: {e}").
NOT_BUILT = ('Failed to build unsigned funding tx: Failed to build CKB tx: balance capacity error: '
             '`capacity not enough: `can not create change cell, left capacity=29.9999734``')
held = {}  # tenant -> an Event its opening waits for at the LSP, to keep it there a while


def operator(method, params):
    if method in ('lsp_list_tenants', 'list_channels') and lsp_down['on']:
        raise RuntimeError('timed out')
    if method == 'lsp_list_tenants':
        return {'tenants': [{'tenant_id': t, 'private_channel_id': c} for t, c in owned.items()]}
    if method == 'list_channels':
        return {'channels': [{'channel_id': c, 'state': {'state_name': s}, 'local_balance': '0x0', 'remote_balance': '0x0',
                              'created_at': hex(created.get(c, 0))} for c, s in active.items()]}
    if method == 'get_invoice':
        return {'status': 'Open'}
    return {'runtime_status': 'hot'}


def lsp(body, token):
    t = g.tenants[token]
    lsp_calls.append((body['method'], t))
    if body['method'] == 'open_tenant_channel':
        if t in held:
            held[t].wait(10)
        if opening['mode'] == 'silent':
            raise TimeoutError('timed out')
        if opening['mode'] == 'not built':
            return {'jsonrpc': '2.0', 'id': 1, 'error': {'code': -32000, 'message': NOT_BUILT}}
        if opening['mode'] == 'refused':
            return {'jsonrpc': '2.0', 'id': 1, 'error': {'code': -1, 'message': 'CapacityNotEnough'}}
        if opening['mode'] == 'building':
            return {'jsonrpc': '2.0', 'id': 1, 'error': {'code': -1, 'message': 'tenant opening interrupted; retry the same request: timeout'}}
        # Built: the LSP lists it at once, waiting for its funding.
        active['c-' + t] = 'NegotiatingFunding'
        created['c-' + t] = 1_761_500_000_000 + len(created) * 60_000
        owned[t] = 'c-' + t
        return {'jsonrpc': '2.0', 'id': 1, 'result': {'channel_id': 'c-' + t, 'unsigned_funding_tx': {}}}
    return {'jsonrpc': '2.0', 'id': 1, 'result': {}}


def ckb_call(method, params):
    # The funding's first input is a cell of the wallet the test names in `funder`.
    if method == 'get_transaction':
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


def ask_open(name, wallet):
    """`name` asks the LSP for an opening funded from `wallet`: (its error or None, whether it reached the LSP)."""
    t = tenant(name)
    before = len(lsp_calls)
    _, body = http('/lsp/rpc', {'jsonrpc': '2.0', 'id': 1, 'method': 'open_tenant_channel', 'params': [{
        'funding_amount': hex(139 * CKB), 'funding_lock_script': wallet, 'shutdown_script': wallet}]}, 'tok-' + name)
    return body.get('error'), any(m == 'open_tenant_channel' and x == t for m, x in lsp_calls[before:])


def funded(name):
    """`name`'s opening is signed and sent: the LSP's channel is ready."""
    t = tenant(name)
    http('/lsp/rpc', {'jsonrpc': '2.0', 'id': 1, 'method': 'submit_signed_funding_tx', 'params': [{
        'signed_funding_tx': {'inputs': [{'previous_output': {'tx_hash': '0x' + 'ab' * 32, 'index': '0x0'}}]}}]}, 'tok-' + name)
    active['c-' + t] = 'ChannelReady'


def opens(name, wallet):
    err, reached = ask_open(name, wallet)
    if err is None and reached:
        funded(name)
    return err is None and reached


def closed(name):
    active.pop('c-' + tenant(name), None)


def cap(wallet=None):
    return http('/lsp/capacity' + ('?wallet=' + urllib.parse.quote(key(wallet)) if wallet else ''))[1]


def fresh():
    for d in (g.fees, active, created, owned, g.building, g.still_building, g.waiting, held):
        d.clear()
    g.opening_now.clear()
    for name in ('wallet_opened', 'wallet_asking'):
        getattr(g, name, {}).clear()
    getattr(g, 'tenant_map_seen', {})['at'] = -60.0
    lsp_down['on'] = False
    opening['mode'] = 'built'
    g.OPENING_FEE = 0
    g.WALLET_CAP = 2


# One open, a second may open; two open, a third is refused before the LSP is asked.
fresh()
c = cap(W)
check(c.get('can_open') is True, 'control: a wallet with none open may open')
check(c.get('wallet_open') == 0 and c.get('wallet_most') == 2, '/capacity: 0 of 2 open for it')
check(opens('a1', W), 'control: its first opening reaches the LSP')
check(cap(W).get('wallet_open') == 1, '/capacity: 1 of 2 open')
check(opens('a2', W), 'with 1 open, a second opening reaches the LSP')
err, reached = ask_open('a3', W)
check(not reached, 'with 2 open, a third is not sent to the LSP')
data = (err or {}).get('data') or {}
check((err or {}).get('code') == -32008 and data.get('code') == 'wallet_cap' and data.get('open') == 2 and data.get('most') == 2,
      'and is refused: code wallet_cap, 2 open of 2')
check([x.get('funded') for x in data.get('channels', [])] == [139 * CKB] * 2 and all(x.get('opened') for x in data.get('channels', [])),
      'the refusal says when each one was opened and with how much')
check('wallet_cap: this wallet has 2 Fiber balances open here' in (err or {}).get('message', ''),
      'its message carries the code and the count, which reach a page through the signer')
c = cap(W)
check(c.get('can_open') is False and c.get('code') == 'wallet_cap' and c.get('wallet_open') == 2 and len(c.get('wallet_channels', [])) == 2,
      '/capacity for that wallet: can_open false, code wallet_cap, 2 open, before any tap')
check(cap().get('can_open') is True and 'code' not in cap(), 'control: /capacity without a wallet is not changed')
c = cap(V)
check(c.get('can_open') is True and c.get('wallet_open') == 0, 'another wallet is told it may open')
check(opens('v1', V), 'and its opening reaches the LSP')
upper = dict(W, code_hash=W['code_hash'].upper().replace('0X', '0x'), args=W['args'].upper().replace('0X', '0x'))
check(not ask_open('a4', upper)[1], 'the same wallet written in capitals is the same wallet')

# One taken out: it may open again.
closed('a1')
check(cap(W).get('can_open') is True and cap(W).get('wallet_open') == 1, '/capacity: one closed, 1 of 2 open')
check(opens('a3', W), 'with one of the two closed, it may open again')
check(not ask_open('a5', W)[1], 'and then a fourth is refused: 2 open again')

# Being opened counts: built and not signed yet, or asked and not answered yet.
fresh()
check(opens('b1', W), 'control: the first opens')
err, reached = ask_open('b2', W)
check(err is None and reached, 'a second is built, not signed yet')
check(not ask_open('b3', W)[1], 'a third is refused while the second waits for its signature')
check(ask_open('b2', W)[1], "the second's own request again is not refused")
g.building.clear()
active.pop('c-' + tenant('b2'))
check(ask_open('b3', W)[1], 'once the LSP dropped the unsigned second, a third may open')
# Two at once never both get past the cap: one with the LSP counts until the LSP answers it.
fresh()
check(opens('k1', W), 'control: the first opens')
held[tenant('k2')] = threading.Event()
second = {}
asking = threading.Thread(target=lambda: second.update(r=ask_open('k2', W)))
asking.start()
for _ in range(200):
    if ('open_tenant_channel', tenant('k2')) in lsp_calls:
        break
    time.sleep(0.01)
err, reached = ask_open('k3', W)
check(not reached and ((err or {}).get('data') or {}).get('code') == 'wallet_cap', 'while a second is with the LSP, a third at that moment is refused')
check(cap(W).get('wallet_open') == 2, '/capacity meanwhile: the one with the LSP counts, 2 of 2')
held[tenant('k2')].set()
asking.join()
held.clear()
check(second['r'][0] is None and second['r'][1], 'the second, answered, is built')
check(not ask_open('k3', W)[1], 'and a third is still refused: 2 open')

# Waiting its turn is not being opened: the LSP was not asked, and a page that stops asking has
# nothing there. Each one counts from its turn, before the LSP is asked, so
# of two waiting the first to reach the LSP opens and the other is refused then.
fresh()
check(opens('b1', W), 'control: the first opens')
g.OPENINGS_AT_ONCE, at_once = 0, g.OPENINGS_AT_ONCE
err, reached = ask_open('b2', W)
check('ahead' in (err or {}).get('message', '') and not reached, 'a second waits its turn in the line')
c = cap(W)
check(c.get('can_open') is True and c.get('wallet_open') == 1, '/capacity meanwhile: 1 open, the one waiting is not counted')
err, reached = ask_open('b3', W)
check('ahead' in (err or {}).get('message', '') and not reached, 'a third from another device waits its turn too, not refused')
g.OPENINGS_AT_ONCE = at_once
check(opens('b3', W), 'its turn come, the third opens')
err, reached = ask_open('b2', W)
check(not reached and ((err or {}).get('data') or {}).get('code') == 'wallet_cap', 'then the second is refused: 2 open')
# One built between an opening's first count and its turn: counted again at the turn, in one lock
# with taking its place at the LSP, so it never reaches the LSP.
fresh()
check(opens('b1', W), 'control: the first opens')
turn_of = g.turn_of


def other_first(t):
    if t == tenant('b4'):
        opens('b5', W)
    return turn_of(t)


g.turn_of = other_first
err, reached = ask_open('b4', W)
g.turn_of = turn_of
check(not reached and ((err or {}).get('data') or {}).get('code') == 'wallet_cap', 'another built before its turn: refused at its turn, before the LSP')
check(tenant('b4') not in g.opening_now and len(cap(W).get('wallet_channels', [])) == 2, 'its place at the LSP is given back, and 2 are open')

# An opening the LSP refused does not count, nor one it answered without building it.
fresh()
check(opens('c1', W), 'control: the first opens')
opening['mode'] = 'refused'
err, reached = ask_open('c2', W)
check(reached and 'CapacityNotEnough' in (err or {}).get('message', ''), 'a second is refused by the LSP')
opening['mode'] = 'built'
check(opens('c3', W), 'and does not count: another second opens')
check(not ask_open('c4', W)[1], 'then a third is refused: 2 open')
fresh()
check(opens('c1', W), 'control: the first opens')
opening['mode'] = 'building'
check(ask_open('c2', W)[1], 'a second the LSP is still building after its 30 s')
c = cap(W)
check(c.get('can_open') is True and c.get('wallet_open') == 1,
      'answered without its opening, it does not count: nothing of it can be signed before it asks again')
opening['mode'] = 'built'
check(ask_open('c2', W)[1], 'the second gets its opening when it asks again')
check(not ask_open('c3', W)[1], 'and then a third is refused: 2 open')
fresh()
check(opens('c1', W), 'control: the first opens')
opening['mode'] = 'silent'
check(ask_open('c2', W)[1], 'a second the LSP does not answer at all')
opening['mode'] = 'built'
check(cap(W).get('wallet_open') == 1 and opens('c3', W), 'does not count either: another second opens')
check(not ask_open('c2', W)[1], 'and the first second asking again is refused: 2 open, the cap kept')

# One wallet's Top up tapped in two browsers 0.35 s apart. A's opening was built from the wallet's
# coins, so the LSP could not build B's; B's two tries after that waited 30 s each and were told
# to retry (timeout). B's page then read /capacity, which counted B's own failed opening as a
# second balance: "already has 2 Fiber balances open", 1 open.
fresh()
check(opens('r1', W), "control: A's opening is built and signed")
opening['mode'] = 'not built'
err, reached = ask_open('r2', W)
check(reached and 'capacity not enough' in (err or {}).get('message', ''), "B's first try: the LSP cannot build it from the wallet's coins")
opening['mode'] = 'building'
check(ask_open('r2', W)[1] and ask_open('r2', W)[1], "B's second and third tries reach the LSP and are told to retry")
c = cap(W)
check(c.get('can_open') is True and c.get('wallet_open') == 1 and 'code' not in c,
      "B's page then reads 1 open of 2: its own failed opening is not counted")
opening['mode'] = 'built'
check(opens('r3', W), 'another browser of the wallet may open the second')
err, reached = ask_open('r2', W)
check(not reached and ((err or {}).get('data') or {}).get('open') == 2, 'and B asking again after that is refused: 2 open, the cap kept')

# Openings from before wallets.json: the fee's record names their wallet.
fresh()
for name in ('o1', 'o2'):
    t = tenant(name)
    g.fees[t] = {'fee': FEE, 'since': 1_761_000_000, 'paid': 1, 'wallet': key(W)}
    owned[t], active['c-' + t] = 'c-' + t, 'ChannelReady'
err, reached = ask_open('o3', W)
check(not reached and ((err or {}).get('data') or {}).get('open') == 2, 'two open before this change, known from fees.json: a third is refused')
closed('o2')
check(ask_open('o3', W)[1], 'with one of them closed, it may open')

# A count the LSP cannot give refuses rather than opens.
fresh()
check(opens('d1', W) and opens('d2', V), 'control: one opens from each wallet')
check(opens('d3', W), 'control: a second from the first')
lsp_down['on'] = True
err, reached = ask_open('d4', W)
check(not reached and (err or {}).get('code') == -32009 and ((err or {}).get('data') or {}).get('code') == 'wallet_cap_unknown',
      'the LSP not saying which are open: a third is refused, code wallet_cap_unknown')
c = cap(W)
check(c.get('can_open') is False and c.get('code') == 'wallet_cap_unknown' and c.get('wallet_open') is None,
      '/capacity says it: can_open false, wallet_cap_unknown, the count not known')
check(ask_open('d5', V)[1], 'control: a wallet with one open still opens a second, which cannot reach the cap')
c = cap(V)
check(c.get('can_open') is False and c.get('code') == 'wallet_cap_unknown', '/capacity: then that one may not open a third either')
lsp_down['on'] = False
check(ask_open('d4', W)[1] is False, 'the LSP back, the first wallet has 2 open and is refused')
closed('d1')
check(ask_open('d4', W)[1], 'and with one closed it opens')

# A channel built a moment ago counts while the LSP's list, asked before, does not show it.
fresh()
g.WALLET_BUILT_FRESH = 60
check(opens('e1', W) and opens('e2', W), 'control: two open')
active.clear()
check(not ask_open('e3', W)[1], 'built seconds ago and not in the list yet: a third is refused')
g.WALLET_BUILT_FRESH = 0
check(ask_open('e3', W)[1], 'control: no longer fresh and not listed, they are not counted')

# The fee stays once per wallet; a refused opening owes nothing.
fresh()
g.OPENING_FEE = FEE
check(opens('f1', W), 'control: the first opens')
g.fees[tenant('f1')]['paid'] = 1
check(opens('f2', W) and g.fee_due(tenant('f2')) == 0, 'the second opens and owes no fee: the wallet paid it')
check(not ask_open('f3', W)[1] and tenant('f3') not in g.fees, 'the third is refused and owes nothing')
check(cap(W).get('opening_fee') == 0, '/capacity still says no fee for that wallet')
g.OPENING_FEE = 0

# Off at 0; kept on disk under an HMAC, never the wallet itself.
fresh()
g.WALLET_CAP = 0
check(opens('g1', W) and opens('g2', W) and opens('g3', W), 'control: off, a third opens')
check('code' not in cap(W) and cap(W).get('can_open') is True, 'control: off, /capacity says nothing of it')
g.WALLET_CAP = 2
check(not ask_open('g4', W)[1], 'on again, the openings made while off count')
kept = open(os.environ['GATEWAY_WALLETS']).read() if os.path.exists(os.environ['GATEWAY_WALLETS']) else ''
check('g1' * 32 in kept and W['args'][2:] not in kept and W['code_hash'][2:] not in kept,
      'wallets.json keeps each opening without naming the wallet')
print(f'{len(failed)} failed' if failed else 'all ok', flush=True)
os._exit(1 if failed else 0)
