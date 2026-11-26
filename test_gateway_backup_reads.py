"""Reads of kept channels have a limit per client (gateway.py). /backup/find
and /backup/get need no token, and each reached the disk and, for find, the LSP twice. Now a client
asks them BACKUP_READS_PER_CLIENT times a minute, and find takes the LSP's channel list from the
last LIVE_FOR seconds. The LSP is a stand-in. Run: python3 test_gateway_backup_reads.py"""
import json, os, sys, tempfile, threading, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'))
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

g.save = lambda: None
asked = [0]


def live_tenants():
    asked[0] += 1
    return set()


g.live_tenants = live_tenants


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what)
    if not cond:
        sys.exit(1)


srv = g.ThreadingHTTPServer(('127.0.0.1', 0), g.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f'http://127.0.0.1:{srv.server_address[1]}'


def post(path, body, ip):
    req = urllib.request.Request(base + path, json.dumps(body).encode(), {'content-type': 'application/json', 'x-real-ip': ip})
    try:
        return urllib.request.urlopen(req).status
    except urllib.error.HTTPError as e:
        return e.code


find = {'owner': '0x' + '11' * 32, 'access': '22' * 32}
get = {'tenant_id': 'ab' * 32, 'access': '22' * 32}
codes = [post('/lsp/backup/find', find, '198.51.100.1') for _ in range(10)] + [post('/lsp/backup/get', get, '198.51.100.1') for _ in range(10)]
check(all(c in (403, 404) for c in codes), 'twenty reads from one client are answered')
check(post('/lsp/backup/get', get, '198.51.100.1') == 429, 'the next waits')
check(post('/lsp/backup/find', find, '198.51.100.2') == 404, 'another client is answered')
# The control: without the limit the same client goes on.
g.BACKUP_READS_PER_CLIENT = 10 ** 6
check(post('/lsp/backup/get', get, '198.51.100.1') == 403, 'control: with no limit it is answered')

# find asks the LSP once per LIVE_FOR, however many ask (here every find found no wallet, so the
# list was not needed; with one filed, it is).
g.wallet_tenants = lambda owner, access: ['ab' * 32]
g.backup_load = lambda t: {'version': 3}
asked[0] = 0
g.live_seen['at'] = -g.LIVE_FOR
for _ in range(5):
    post('/lsp/backup/find', find, '198.51.100.3')
check(asked[0] == 1, f'five finds asked the LSP for its channels once ({asked[0]})')
srv.shutdown()
print('reads of kept channels are limited per client, and find spares the LSP')
