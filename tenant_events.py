"""A hosted tenant's changes at the LSP as they happen, for POST /lsp/wait (gateway.py).

The LSP's node says "something of tenant X changed" (a channel, an invoice or a payment of it: the
node's tenant activity store change) over its WebSocket subscription, and a page waiting
for that tenant is answered at once. Without it a page asked every second while a payment moved,
and a payee read its channel every 3 s and its invoices every 5 s: 4.5 s of a 6 s payment were
those waits (dev chain). Only which tenant comes with it, never what changed.

Stdlib only, as the gateway is: a WebSocket client just big enough for one subscription.
"""
import base64, json, os, socket, struct, threading, time, urllib.parse

PING_SECONDS = 30


class Activity:
    def __init__(self, rpc_url, token, log):
        self.url = urllib.parse.urlparse(rpc_url)
        self.token = token
        self.log = log
        self.lock = threading.Lock()
        self.seq = {}  # tenant id -> changes heard since this gateway started
        self.conds = {}  # tenant id -> what its waiters sleep on
        self.live = False

    def start(self):
        threading.Thread(target=self.run, daemon=True).start()

    def wait(self, tenant, since, seconds):
        """The tenant's count of changes as soon as it is not `since`, or after `seconds`; and
        whether changes are heard at all (when not, a page asks on its own clock)."""
        end = time.monotonic() + seconds
        with self.lock:
            cond = self.conds.setdefault(tenant, threading.Condition(self.lock))
            while self.live and self.seq.get(tenant, 0) == since:
                left = end - time.monotonic()
                if left <= 0:
                    break
                cond.wait(left)
            return self.seq.get(tenant, 0), self.live

    def seq_of(self, tenant):
        with self.lock:
            return self.seq.get(tenant, 0)

    def bump(self, tenant):
        with self.lock:
            self.seq[tenant] = self.seq.get(tenant, 0) + 1
            cond = self.conds.get(tenant)
            if cond:
                cond.notify_all()

    def set_live(self, live):
        with self.lock:
            was, self.live = self.live, live
            if was == live:
                return
            # Every waiter answered: what changed while nothing was heard is not known.
            for t, cond in self.conds.items():
                self.seq[t] = self.seq.get(t, 0) + 1
                cond.notify_all()
        self.log('tenant activity', 'heard' if live else 'not heard')

    def run(self):
        while True:
            try:
                self.listen()
            except Exception as e:
                self.log('tenant activity:', str(e)[:160])
            self.set_live(False)
            time.sleep(5)

    def listen(self):
        host, port = self.url.hostname, self.url.port or 80
        conn = Conn(socket.create_connection((host, port), timeout=PING_SECONDS))
        key = base64.b64encode(os.urandom(16)).decode()
        conn.s.sendall((f'GET {self.url.path or "/"} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\n'
                        f'Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n'
                        f'Authorization: Bearer {self.token}\r\n\r\n').encode())
        status = conn.line()
        if b' 101 ' not in status:
            raise OSError(f'upgrade refused: {status[:80]!r}')
        while conn.line() != b'\r\n':
            pass
        conn.send(json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'subscribe_store_changes', 'params': []}))
        pinged = False
        while True:
            try:
                op, data = conn.message()
            except socket.timeout:
                # Quiet for PING_SECONDS: asked once whether it is still there, then given up on.
                if pinged:
                    raise OSError('no answer to a ping')
                conn.send(b'', op=9)
                pinged = True
                continue
            pinged = False
            if op == 9:
                conn.send(data, op=10)
            elif op == 8:
                raise OSError('closed by the LSP')
            elif op == 1:
                self.heard(json.loads(data))

    def heard(self, msg):
        if msg.get('id') == 1:
            if 'error' in msg:
                raise OSError(f'subscription refused: {msg["error"]}')
            self.set_live(True)
            return
        change = (msg.get('params') or {}).get('result')
        if isinstance(change, dict) and isinstance(change.get('TenantActivity'), dict):
            self.bump(change['TenantActivity'].get('tenant_id', ''))


class Conn:
    """One WebSocket connection: frames in (unmasked, from the server), frames out (masked)."""

    def __init__(self, s):
        self.s, self.buf = s, b''

    def read(self, n):
        # A timeout leaves what came in the buffer: the next read goes on from there.
        while len(self.buf) < n:
            chunk = self.s.recv(65536)
            if not chunk:
                raise OSError('connection closed')
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def line(self):
        while b'\r\n' not in self.buf:
            chunk = self.s.recv(4096)
            if not chunk:
                raise OSError('connection closed')
            self.buf += chunk
        i = self.buf.index(b'\r\n') + 2
        out, self.buf = self.buf[:i], self.buf[i:]
        return out

    def message(self):
        """The next whole message, its fragments joined: (opcode, payload)."""
        op, parts = None, []
        while True:
            b1, b2 = self.read(2)
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack('>H', self.read(2))[0]
            elif n == 127:
                n = struct.unpack('>Q', self.read(8))[0]
            mask = self.read(4) if b2 & 0x80 else None
            data = self.read(n)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if b1 & 0x0F >= 8:
                return b1 & 0x0F, data  # a control frame, between fragments or not
            op = op if b1 & 0x0F == 0 else b1 & 0x0F
            parts.append(data)
            if b1 & 0x80:
                return op, b''.join(parts)

    def send(self, data, op=1):
        data = data.encode() if isinstance(data, str) else data
        mask = os.urandom(4)
        n = len(data)
        head = bytes([0x80 | op]) + (bytes([0x80 | n]) if n < 126 else bytes([0xFE]) + struct.pack('>H', n) if n < 65536 else bytes([0xFF]) + struct.pack('>Q', n))
        self.s.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))
