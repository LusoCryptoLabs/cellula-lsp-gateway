"""The Fiber notices the gateway pushes (gateway.py held_notice, idle_notice). The unused-balance
notice once said "Your quick balance has not been used", though the wallet says "Fiber balance". Each notice also says what it is (`kind`) and its
figure apart, for the wallet's worker to say it in the wallet's language. Run: python3 test_gateway_fiber_notices.py"""
import ast, os, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'))
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what, flush=True)
    if not cond:
        os._exit(1)


idle = g.idle_notice(1_800_000_000 + 30 * 86400)
check(idle['title'] == 'Your Fiber balance has not been used', 'the unused balance is called a Fiber balance: ' + idle['title'])
check(idle['kind'] == 'idle' and idle['closes'] == '2027-02-14', 'it says what it is, and the date apart')
check(idle['body'] == 'It closes on 2027-02-14 and its CKB go back to your wallet. A payment before then keeps it.', idle['body'])

held = g.held_notice('0x' + 'ab' * 32, 5 * 10**8)
check(held == {'kind': 'held', 'title': 'A payment waits for you', 'body': '5 CKB is held for you. Open cellula.id to take it.',
               'ckb': '5', 'url': '/app/fiber', 'tag': '0x' + 'ab' * 8}, str(held))
check(g.held_notice('0x' + 'cd' * 32, 150_000_000)['ckb'] == '1.5', 'a fraction as the body says it')

# Nothing the gateway says calls it a quick balance any more (its comments may, its strings not).
said = [n.value for n in ast.walk(ast.parse(open(os.path.join(HERE, 'gateway.py'), encoding='utf-8').read()))
        if isinstance(n, ast.Constant) and isinstance(n.value, str)]
check(not [s for s in said if 'quick balance' in s.lower()], 'no string of the gateway says "quick balance"')
