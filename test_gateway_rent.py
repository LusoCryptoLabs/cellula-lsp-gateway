"""Rented room to receive (gateway.py). A node asks for room and
gets an invoice of the LSP's node at the price per 30 days; until it is paid nothing changes for
it; once paid, the LSP funds its next channel that room; a second rent adds to the first; at the end
the LSP funds the default again, and after the grace the channels opened during the rent are
closed, cooperatively. Off, the route answers 404. Each with its control.
The LSP is a stand-in. Run: python3 test_gateway_rent.py"""
import json, os, sys, tempfile, threading, time, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'))
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

CKB = 10**8
NODE = '03' + 'aa' * 32
TENANT, TENANT_NODE = 'ab' * 32, '02' + 'bb' * 32
g.save = lambda: None
invoices = {}  # payment hash -> status
told = []  # set_peer_accept_funding calls, in order
closed = []
channels = []


def operator(method, params):
    if method == 'new_invoice':
        h = '0x%064x' % (len(invoices) + 1)
        invoices[h] = 'Open'
        return {'invoice_address': f'fibt-rent-{len(invoices)}', 'invoice': {'data': {'payment_hash': h}}, 'amount': params['amount']}
    if method == 'get_invoice':
        return {'status': invoices[params['payment_hash']]}
    if method == 'set_peer_accept_funding':
        told.append((params['pubkey'], params['amount']))
        return None
    if method == 'shutdown_channel':
        closed.append(params['channel_id'])
        return None
    if method == 'list_channels':
        return {'channels': channels}
    if method == 'lsp_list_tenants':
        return {'tenants': [{'tenant_id': TENANT, 'invoice_pubkey': TENANT_NODE}]}
    return {}


g.operator = operator


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what, flush=True)
    if not cond:
        os._exit(1)


srv = g.ThreadingHTTPServer(('127.0.0.1', 0), g.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f'http://127.0.0.1:{srv.server_address[1]}'


def http(path, body=None, token=None):
    headers = {'content-type': 'application/json', **({'authorization': 'Bearer ' + token} if token else {})}
    req = urllib.request.Request(base + path, json.dumps(body).encode() if body is not None else None, headers)
    try:
        r = urllib.request.urlopen(req)
        return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b'{}')


# The control: off (testnet), nothing is rented and /capacity says nothing of it.
check(http('/lsp/rent', {'pubkey': NODE, 'room_ckb': 5000, 'months': 1})[0] == 404, 'off: no room is rented')
check('rent_per_month' not in http('/lsp/capacity')[1], 'off: /capacity says nothing of renting')

g.RENT_PER_MONTH = 0.01
check(http('/lsp/capacity')[1]['rent_per_month'] == 0.01, 'on: /capacity says the price')
g.tenants['tok'] = TENANT
code, mine = http('/lsp/rent', {'room_ckb': 2000}, 'tok')
check(code == 200 and g.rents[mine['payment_hash']]['pubkey'] == TENANT_NODE, "a tenant's token and no key: the room is for the tenant's own node")
check(http('/lsp/rent', {'room_ckb': 2000}, 'nobody')[0] == 400 and http('/lsp/rent', {'room_ckb': 2000})[0] == 400,
      'control: no key and no known token is refused')
del g.rents[mine['payment_hash']]
check(g.rent_price(10000 * CKB, 1) == 100 * CKB and g.rent_price(5000 * CKB, 3) == 150 * CKB and g.rent_price(1234 * CKB, 1) == 13 * CKB,
      'the price: 1% of the room per 30 days, up to a whole CKB')
for bad in [{'pubkey': 'nothex', 'room_ckb': 5000}, {'pubkey': NODE, 'room_ckb': 10}, {'pubkey': NODE, 'room_ckb': 10**9},
            {'pubkey': NODE, 'room_ckb': 5000, 'months': 13}, {'pubkey': NODE, 'room_ckb': 'x'}]:
    check(http('/lsp/rent', bad)[0] == 400, f'refused: {bad}')

code, rent = http('/lsp/rent', {'pubkey': '0x' + NODE.upper(), 'room_ckb': 5000, 'months': 1})
check(code == 200 and rent['price'] == 50 * CKB and rent['invoice'].startswith('fibt-rent-'), 'asked: an invoice of the LSP node for 50 CKB')
h = rent['payment_hash']
g.rent_apply()
check(told == [] and http(f'/lsp/rent/{h}')[1]['paid'] is None, 'unpaid: the LSP is told nothing (control)')

invoices[h] = 'Paid'
status = http(f'/lsp/rent/{h}')[1]
check(status['paid'] and status['until'] - status['start'] == g.RENT_MONTH, 'paid: it runs 30 days from now')
check(told[-1] == (NODE, hex(5000 * CKB + g.LSP_RESERVE)), 'the LSP funds that node the room and its reserve')

# Moved to another node of whoever asked (a hosted shop's next channel is a new tenant): only with the
# claim the ask gave; the old node gets the default again, the new one the room.
check(isinstance(rent.get('claim'), str) and len(rent['claim']) == 32, 'the ask gives a claim to whoever asked')
check(http(f'/lsp/rent/{h}/move', {'claim': 'f' * 32}, 'tok')[0] == 403 and g.rents[h]['pubkey'] == NODE, 'a wrong claim moves nothing (control)')
code, moved = http(f'/lsp/rent/{h}/move', {'claim': rent['claim']}, 'tok')
check(code == 200 and moved['pubkey'] == TENANT_NODE, "the claim and a tenant's token: moved to the tenant's node")
check(told[-2] == (NODE, None) and told[-1] == (TENANT_NODE, hex(5000 * CKB + g.LSP_RESERVE)), 'the old node funded the default again, the new one the room')
code, back = http(f'/lsp/rent/{h}/move', {'claim': rent['claim'], 'pubkey': NODE})
check(code == 200 and back['pubkey'] == NODE, 'and moved back by key')

# A second rent of more room, paid while the first runs: it runs after it, and the node gets the most.
code, more = http('/lsp/rent', {'pubkey': NODE, 'room_ckb': 8000, 'months': 1})
invoices[more['payment_hash']] = 'Paid'
second = http(f'/lsp/rent/{more["payment_hash"]}')[1]
check(second['start'] == status['until'], 'a rent paid while one runs starts at its end')

# Rented room is outside the free room's cap: a tenant channel of a renting node is not counted.
g.FREE_ROOM_SHARE = 0.5
# 4,000 free: one more opening (1,000) fits under half without the rented channel, not with it.
g.capacity.update(side=1000 * CKB, free=4000 * CKB)
g.tenant_channels_seen.update(at=time.monotonic(), ids={'c-rented'})
channels[:] = [{'channel_id': 'c-rented', 'pubkey': NODE, 'local_balance': hex(5000 * CKB), 'created_at': hex(int(time.time() * 1000)),
                'state': {'state_name': 'ChannelReady'}}]
g.channels_seen.update(at=time.monotonic(), list=channels)
check(not g.free_room_full(), 'a rented channel is not free room')
with g.lock:
    for x in g.rents.values():
        x['paid'] = None
check(g.free_room_full(), 'control: counted as free room, the same channel fills the cap')
with g.lock:
    for x in g.rents.values():
        x['paid'] = 1

# The end: both rents over. The default again at once; after the grace, the channel opened during the
# rent closes; one opened before it stays.
channels.append({'channel_id': 'c-before', 'pubkey': NODE, 'local_balance': hex(1000 * CKB), 'created_at': hex(1000),
                 'state': {'state_name': 'ChannelReady'}})
with g.lock:
    for x in g.rents.values():
        x['start'] = int(time.time()) - 100
        x['until'] = int(time.time()) - 10
g.RENT_GRACE = 3600
g.rent_end_once()
g.rent_apply()
check(told[-1] == (NODE, None) and closed == [], 'ended: the default again, nothing closed during the grace')
with g.lock:
    for x in g.rents.values():
        x['until'] = int(time.time()) - 7200
        x['start'] = x['until'] - 3600
channels[0]['created_at'] = hex((int(time.time()) - 9000) * 1000)
g.rent_end_once()
check(closed == ['c-rented'], 'after the grace: the channel opened during the rent closes, the one before stays')
g.rent_end_once()
check(closed == ['c-rented'], 'closed once')

# Renewed: a channel opened in the first rent closes when the renewal ends, not when the first does.
g.rents.clear()
closed.clear()
now = int(time.time())
g.rents.update({'0xr1': {'pubkey': NODE, 'room': 5000 * CKB, 'months': 1, 'paid': 1, 'start': now - 9000, 'until': now - 5000, 'ended': None, 'closed': None},
                '0xr2': {'pubkey': NODE, 'room': 5000 * CKB, 'months': 1, 'paid': 1, 'start': now - 5000, 'until': now + 1000, 'ended': None, 'closed': None}})
channels[:] = [{'channel_id': 'c-first-rent', 'pubkey': NODE, 'local_balance': hex(5000 * CKB), 'created_at': hex((now - 8000) * 1000), 'state': {'state_name': 'ChannelReady'}},
               {'channel_id': 'c-before', 'pubkey': NODE, 'local_balance': hex(1000 * CKB), 'created_at': hex((now - 20000) * 1000), 'state': {'state_name': 'ChannelReady'}}]
g.channels_seen.update(at=time.monotonic(), list=channels)
g.RENT_GRACE = 0
g.rent_end_once()
check(closed == [], 'renewed: nothing closes while the renewal runs')
g.rents['0xr2']['until'] = now - 10
g.rent_end_once()
check(closed == ['c-first-rent'], "the renewal's end closes the channel opened in the first rent; the one before stays")
print('all ok', flush=True)
os._exit(0)
