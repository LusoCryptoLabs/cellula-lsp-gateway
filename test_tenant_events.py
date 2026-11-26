"""POST /lsp/wait answers when the LSP says a tenant changed (tenant_events.py, gateway.py): its own
changes only, at once, and every waiter when the LSP is no longer heard. The LSP's WebSocket is a
stand-in here.
Run: python3 test_tenant_events.py"""
import base64, hashlib, json, os, socket, struct, sys, tempfile, threading, time, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'))
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402
import tenant_events  # noqa: E402

g.save = lambda: None
g.WAIT_SECONDS = 1
T = {'a': 'a' * 64, 'b': 'b' * 64}
for name, t in T.items():
    g.tenants['tok' + name] = t


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what)
    if not cond:
        sys.exit(1)


class FakeLsp:
    """The LSP's RPC port as the subscription sees it: one connection at a time."""

    def __init__(self):
        self.srv = socket.socket()
        self.srv.bind(('127.0.0.1', 0))
        self.srv.listen(4)
        self.port = self.srv.getsockname()[1]
        self.conn = None
        self.auth = None
        self.asked = None
        self.pongs = []
        self.ready = threading.Event()
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            c, _ = self.srv.accept()
            head = b''
            while b'\r\n\r\n' not in head:
                head += c.recv(4096)
            lines = head.decode().split('\r\n')
            hdr = {l.split(':', 1)[0].lower(): l.split(':', 1)[1].strip() for l in lines[1:] if ':' in l}
            self.auth = hdr.get('authorization')
            accept = base64.b64encode(hashlib.sha1((hdr['sec-websocket-key'] + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
            c.sendall(f'HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n'.encode())
            self.conn = tenant_events.Conn(c)
            op, data = self.conn.message()
            self.asked = json.loads(data)
            self.frame(json.dumps({'jsonrpc': '2.0', 'id': self.asked['id'], 'result': 'sub-1'}).encode())
            self.ready.set()
            try:
                while True:
                    op, data = self.conn.message()
                    if op == 10:
                        self.pongs.append(data)
            except OSError:
                pass

    def frame(self, data, op=1, fin=True):
        n = len(data)
        head = bytes([(0x80 if fin else 0) | op]) + (bytes([n]) if n < 126 else bytes([126]) + struct.pack('>H', n) if n < 65536 else bytes([127]) + struct.pack('>Q', n))
        self.conn.s.sendall(head + data)

    def change(self, change):
        self.frame(json.dumps({'jsonrpc': '2.0', 'method': 'store_changes', 'params': {'subscription': 'sub-1', 'result': change}}).encode())

    def drop(self):
        self.ready.clear()
        # shutdown, not only close: its reading thread holds the socket, and close alone sends no FIN.
        self.conn.s.shutdown(socket.SHUT_RDWR)
        self.conn.s.close()


srv = g.ThreadingHTTPServer(('127.0.0.1', 0), g.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f'http://127.0.0.1:{srv.server_address[1]}'


def wait(name, since):
    req = urllib.request.Request(base + '/lsp/wait', json.dumps({'since': since}).encode(),
                                 {'content-type': 'application/json', 'authorization': 'Bearer tok' + name})
    t0 = time.monotonic()
    try:
        r = urllib.request.urlopen(req)
        return r.status, json.loads(r.read()), time.monotonic() - t0
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b'{}'), time.monotonic() - t0


def bare(said):
    """What /lsp/wait says, its asks for invoices on the spot (none here) left out."""
    assert said.get('asks') == [], said
    return {k: v for k, v in said.items() if k != 'asks'}


def later(seconds, fn):
    threading.Timer(seconds, fn).start()


# No subscription: not live, said at once, so the page asks on its own clock.
status, said, took = wait('a', 0)
check(status == 200 and bare(said) == {'seq': 0, 'live': False} and took < 0.5, 'no events token: not live, at once')

lsp = FakeLsp()
g.activity = tenant_events.Activity(f'http://127.0.0.1:{lsp.port}', 'events-token', lambda *a: None)
g.activity.start()
check(lsp.ready.wait(5), 'the gateway subscribes')
check(lsp.auth == 'Bearer events-token' and lsp.asked['method'] == 'subscribe_store_changes', 'with the events token, to the store changes')
time.sleep(0.2)

status, said, took = wait('a', -1)
check(bare(said) == {'seq': 0, 'live': True} and took < 0.5, "a page's first wait is answered at once")

later(0.3, lambda: lsp.change({'TenantActivity': {'tenant_id': T['a']}}))
status, said, took = wait('a', 0)
check(bare(said) == {'seq': 1, 'live': True} and 0.25 < took < 0.6, 'a change of its tenant answers the wait as it comes')

later(0.3, lambda: lsp.change({'TenantActivity': {'tenant_id': T['b']}}))
status, said, took = wait('a', 1)
check(bare(said) == {'seq': 1, 'live': True} and took > 0.9, "control: another tenant's change does not answer it")
status, said, took = wait('b', 0)
check(bare(said) == {'seq': 1, 'live': True} and took < 0.5, 'that tenant hears it')

later(0.3, lambda: lsp.change({'PutPreimage': {'payment_hash': '0x' + '11' * 32, 'payment_preimage': '0x' + '22' * 32}}))
status, said, took = wait('a', 1)
check(said['seq'] == 1 and took > 0.9, "the node's own changes answer nobody")

# A change in two fragments, and one past 64 KiB.
def fragments():
    data = json.dumps({'jsonrpc': '2.0', 'method': 'store_changes', 'params': {'subscription': 'sub-1', 'result': {'TenantActivity': {'tenant_id': T['a']}}}}).encode()
    lsp.frame(data[:20], fin=False)
    lsp.frame(data[20:], op=0)


later(0.2, fragments)
status, said, took = wait('a', 1)
check(said['seq'] == 2 and took < 0.6, 'a change sent in fragments is read whole')
later(0.2, lambda: lsp.change({'PutPaymentSession': {'payment_hash': '0x' + '33' * 32, 'route': 'x' * 70000}, 'pad': 1}) or lsp.change({'TenantActivity': {'tenant_id': T['a']}}))
status, said, took = wait('a', 2)
check(said['seq'] == 3 and took < 0.8, 'a change past 64 KiB is read, and the next one after it')

lsp.frame(b'hi', op=9)
time.sleep(0.3)
check(lsp.pongs == [b'hi'], "the LSP's ping is answered")

status, said, took = wait('c', 0)
check(status == 401, 'an unknown token waits for nothing')

# The LSP gone: every waiter is answered, not live, and the gateway subscribes again.
later(0.3, lsp.drop)
status, said, took = wait('a', 3)
check(said['live'] is False and took < 0.8, f'the LSP gone: the waiter is answered at once, not live ({said}, {took:.2f} s)')
check(lsp.ready.wait(10), 'the gateway subscribes again')
time.sleep(0.2)
status, said, took = wait('a', said['seq'])
check(said['live'] is True and took < 0.5, 'subscribed again: live, and the page told something may have changed')
print('all passed')
