"""Idle channels give their room back (gateway.py). A tenant channel with no
payment in or out for IDLE_DAYS: the person is told IDLE_NOTICE_DAYS before, the channel closes
cooperatively at its date, and the close is forced IDLE_FORCE_DAYS later if the tenant never signed
it. A payment keeps it; payments under way, rented room and kept nodes are left alone; hello says
when it closes. A cold tenant is not asked, and its close is still forced IDLE_FORCE_DAYS after the
date, at most IDLE_FORCE_PER_ROUND a round, across a restart. Each with its control. The LSP is a
stand-in that refuses a cooperative close while the peer is offline, as Fiber does.
Run: python3 test_gateway_idle.py"""
import importlib, json, os, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
DAY = 86400
KEPT = '02' + 'cc' * 32
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'),
                  IDLE_DAYS='30', IDLE_NOTICE_DAYS='7', IDLE_FORCE_DAYS='7', IDLE_KEEP_PUBKEYS=KEPT)
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

told, shut, rates = [], [], []
channels, tenants = [], []
offline = set()  # channels whose peer is offline although their tenant is not cold
no_force = set()  # channels whose forced close the LSP refuses


def operator(method, params):
    if method == 'lsp_list_tenants':
        return {'tenants': tenants}
    if method == 'shutdown_channel':
        channel_id = params['channel_id']
        shut.append((channel_id, params['force']))
        rates.append(params.get('fee_rate'))
        cold = any(x.get('runtime_status') == 'cold' for x in tenants if x['private_channel_id'] == channel_id)
        if params['force'] and channel_id in no_force:
            raise RuntimeError("shutdown_channel: {'code': -32000, 'message': 'refused'}")
        if not params['force'] and (cold or channel_id in offline):
            # As the gateway's operator() raises Fiber's answer (channel.rs; rpc_error, -32000).
            error = {'code': -32000, 'message': f'Invalid state: Cannot cooperatively shutdown channel {channel_id} while peer is offline'}
            raise RuntimeError(f'shutdown_channel: {error}')
        for c in channels:
            if c['channel_id'] == channel_id:
                c['state'] = {'state_name': 'ShuttingDown'}
        return None
    return {}


notices = []


def stand_ins():
    g.save = lambda: None
    g.operator = operator
    g.channel_list = lambda: channels
    g.tell = lambda t, message: (told.append((t, message['body'])), notices.append(message))


stand_ins()


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what, flush=True)
    if not cond:
        os._exit(1)


def channel(n, local=1000, remote=40, pending=(), pubkey=None, state='ChannelReady', cid=None):
    return {'channel_id': cid or '0x%064x' % n, 'pubkey': pubkey or '02' + ('%02x' % n) * 32, 'state': {'state_name': state},
            'local_balance': hex(local * 10**8), 'remote_balance': hex(remote * 10**8), 'pending_tlcs': list(pending)}


def tenant(n, status=None, cid=None):
    x = {'tenant_id': ('%02x' % n) * 32, 'private_channel_id': cid or '0x%064x' % n}
    if status:
        x['runtime_status'] = status
    return x


T0 = 1_800_000_000

# One quiet channel, one with a payment under way, one with rented room, one kept, one used.
channels[:] = [channel(1), channel(2, pending=[{'id': '0x0'}]), channel(3), channel(4, pubkey=KEPT), channel(5)]
tenants[:] = [tenant(n) for n in range(1, 6)]
g.rents.clear()
g.rents['0x' + 'aa' * 32] = {'pubkey': channels[2]['pubkey'], 'room': 5000 * 10**8, 'paid': True,
                             'start': T0 - DAY, 'until': T0 + 400 * DAY}

g.idle_once(T0)
check(set(g.idle) == {c['channel_id'] for c in channels}, 'every tenant channel is noted on its first round')
check(not told and not shut, 'nothing is told or closed the day a channel is noted')

g.idle_once(T0 + 22 * DAY)
check(not told, 'THE CONTROL: at 22 quiet days, more than the notice before 30, nobody is told')

channels[4]['remote_balance'] = hex(41 * 10**8)  # channel 5 is paid 1 CKB on day 23
g.idle_once(T0 + 23 * DAY)
check([t for t, _ in told] == [('%02x' % 1) * 32], 'at 23 quiet days the person of the quiet channel is told, once')
check('closes on' in told[0][1] and 'A payment before then keeps it' in told[0][1], 'the notice gives the date and how to keep it')
check(notices[0]['title'] == 'Your Fiber balance has not been used' and notices[0]['kind'] == 'idle', 'it is told as a Fiber balance, and says what it is')
check(g.idle['0x%064x' % 1]['close_at'] == T0 + 30 * DAY, 'it closes at 30 quiet days')
check(not any(t == ('%02x' % 2) * 32 for t, _ in told), 'a channel with a payment under way is not told')
check(not any(t == ('%02x' % 3) * 32 for t, _ in told), 'a channel with rented room is not told')
check(not any(t == ('%02x' % 4) * 32 for t, _ in told), 'a kept node is not told')
check(g.idle['0x%064x' % 5]['since'] == T0 + 23 * DAY, 'a payment makes the channel quiet from that day')

g.idle_once(T0 + 24 * DAY)
check(len(told) == 1, 'the person is told once, not every round')
check(g.idle_close_at(('%02x' % 1) * 32) == T0 + 30 * DAY, 'hello says when the told channel closes')
check(g.idle_close_at(('%02x' % 5) * 32) is None, 'THE CONTROL: hello says nothing for a used channel')

g.idle_once(T0 + 29 * DAY)
check(not shut, 'THE CONTROL: nothing closes before its date')
g.idle_once(T0 + 30 * DAY)
check(shut == [('0x%064x' % 1, False)], 'at its date the quiet channel is closed cooperatively, only it')
check(rates == ['0x3e8'], 'at the rate the page approves, 1,000 shannons per KB')
check(g.idle_close_at(('%02x' % 1) * 32) == T0 + 30 * DAY, 'hello still gives the date while the close waits for its signature')

g.idle_once(T0 + 36 * DAY)
check(len(shut) == 1, 'THE CONTROL: a close not signed yet is not forced before IDLE_FORCE')
g.idle_once(T0 + 37 * DAY)
check(shut[-1] == ('0x%064x' % 1, True), 'a close the tenant never signed is forced IDLE_FORCE later')
check(rates[-1] is None, 'a forced close names no rate (Fiber refuses one with force)')
check(g.idle_close_at(('%02x' % 1) * 32) is None, 'hello stops giving a date once the close is forced')
g.idle_once(T0 + 38 * DAY)
check(len(shut) == 2, 'forced once')

del channels[0]
g.idle_once(T0 + 39 * DAY)
check('0x%064x' % 1 not in g.idle, 'a closed channel is forgotten')

# A notice given late (the gateway was down) still leaves the person the whole notice.
channels.append(channel(6))
tenants.append(tenant(6))
g.idle_once(T0 + 40 * DAY)
g.idle_once(T0 + 80 * DAY)
check(g.idle['0x%064x' % 6]['close_at'] == T0 + 87 * DAY, 'a late notice still gives IDLE_NOTICE before the close')

# A payment after the notice keeps the channel, as the notice says.
channels.append(channel(7))
tenants.append(tenant(7))
g.idle_once(T0 + 100 * DAY)
g.idle_once(T0 + 125 * DAY)
check(g.idle_close_at(('%02x' % 7) * 32) == T0 + 132 * DAY, 'the seventh channel is told')
channels[-1]['local_balance'] = hex(999 * 10**8)  # its person pays 1 CKB
g.idle_once(T0 + 126 * DAY)
check(g.idle_close_at(('%02x' % 7) * 32) is None, 'a payment after the notice takes the date away')
g.idle_once(T0 + 132 * DAY)
check(not any(cid == '0x%064x' % 7 for cid, _ in shut), 'and the channel is not closed at the old date')

# THE CONTROL for rented room: once the rent has ended, the same channel is told like any other.
check(not any(t == ('%02x' % 3) * 32 for t, _ in told), 'the rented channel was never told while rented')
g.rents.clear()
g.idle_once(T0 + 133 * DAY)
check(any(t == ('%02x' % 3) * 32 for t, _ in told), 'once its rent is gone, it is told')

# A page left open only says here, every 2 s, and learns the date from it too.
import http.client, threading  # noqa: E402

server = g.Server(('127.0.0.1', 0), g.Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
g.tenants['token-3'] = ('%02x' % 3) * 32
g.tenants['token-5'] = ('%02x' % 5) * 32


def here(token):
    conn = http.client.HTTPConnection('127.0.0.1', server.server_address[1], timeout=5)
    conn.request('POST', '/lsp/here', body=b'{}', headers={'authorization': 'Bearer ' + token})
    return json.loads(conn.getresponse().read())


check(here('token-3')['idle_close_at'] == g.idle['0x%064x' % 3]['close_at'], '/lsp/here gives a told channel its date')
check(here('token-5')['idle_close_at'] is None, 'THE CONTROL: /lsp/here gives a used channel none')
server.shutdown()

# Off: IDLE_DAYS 0 starts no watch (the thread is only started when IDLE is set).
check(g.IDLE == 30 * DAY and g.IDLE_NOTICE == 7 * DAY and g.IDLE_FORCE == 7 * DAY, 'the settings are read in days')

# A hosted tenant's runtime is the LSP's peer for its channels: while the tenant is cold, Fiber
# refuses a cooperative close. The gateway once asked every such channel
# every 600 s, every ask refused, and none was ever forced: the clock started only on an ask.
ROUND = 600
logs = []
g.log = lambda *a: logs.append(' '.join(str(x) for x in a))


def rounds(start, end):
    at = start
    while at < end:
        g.idle_once(at)
        at += ROUND


def cid(n):
    # Told apart by the first 12 characters, as the log gives them.
    return '0x' + ('%02x' % n) * 32


def ch(n):
    return channel(n, cid=cid(n))


def tn(n, status):
    return tenant(n, status, cid=cid(n))


def asks(n):
    return shut.count((cid(n), False))


def forces(n):
    return shut.count((cid(n), True))


def said(n, words):
    return sum(1 for line in logs if words in line and cid(n)[:12] in line)


# 11 cold all along; 12 awake, as before; 13 cold, then its page is back for a round after the
# date; 14 awake but its peer offline, so Fiber refuses its ask too.
T1 = T0 + 200 * DAY
shut.clear()
channels[:] = [ch(11), ch(12), ch(13), ch(14)]
tenants[:] = [tn(11, 'cold'), tn(12, 'hot'), tn(13, 'cold'), tn(14, 'hot')]
offline.add(cid(14))
g.idle_once(T1)
g.idle_once(T1 + 23 * DAY)
check(all(g.idle[cid(n)]['close_at'] == T1 + 30 * DAY for n in (11, 12, 13, 14)), 'the four are told, cold or not')
rounds(T1 + 30 * DAY, T1 + 33 * DAY)
check(asks(11) == 0, 'a cold tenant\'s channel is not asked to close while the tenant is cold')
check(said(11, 'waits for its tenant') == 1, 'and the log says it waits once, not every round')
check(asks(12) == 1 and g.idle[cid(12)]['asked'] == T1 + 30 * DAY, 'THE CONTROL: an awake tenant\'s channel is asked at its date, once')
check(asks(14) > 1 and said(14, 'not closed') == 1, 'an ask Fiber refuses is tried again each round, and logged once')
check(any('Cannot cooperatively shutdown' in line for line in logs if cid(14)[:12] in line), 'with Fiber\'s reason')
tenants[2]['runtime_status'] = 'hot'  # 13's page is back
g.idle_once(T1 + 33 * DAY)
check(asks(13) == 1 and g.idle[cid(13)]['asked'] == T1 + 33 * DAY, 'a cold tenant back awake is asked then')
tenants[2]['runtime_status'] = 'cold'  # and gone again before its signer signed
rounds(T1 + 33 * DAY + ROUND, T1 + 37 * DAY)
check(asks(11) == 0 and asks(13) == 1, 'no ask is repeated for a cold tenant')
check(not any(force for _, force in shut), 'THE CONTROL: nothing is forced before IDLE_FORCE after the date')
g.idle_once(T1 + 37 * DAY)
check(forces(11) == 1, 'a cold tenant\'s close, never asked, is forced IDLE_FORCE after its date')
check(forces(14) == 1, 'an ask Fiber refused is forced IDLE_FORCE after the date too')
check(forces(12) == 1, 'an awake tenant\'s close is forced IDLE_FORCE after its ask, as before')
check(forces(13) == 0, 'THE CONTROL: a close asked late is forced IDLE_FORCE after that ask, not before')
rounds(T1 + 37 * DAY + ROUND, T1 + 40 * DAY)
check(forces(13) == 0, 'not even a round before')
g.idle_once(T1 + 40 * DAY)
check(forces(13) == 1, 'and then it is')
rounds(T1 + 40 * DAY + ROUND, T1 + 41 * DAY)
check(all(forces(n) == 1 for n in (11, 12, 13, 14)), 'each is forced once')
check(g.idle_close_at(('%02x' % 11) * 32) is None, 'hello stops giving the date once it is forced')
offline.clear()

# A restart reads idle.json: the clock of a close nobody could ask is kept.
T2 = T1 + 100 * DAY
channels[:] = [ch(21)]
tenants[:] = [tn(21, 'cold')]
g.idle_once(T2)
g.idle_once(T2 + 23 * DAY)
rounds(T2 + 30 * DAY, T2 + 33 * DAY)
check(asks(21) == 0 and forces(21) == 0, 'the cold tenant\'s channel waits, not asked')
kept = g.idle
importlib.reload(g)
stand_ins()
g.log = lambda *a: logs.append(' '.join(str(x) for x in a))
check(g.idle is not kept and g.idle[cid(21)]['close_at'] == T2 + 30 * DAY and 'asked' not in g.idle[cid(21)], 'after a restart its date is read back from idle.json, still not asked')
rounds(T2 + 33 * DAY, T2 + 37 * DAY)
check(forces(21) == 0, 'THE CONTROL: not forced before its time after the restart')
g.idle_once(T2 + 37 * DAY)
check(forces(21) == 1 and asks(21) == 0, 'forced at its date plus IDLE_FORCE, across the restart')

# 39 at once: at most IDLE_FORCE_PER_ROUND (5) forced a round, each once.
T3 = T2 + 100 * DAY
many = range(100, 139)
channels[:] = [ch(n) for n in many]
tenants[:] = [tn(n, 'cold') for n in many]
g.idle_once(T3)
g.idle_once(T3 + 23 * DAY)
rounds(T3 + 30 * DAY, T3 + 37 * DAY)
check(sum(asks(n) for n in many) == 0 and sum(forces(n) for n in many) == 0, 'THE CONTROL: 39 cold channels, none asked, none forced before their time')
per_round = []
for k in range(10):
    before = sum(forces(n) for n in many)
    g.idle_once(T3 + 37 * DAY + k * ROUND)
    per_round.append(sum(forces(n) for n in many) - before)
check(per_round == [5, 5, 5, 5, 5, 5, 5, 4, 0, 0], 'forced 5 a round, all 39 in 8 rounds: %s' % per_round)
check(all(forces(n) == 1 for n in many), 'each of the 39 forced once')
check(any('wait for the next round' in line for line in logs), 'the log says the rest wait for the next round')

# A forced close the LSP refuses does not hold the others back: it goes after those not tried yet.
T4 = T3 + 100 * DAY
few = range(150, 157)
channels[:] = [ch(n) for n in few]
tenants[:] = [tn(n, 'cold') for n in few]
no_force.update(cid(n) for n in range(150, 155))
g.idle_once(T4)
g.idle_once(T4 + 23 * DAY)
g.idle_once(T4 + 37 * DAY)
check([n for n in few if forces(n)] == [150, 151, 152, 153, 154], 'THE CONTROL: the first round tries the first five, all refused')
g.idle_once(T4 + 37 * DAY + ROUND)
check(all('forced' in g.idle[cid(n)] for n in (155, 156)), 'the next round forces the two not tried before the refused ones')
rounds(T4 + 37 * DAY + 2 * ROUND, T4 + 38 * DAY)
check(said(150, 'not forced') == 1 and forces(150) > 1, 'a refused forced close is tried again, and logged once')
no_force.clear()
print('all idle checks passed')
