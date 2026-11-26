"""A pay link tells a payer what a payment needs, not the payee's balance or habits (gateway.py).
It told the exact room in the payee's channel, which is the LSP's side,
so the balance, and the seconds since the payee's page was last open. Now the room is told up to
the most a link pays and to two digits, and the time since in whole hours.
Run: python3 test_gateway_link_privacy.py"""
import os, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'))
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

CKB = 10 ** 8


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what)
    if not cond:
        sys.exit(1)


check(g.coarse_room(1234 * CKB + 56789) == 61 * CKB, 'a large room: told as the most a link pays')
check(g.coarse_room(37 * CKB + 12345678) == 37 * CKB, 'a room under it: two digits, rounded down')
check(g.coarse_room(5 * CKB + 33333333) == 5 * CKB + 30000000, 'a small one: two digits too')
check(g.coarse_room(1) == 1 and g.coarse_room(0) == 0, 'nothing is still nothing, so a closed link says so')


class Fake:
    def reply(self, code, body):
        self.code, self.body = code, body


entry = {'tenant': 'ab' * 32, 'invoices': []}
g.receivable = lambda e: 987654321012
t = 'ab' * 32
g.last_here[t] = g.time.time() - 125
f = Fake()
g.Handler.link_info(f, entry)
check(f.body['receivable'] == str(61 * CKB), 'the link tells no balance: ' + f.body['receivable'])
check(f.body['seen'] == 3600, 'seen two minutes ago: told as within the hour')
g.last_here[t] = g.time.time() - 3 * 3600 - 5
g.Handler.link_info(f, entry)
check(f.body['seen'] == 4 * 3600, 'seen three hours ago: told as within four')
with g.lock:
    g.present[t] = g.time.monotonic()
g.Handler.link_info(f, entry)
check(f.body['seen'] == 0 and f.body['here'] is True, 'open now: here')
# The control: the room itself was the payee's balance to the shannon.
check(str(987654321012) != f.body['receivable'], 'control: the exact room is not what is told')
print('a link tells what a payment needs, not the balance or the minute')
