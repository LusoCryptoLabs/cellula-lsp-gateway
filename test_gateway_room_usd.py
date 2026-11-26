"""The LSP's room to receive in each new channel, in dollars (gateway.py, ROOM_USD): just before a
CKB opening the LSP's node is told what to put into that tenant's channel, ROOM_USD of CKB at the
kept price plus the reserve; a page that says `x-room: pay` gets the reserve alone, never 0; a node
that rents keeps its rent; a token opening, no price, or the setting off leave the node's default.
/lsp/capacity says the room, and the free room counts what this opening will take. A node whose
default is 0 (it funds only what the gateway names, 2026-11-26): ROOM_CKB while no price is kept, and
an opening it would fund nothing for is refused before the LSP builds it. Each with its control. The
LSP is a stand-in. Run: python3 test_gateway_room_usd.py"""
import json, os, sys, tempfile, threading, time, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'), GATEWAY_FEES=os.path.join(tmp, 'fees.json'),
                  GATEWAY_WALLETS=os.path.join(tmp, 'wallets.json'), ROOM_USD='2.2', ROOM_PAY_ONLY='1',
                  ROOM_FLOOR_CKB='10', ROOM_CEILING_CKB='50000')
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

CKB = 10**8
R = g.LSP_RESERVE
DEFAULT = 299 * CKB
NOW = int(time.time())
failed = []


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what, flush=True)
    if not cond:
        failed.append(what)


def at(usd, when=None):
    return {'usd': usd, 'at': NOW if when is None else when, 'from': {}}


# $2.20 at $0.000785 is 2,802.5 CKB: 2,802, down.
g.spend_price = at(0.000785)
check(g.room_now() == 2802 * CKB, 'room is $2.20 of CKB, down to a whole CKB: 2,802')
check(g.opening_side(False, DEFAULT) == 2802 * CKB + R, 'an opening takes the room plus the reserve')
check(g.opening_side(True, DEFAULT) == R, 'a wallet that only pays takes the reserve alone, never 0')
g.spend_price = at(0.00785)
check(g.opening_side(False, DEFAULT) == 280 * CKB + R, 'CKB ten times up: 280 CKB, the same dollars')
g.spend_price = at(0.000001)
check(g.opening_side(False, DEFAULT) == 50000 * CKB + R, 'a price far down stops at the ceiling')
g.spend_price = None
check(g.opening_side(False, DEFAULT) == DEFAULT, 'no price: the node default')
g.spend_price = at(0.000785, NOW - g.SPEND_STALE - 10)
check(g.opening_side(False, DEFAULT) == DEFAULT, 'a stale price: the node default')
g.ROOM_PAY_ONLY = False
check(g.opening_side(True, DEFAULT) == DEFAULT, 'control: pay-only off, a pay-only ask gets the default')
check(not g.pays_only({'x-room': 'pay'}), 'control: pay-only off, the header is not read')
g.ROOM_PAY_ONLY = True
check(g.pays_only({'x-room': ' Pay '}) and not g.pays_only({}) and not g.pays_only({'x-room': 'receive'}),
      'x-room: pay is read, nothing else is')
g.ROOM_USD, g.ROOM_PAY_ONLY = 0, False
check(not g.room_on() and g.opening_side(False, DEFAULT) == DEFAULT, 'control: both off, the default')
g.ROOM_USD, g.ROOM_PAY_ONLY = 2.2, True
g.spend_price = at(0.000785)

# Through the gateway: what the node is told, and that it is told before the opening.
g.save = lambda: None
g.CHANNELS_FRESH = 0
g.WALLET_BUILT_FRESH = 0
calls = []  # (method, params) in order, operator and tenant calls together
keys = {}  # tenant -> invoice key


def operator(method, params):
    calls.append((method, params))
    if method == 'lsp_list_tenants':
        return {'tenants': [{'tenant_id': t, 'invoice_pubkey': k} for t, k in keys.items()]}
    if method == 'list_channels':
        return {'channels': []}
    if method == 'node_info':
        return {'auto_accept_channel_ckb_funding_amount': hex(node_side['v'])}
    if method == 'set_peer_accept_funding' and fail['on']:
        raise RuntimeError('refused')
    return {}


fail = {'on': False}
node_side = {'v': DEFAULT}  # the node's own default, auto_accept_channel_ckb_funding_amount
last = {}  # the gateway's last answer to an opening


def lsp(body, token):
    calls.append((body['method'], g.tenants[token]))
    return {'jsonrpc': '2.0', 'id': 1, 'error': {'code': -1, 'message': 'stand-in builds nothing'}}


g.operator = operator
g.lsp = lsp
srv = g.ThreadingHTTPServer(('127.0.0.1', 0), g.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f'http://127.0.0.1:{srv.server_address[1]}'
W = {'code_hash': '0x' + 'ab' * 32, 'hash_type': 'type', 'args': '0x' + 'cd' * 20}


def ask_open(name, room=None, token_script=None):
    t = (name * 32)[:64]
    g.tenants['tok-' + name] = t
    keys[t] = '02' + (name * 32)[:64]
    headers = {'content-type': 'application/json', 'x-real-ip': '203.0.113.7', 'authorization': 'Bearer tok-' + name,
               'x-device': 'dev-' + name, **({'x-room': room} if room else {})}
    p = {'funding_amount': hex(139 * CKB), 'funding_lock_script': W, 'shutdown_script': W,
         **({'funding_udt_type_script': token_script} if token_script else {})}
    before = len(calls)
    req = urllib.request.Request(base + '/lsp/rpc', json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'open_tenant_channel', 'params': [p]}).encode(), headers)
    last.clear()
    try:
        last.update(json.loads(urllib.request.urlopen(req).read()))
    except urllib.error.HTTPError:
        pass
    mine = calls[before:]
    told = [c[1] for c in mine if c[0] == 'set_peer_accept_funding']
    order = [c[0] for c in mine if c[0] in ('set_peer_accept_funding', 'open_tenant_channel', 'open_channel_with_external_funding')]
    return t, keys[t], told, order


t, k, told, order = ask_open('a')
check(told == [{'pubkey': k, 'amount': hex(2802 * CKB + R)}], f'the node is told 2,802 CKB plus the reserve for the tenant key: {told}')
check(order and order[0] == 'set_peer_accept_funding' and len(order) == 2, f'told before the opening reaches the LSP: {order}')
t, k, told, order = ask_open('b', room='pay')
check(told == [{'pubkey': k, 'amount': hex(R)}], f'a pay-only opening: the reserve alone: {told}')
g.ROOM_USD, g.ROOM_PAY_ONLY = 0, False
t, k, told, order = ask_open('c', room='pay')
check(told == [] and len(order) == 1, f'control: off, the node is told nothing and the opening goes on: {order}')
g.ROOM_USD, g.ROOM_PAY_ONLY = 2.2, True
g.spend_price = None
t, k, told, order = ask_open('d')
check(told == [{'pubkey': k, 'amount': None}], f'no price: the node is told its default again (a pay-only earlier must not stick): {told}')
g.spend_price = at(0.000785)
g.TOKENS['RUSD'] = {'code_hash': '0x' + '11' * 32, 'hash_type': 'type', 'args': '0x22', 'usd': 1, 'decimals': 8, 'room': 10**9}
g.OPENING_FEE, g.OPENING_FEE_USD = 0, 0
t, k, told, order = ask_open('e', token_script={'code_hash': '0x' + '11' * 32, 'hash_type': 'type', 'args': '0x22'})
check(told == [], f'a token opening keeps its own room: {told}')
del g.TOKENS['RUSD']
# A node that rents keeps its rent.
rk = '02' + ('f' * 64)
g.rents['h1'] = {'pubkey': rk, 'room': 9000 * CKB, 'paid': NOW - 10, 'start': NOW - 10, 'until': NOW + 3600, 'months': 1}
name = 'f'
t = (name * 32)[:64]
keys[t] = rk
check(g.room_for_opening(t, {'params': [{}]}, False) is None and not any(c[0] == 'set_peer_accept_funding' and c[1]['pubkey'] == rk for c in calls),
      'a node that rents keeps its rent: nothing said')
del g.rents['h1']
check(g.room_for_opening(t, {'params': [{}]}, False) == 2802 * CKB + R, 'control: the rent over, the same node gets the room')
fail['on'] = True
t, k, told, order = ask_open('g')
check(len(order) == 2 and order[-1] in ('open_tenant_channel', 'open_channel_with_external_funding'),
      f'the node refuses the setting: the opening still goes on: {order}')
fail['on'] = False

# /lsp/capacity says the room this page would get.
g.capacity.update(side=DEFAULT, free=10**6 * CKB, fits=10, checked=NOW)


def capacity(room=None):
    req = urllib.request.Request(base + '/lsp/capacity', headers={'x-real-ip': '203.0.113.8', **({'x-room': room} if room else {})})
    return json.loads(urllib.request.urlopen(req).read())


c = capacity()
check(c.get('room') == 2802 * CKB and c.get('room_usd') == 2.2, f"capacity says room 2,802 CKB, room_usd 2.2: {c.get('room')}")
check(capacity('pay').get('room') == 0, 'capacity for a pay-only page says no room')
g.ROOM_USD, g.ROOM_PAY_ONLY = 0, False
c = capacity()
check(c.get('room') == DEFAULT - R and 'room_usd' not in c, 'control: off, capacity says the default room')
g.ROOM_USD, g.ROOM_PAY_ONLY = 2.2, True

# The free room counts what this opening will take: a room opening past the share is refused, a
# pay-only one still fits.
g.FREE_ROOM_SHARE = 0.5
g.tenant_channel_ids = lambda: {'x1'}
g.channel_list = lambda: [{'channel_id': 'x1', 'state': {'state_name': 'ChannelReady'}, 'local_balance': hex(1000 * CKB)}]
g.capacity.update(side=DEFAULT, free=2500 * CKB)
check(g.free_room_full(False), 'free room: 1,000 used + 2,902 more is past half of 3,500')
check(not g.free_room_full(True), 'free room: a pay-only opening (100) still fits')
g.ROOM_USD, g.ROOM_PAY_ONLY = 0, False
check(not g.free_room_full(False), 'control: off, the default 299 fits as before')
g.ROOM_USD, g.ROOM_PAY_ONLY = 2.2, True

# A node that funds nothing by default (2026-11-26, the mainnet LSP): it funds only the channels the
# gateway names, so an opening it was told nothing for would never be accepted.
g.FREE_ROOM_SHARE = 1
node_side['v'] = 0
g.spend_price = None
t, k, told, order = ask_open('h')
check(told == [{'pubkey': k, 'amount': None}] and order == ['set_peer_accept_funding'] and (last.get('error') or {}).get('code') == -32013,
      f'default 0, no price, no ROOM_CKB: refused before the LSP builds it: {order} {last}')
node_side['v'] = DEFAULT
t, k, told, order = ask_open('h2')
check(len(order) == 2 and (last.get('error') or {}).get('code') != -32013, f'control: default 299, the same opening goes on: {order}')
node_side['v'] = 0
g.ROOM_CKB = 1200 * CKB
t, k, told, order = ask_open('i')
check(told == [{'pubkey': k, 'amount': hex(1200 * CKB + R)}] and len(order) == 2, f'default 0, no price: ROOM_CKB plus the reserve, and it goes on: {told} {order}')
g.spend_price = at(0.000785)
t, k, told, order = ask_open('j')
check(told == [{'pubkey': k, 'amount': hex(2802 * CKB + R)}] and len(order) == 2, f'a price kept: ROOM_USD, not ROOM_CKB: {told}')
t, k, told, order = ask_open('k', room='pay')
check(told == [{'pubkey': k, 'amount': hex(R)}] and len(order) == 2, f'default 0, pay only: the reserve, and it goes on: {told}')
g.ROOM_USD, g.ROOM_PAY_ONLY, g.ROOM_CKB = 0, False, 1200 * CKB
check(g.room_on() and g.opening_side(False, None) == 1200 * CKB + R, 'ROOM_CKB alone turns the room on')
g.ROOM_CKB = 0
t, k, told, order = ask_open('l')
check(told == [] and order == [] and (last.get('error') or {}).get('code') == -32013, f'default 0, room off: refused, the node told nothing: {order}')
node_side['v'] = DEFAULT
t, k, told, order = ask_open('l2')
check(told == [] and len(order) == 1, f'control: default 299, room off: the opening goes on as before: {order}')
node_side['v'] = 0
g.ROOM_USD, g.ROOM_PAY_ONLY = 2.2, True
fail['on'] = True
t, k, told, order = ask_open('m')
check(order == ['set_peer_accept_funding'] and (last.get('error') or {}).get('code') == -32013, f'default 0, the node refuses the setting: refused: {order}')
fail['on'] = False
g.TOKENS['RUSD'] = {'code_hash': '0x' + '11' * 32, 'hash_type': 'type', 'args': '0x22', 'usd': 1, 'decimals': 8, 'room': 10**9}
t, k, told, order = ask_open('n', token_script={'code_hash': '0x' + '11' * 32, 'hash_type': 'type', 'args': '0x22'})
check(told == [] and len(order) == 1, f'default 0, a token opening keeps its own rule, it goes on: {order}')
del g.TOKENS['RUSD']
# What the pages are told with a default of 0: the dollar room, and nothing when it cannot be priced.
g.capacity.update(side=0, free=10**6 * CKB, fits=10, checked=NOW)
check(capacity().get('room') == 2802 * CKB, 'default 0: capacity says the dollar room')
check(capacity('pay').get('room') == 0, 'default 0: a pay-only page, no room')
g.spend_price = None
check(capacity().get('room') is None, 'default 0, no price, no ROOM_CKB: capacity says no room')
g.ROOM_CKB = 1200 * CKB
check(capacity().get('room') == 1200 * CKB, 'default 0, no price: capacity says ROOM_CKB')
g.ROOM_CKB = 0
g.spend_price = at(0.000785)
g.FREE_ROOM_SHARE = 0.5
g.capacity.update(side=0, free=2500 * CKB)
check(g.free_room_full(False) and not g.free_room_full(True), 'default 0: the free room counts the dollar room, a pay-only opening fits')
g.spend_price = None
check(not g.free_room_full(False), 'default 0, nothing priced: not known, not full')
g.FREE_ROOM_SHARE = 1

srv.shutdown()
if failed:
    print('FAILED:', len(failed))
    sys.exit(1)
print('all ok')
