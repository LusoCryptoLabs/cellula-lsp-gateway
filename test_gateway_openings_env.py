"""How many openings go to the LSP at once comes from OPENINGS_AT_ONCE (gateway.py), 5 without it,
so a busy LSP can be given fewer. Run: python3 test_gateway_openings_env.py"""
import os, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))


def at_once(value):
    tmp = tempfile.mkdtemp()
    open(os.path.join(tmp, 'op.token'), 'w').write('x')
    env = dict(os.environ, GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
               LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'))
    env.pop('OPENINGS_AT_ONCE', None)
    if value is not None:
        env['OPENINGS_AT_ONCE'] = value
    out = subprocess.run([sys.executable, '-c', 'import gateway; print(gateway.OPENINGS_AT_ONCE)'], cwd=HERE, env=env,
                         capture_output=True, text=True, timeout=60)
    return out.stdout.strip().splitlines()[-1]


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what, flush=True)
    if not cond:
        sys.exit(1)


check(at_once(None) == '5', 'control: 5 without the setting, as before')
check(at_once('2') == '2', 'OPENINGS_AT_ONCE=2 lets two at once')
