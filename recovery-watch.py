#!/usr/bin/env python3
"""The recovery watch (recovery_watch.py) as a service of its own, for a network where there is no
LSP and so no gateway to carry it. The same answers as the gateway's, without its /lsp prefix:

    GET  /health            {"ok": true, "watching": how many wallets}
    GET  /push/key          the VAPID key a page subscribes with (Web Push, webpush.py)
    POST /recovery/watch    body {"account", "subscription", "proof"?} or {"account", "off": true,
                            "endpoint"}: tell this browser when a recovery of that wallet (its id,
                            the settings cell's type hash) is pending, once per recovery. With a
                            proof (the wallet's passkey answering for this browser), the browser
                            is the holder's and nobody else's ask can push it out

Configured by the environment; it listens on 127.0.0.1, for a reverse proxy that sets X-Real-IP:
    CKB_RPC                  the CKB node to read cells from (required)
    ACCOUNT_LOCK_CODE_HASH   the account lock's code hash on that network (required)
    WATCH_STATE              where the wallets and their browsers are kept (watch.json here)
    WATCH_VAPID              the VAPID key, made on first start (vapid.pem beside the state)
    WATCH_PUSH_SUBJECT       the contact a push service sees (default https://cellula.id)
    WATCH_PORT               the port to listen on (default 8290)
    WATCH_RP_IDS, WATCH_ORIGINS  where the wallet's passkeys answer (defaults app.cellula.id and
                             https://app.cellula.id)
"""
import json, os, re, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import recovery_watch as rw  # noqa: E402
import webpush  # noqa: E402

CKB_RPC = os.environ.get('CKB_RPC', '')
ACCOUNT_LOCK = os.environ.get('ACCOUNT_LOCK_CODE_HASH', '')
STATE = os.environ.get('WATCH_STATE', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'watch.json'))
VAPID = os.environ.get('WATCH_VAPID', os.path.join(os.path.dirname(STATE), 'vapid.pem'))
SUBJECT = os.environ.get('WATCH_PUSH_SUBJECT', 'https://cellula.id')
PORT = int(os.environ.get('WATCH_PORT', '8290'))
# Where the wallet's passkeys answer from, for the proof that a browser is its holder's.
RP_IDS = os.environ.get('WATCH_RP_IDS', 'app.cellula.id').split(',')
ORIGINS = os.environ.get('WATCH_ORIGINS', 'https://app.cellula.id').split(',')

lock = threading.Lock()
state = json.load(open(STATE)) if os.path.exists(STATE) else {}
asked = {}
vapid = None


def log(*a):
    print(time.strftime('%H:%M:%S'), *a, flush=True)


def save():
    tmp = STATE + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(state, f)
    os.replace(tmp, STATE)


watch = rw.Watch(state, lock, lambda: save(), lambda sub, message: webpush.send(sub, message, vapid, SUBJECT), lambda *a: log(*a))


class Server(ThreadingHTTPServer):
    request_queue_size = 256  # Python's 5 refuses a burst (as in gateway.py)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, status, body):
        data = json.dumps(body).encode()
        try:
            self.send_response(status)
            self.send_header('content-type', 'application/json')
            self.send_header('content-length', str(len(data)))
            self.send_header('cache-control', 'no-store')
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def client(self):
        """Who asks, for the per-client limit: the address nginx puts in X-Real-IP; None from this
        machine."""
        ip = self.headers.get('x-real-ip', '').strip()[:64]
        if ip:
            return rw.client_key(ip)
        peer = self.client_address[0]
        return None if peer.startswith('127.') or peer == '::1' else rw.client_key(peer)

    def do_GET(self):
        path = self.path.split('?')[0]
        if path == '/health':
            with lock:
                return self.reply(200, {'ok': True, 'watching': len(state)})
        if path == '/push/key':
            return self.reply(200, {'key': webpush.vapid_public(vapid)})
        return self.reply(404, {'error': 'not found'})

    def do_POST(self):
        try:
            if self.path.split('?')[0] != '/recovery/watch':
                return self.reply(404, {'error': 'not found'})
            n = int(self.headers.get('content-length') or 0)
            if n > 1 << 16:
                return self.reply(413, {'error': 'request too large'})
            body = json.loads(self.rfile.read(n) or b'{}')
            account = body.get('account')
            if not (isinstance(account, str) and re.fullmatch(r'0x[0-9a-f]{64}', account)):
                return self.reply(400, {'error': 'body {"account": the wallet id, "subscription"} or {"account", "off": true, "endpoint"}'})
            client = self.client()
            with lock:
                fine = client is None or rw.allowed(asked, client, rw.PER_CLIENT, time.monotonic())
            if not fine:
                return self.reply(429, {'error': 'too many asks: try again in a minute'})
            code, answer = watch.ask(body, lambda a: rw.settings_cells(CKB_RPC, ACCOUNT_LOCK, a), RP_IDS, ORIGINS)
            if code == 200 and answer.get('watching'):
                log('recovery watched', account[:12], 'by its holder' if answer.get('owner') else '')
            return self.reply(code, answer)
        except Exception as e:
            log('error', self.path, str(e)[:200])
            return self.reply(500, {'error': 'could not be done just now'})


def main():
    global vapid
    if not CKB_RPC or not re.fullmatch(r'0x[0-9a-f]{64}', ACCOUNT_LOCK):
        sys.exit('set CKB_RPC and ACCOUNT_LOCK_CODE_HASH')
    vapid = webpush.load_vapid(VAPID)
    threading.Thread(target=watch.run, args=(lambda a: rw.settings_cells(CKB_RPC, ACCOUNT_LOCK, a),), daemon=True).start()
    log('recovery watch on', PORT, 'node', CKB_RPC, 'lock', ACCOUNT_LOCK[:12], 'wallets', len(state))
    Server(('127.0.0.1', PORT), Handler).serve_forever()


if __name__ == '__main__':
    main()
