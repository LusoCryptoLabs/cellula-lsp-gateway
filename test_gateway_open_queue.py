"""Openings taken in turn (gateway.py, turn_of): at most OPENINGS_AT_ONCE with the LSP at once, the
rest told how many are ahead, first come first served, and a waiter that stops asking for a minute
loses its place. A load test with 25 openings at once had all of them time out. The function is
read out of gateway.py with its constants. Run: python3 test_gateway_open_queue.py"""
import ast, os, threading

HERE = os.path.dirname(os.path.abspath(__file__))


class Clock:
    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now


def load(at_once):
    tree = ast.parse(open(os.path.join(HERE, 'gateway.py'), encoding='utf-8').read())
    keep = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ('turn_of', 'building_on', 'openings_now')]
    keep += [n for n in tree.body if isinstance(n, ast.Assign) and any(getattr(x, 'id', '') in ('WAITER_GONE', 'opening_now', 'still_building', 'waiting') for x in n.targets)]
    clock = Clock()
    ns = {'lock': threading.Lock(), 'time': clock, 'OPENINGS_AT_ONCE': at_once}
    exec(compile(ast.Module(body=keep, type_ignores=[]), 'gateway.py', 'exec'), ns)
    ns['OPENINGS_AT_ONCE'] = at_once
    return ns, clock


def in_turn():
    g, clock = load(2)
    turn = g['turn_of']
    assert turn('a') is None and turn('b') is None, 'two at once go to the LSP'
    assert turn('c') == 1 and turn('d') == 2, 'the next are told their place'
    assert turn('a') is None, 'one already opening keeps its slot when it asks again'
    g['opening_now'].discard('a')
    clock.now += 5
    assert turn('d') == 1, 'a slot frees: the one who came later still waits behind the first'
    assert turn('c') is None, 'and the first waiting takes it'
    assert turn('d') == 1
    print('ok first come first served, places told')


def gone():
    g, clock = load(1)
    turn = g['turn_of']
    assert turn('a') is None
    assert turn('b') == 1 and turn('c') == 2
    clock.now += g['WAITER_GONE'] + 1
    assert turn('c') == 1, 'b stopped asking for a minute and lost its place'
    g['opening_now'].discard('a')
    assert turn('c') is None
    print('ok a waiter that leaves loses its place')


def kept_while_building():
    # The LSP answers after 30 s while it still builds (fnn rpc/channel.rs, open_tenant_channel).
    interrupted = {'error': {'message': 'tenant opening interrupted; retry the same request: timeout'}}
    g, clock = load(1)
    turn = g['turn_of']
    assert g['building_on'](interrupted)
    assert not g['building_on']({'error': {'message': 'tenant opening interrupted; retry the same request: closed'}})
    assert not g['building_on']({'result': {}}) and not g['building_on'](None)
    assert turn('a') is None and turn('b') == 1
    g['opening_now'].discard('a')
    g['still_building']['a'] = clock.now
    clock.now += 3
    assert turn('b') == 1, 'a building opening still takes its turn'
    assert turn('a') is None, 'its retry goes straight back to the LSP'
    g['opening_now'].discard('a')
    assert turn('b') is None, 'answered, the turn passes on'
    print('ok an opening the LSP still builds keeps its turn')


def building_left():
    g, clock = load(1)
    turn = g['turn_of']
    assert turn('a') is None and turn('b') == 1
    g['opening_now'].discard('a')
    g['still_building']['a'] = clock.now
    clock.now += g['WAITER_GONE'] + 1
    assert turn('b') is None, 'a tenant that does not come back for its opening frees the turn'
    print('ok a kept turn not taken frees after a minute')


def shown_while_kept():
    # /lsp/capacity's "opening" showed a kept turn for good when nobody asked for a turn after it.
    g, clock = load(5)
    g['still_building']['a'] = clock.now
    assert g['openings_now']() == 1, 'a kept turn counts as opening'
    clock.now += g['WAITER_GONE'] + 1
    assert g['openings_now']() == 0, 'and stops counting once it lapses, with nobody asking'
    print('ok a lapsed kept turn is not shown as opening')


if __name__ == '__main__':
    in_turn()
    gone()
    kept_while_building()
    building_left()
    shown_while_kept()
