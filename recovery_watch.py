"""A recovery under way, told outside the app: the owner of a wallet with
guardians learned of a guardians' proposal only while the wallet was open, and has the account's
delay (about seven days) to stop one that is not theirs. A browser that asks is told, once per
recovery, when that wallet's settings cell shows one pending. What is watched is on chain for anyone
to read; what is kept is the account id and push subscriptions.

The gateway (gateway.py) runs this watch; recovery-watch.py runs it alone, for a network with no
LSP."""
import base64, hashlib, ipaddress, json, threading, time, urllib.parse, urllib.request

SUBS_MAX = 3      # browsers per wallet
WATCH_ALL = 2000  # wallets in all; the one refreshed longest ago leaves first
EVERY = 60        # seconds between looks
PER_CLIENT = 10   # asks a minute from one client
MESSAGE = {'title': 'A recovery of your wallet started', 'body': 'If it was not you, open your cellula wallet and stop it.', 'url': '/'}
PUSH_HOSTS = ('.googleapis.com', '.google.com', '.mozilla.com', '.push.apple.com', '.notify.windows.com')


def script_hash(code_hash, hash_type, args):
    """A CKB script's hash: blake2b-256, personal 'ckb-default-hash', of its molecule table."""
    code, a = bytes.fromhex(code_hash[2:]), bytes.fromhex(args[2:])
    body = code + bytes([{'data': 0, 'type': 1, 'data1': 2, 'data2': 4}[hash_type]]) + len(a).to_bytes(4, 'little') + a
    head = b''.join(n.to_bytes(4, 'little') for n in (16 + len(body), 16, 48, 49))
    return '0x' + hashlib.blake2b(head + body, digest_size=32, person=b'ckb-default-hash').hexdigest()


def pending_root(data):
    """The root of the recovery pending in settings data, or None: the flag at byte 11, then 32 bytes."""
    b = bytes.fromhex(data[2:]) if isinstance(data, str) and data.startswith('0x') else b''
    return '0x' + b[12:44].hex() if len(b) >= 44 and b[11] == 1 else None


def settings_cells(rpc, lock_code_hash, account):
    """The typed cells under the account's lock, as the node's index has them."""
    search = {'script': {'code_hash': lock_code_hash, 'hash_type': 'type', 'args': account}, 'script_type': 'lock',
              'filter': {'script_len_range': ['0x1', '0x100']}}
    body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'get_cells', 'params': [search, 'desc', '0x20']}).encode()
    req = urllib.request.Request(rpc, body, {'content-type': 'application/json', 'user-agent': 'cellula-recovery-watch'})
    return json.load(urllib.request.urlopen(req, timeout=20))['result']['objects']


ALGO_WEBAUTHN = 0xFE


def settings_cell(account, cells):
    """The account's settings cell among `cells`: the one whose type hash is the account id; None
    when there is no such cell."""
    for c in cells:
        t = c['output'].get('type')
        if t and script_hash(t['code_hash'], t['hash_type'], t['args']) == account:
            return c
    return None


def settings_of(account, cells):
    """The account's settings data (bytes), from its settings cell; None when there is no such cell."""
    c = settings_cell(account, cells)
    return None if c is None else bytes.fromhex((c.get('output_data') or '0x')[2:])


def passkey_hashes(settings):
    """The blake160 hashes (hex) of the account's passkey authenticators (the account
    lock's settings cell: n_auth at byte 44, then records of 61 bytes, algo first)."""
    if not settings or len(settings) < 45:
        return set()
    n = settings[44]
    records = [settings[45 + 61 * i:45 + 61 * (i + 1)] for i in range(n)]
    return {r[1:21].hex() for r in records if len(r) == 61 and r[0] == ALGO_WEBAUTHN}


def proof_challenge(account, endpoint):
    """What a wallet's passkey signs to show that this browser is its holder's: the account and the
    browser's push endpoint, so an answer cannot serve another of either."""
    return hashlib.sha256(('cellula-recovery-watch:v1:%s:%s' % (account, endpoint)).encode()).digest()


def proof_ok(account, endpoint, field, settings, rp_ids, origins):
    """Whether `field` (hex, the wallet's WebAuthn field: authData_len (2) | authData | clientData_len
    (2) | clientDataJSON | public key (64) | r | s) is a passkey of the account answering
    proof_challenge, user present and verified, for one of `rp_ids` and, when given, `origins`."""
    try:
        f = bytes.fromhex(field[2:] if field.startswith('0x') else field)
        n = int.from_bytes(f[0:2], 'big')
        auth = f[2:2 + n]
        m = int.from_bytes(f[2 + n:4 + n], 'big')
        client = f[4 + n:4 + n + m]
        pub = f[4 + n + m:68 + n + m]
        sig = f[68 + n + m:132 + n + m]
        if len(auth) < 37 or len(pub) != 64 or len(sig) != 64:
            return False
        data = json.loads(client)
        want = base64.urlsafe_b64encode(proof_challenge(account, endpoint)).rstrip(b'=').decode()
        if data.get('type') != 'webauthn.get' or data.get('challenge') != want:
            return False
        if origins and data.get('origin') not in origins:
            return False
        if auth[:32] not in {hashlib.sha256(r.encode()).digest() for r in rp_ids}:
            return False
        if auth[32] & 0x05 != 0x05:
            return False
        key_hash = hashlib.blake2b(pub, digest_size=32, person=b'ckb-default-hash').digest()[:20].hex()
        if key_hash not in passkey_hashes(settings):
            return False
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec, utils
        key = ec.EllipticCurvePublicNumbers(int.from_bytes(pub[:32], 'big'), int.from_bytes(pub[32:], 'big'), ec.SECP256R1()).public_key()
        der = utils.encode_dss_signature(int.from_bytes(sig[:32], 'big'), int.from_bytes(sig[32:], 'big'))
        key.verify(der, auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return True
    except Exception:
        return False


def recovery_pending(account, cells):
    """The root of the recovery pending on the account's settings cell (the one whose type hash is
    the account id), or None when none is, or there is no such cell."""
    c = settings_cell(account, cells)
    return None if c is None else pending_root(c.get('output_data'))


def recovery_id(cell, root):
    """What tells one recovery from another: the settings cell that holds it, since every ask
    (Propose) makes that cell anew. The root does not: the same new passkey asked again after a stop
    has the same root. A cell given without its out point goes by its root."""
    op = cell.get('out_point') or {}
    return '%s:%d' % (op['tx_hash'], int(op['index'], 16)) if op.get('tx_hash') else root


def block_of(cell):
    """The block of a cell as the node gives it (hex), or None when not given."""
    try:
        return int(cell['block_number'], 16)
    except (KeyError, TypeError, ValueError):
        return None


def push_endpoint_ok(endpoint):
    u = urllib.parse.urlsplit(endpoint) if isinstance(endpoint, str) else None
    return bool(u and u.scheme == 'https' and u.hostname and any(u.hostname.endswith(h) for h in PUSH_HOSTS))


def client_key(ip):
    """Who asks, for a per-client limit: an IPv4 address as is, an IPv6 one by its /64, which one
    holder has whole (so each of a /64's addresses is not counted apart)."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if addr.version == 4:
        return str(addr)
    if addr.ipv4_mapped is not None:
        return str(addr.ipv4_mapped)
    return str(ipaddress.ip_network(f'{addr}/64', strict=False))


def subscription_ok(sub):
    """A browser's push subscription as push services make them: a known service's https endpoint
    of at most 512 characters, a P-256 key of 65 bytes and an auth secret of 16 (kept to this
    size because the whole file is rewritten under the lock)."""
    if not isinstance(sub, dict):
        return False
    endpoint, keys = sub.get('endpoint'), sub.get('keys')
    if not (isinstance(endpoint, str) and len(endpoint) <= 512 and push_endpoint_ok(endpoint) and isinstance(keys, dict)):
        return False
    try:
        unb64u = lambda t: base64.urlsafe_b64decode(t + '=' * (-len(t) % 4))
        return len(unb64u(keys['p256dh'])) == 65 and len(unb64u(keys['auth'])) == 16
    except Exception:
        return False


def allowed(counts, key, per_minute, now, window=60):
    """Count one more request of `key` unless it made `per_minute` in the last `window` seconds (a
    minute unless said). Called with the lock held."""
    recent = [x for x in counts.get(key, ()) if now - x < window]
    if len(recent) >= per_minute:
        counts[key] = recent
        return False
    counts[key] = recent + [now]
    if len(counts) > 10000:
        # Clients that stopped asking are forgotten after a minute, so many cannot fill memory.
        for k in [k for k, v in counts.items() if not v or now - v[-1] >= window]:
            del counts[k]
    return True


class Watch:
    """The wallets watched and their browsers, in `state` (account id -> {'subs', 'root', 'block'},
    each sub's 'told' the recovery_id it was told of), kept by
    `save()` and told through `send(sub, message)`, both called as the watch runs so a caller can
    swap them. `lock` guards `state` with the caller's other state. `most()` bounds the wallets
    watched (WATCH_ALL unless said)."""

    def __init__(self, state, lock, save, send, log, most=None):
        self.state, self.lock, self.save, self.send, self.log = state, lock, save, send, log
        self.most = most or (lambda: WATCH_ALL)

    def look(self, account, cells):
        """Tell the account's browsers of a recovery pending they were not told of. A browser counts
        as told only once its push service took the message, so one that failed is asked again the
        next round (the root used to be marked told before any push landed). A recovery
        is its settings cell (recovery_id), so one asked again after a stop that no look saw is told
        too. Returns how many were asked this round."""
        cell = settings_cell(account, cells)
        with self.lock:
            w = self.state.get(account)
            # A node that did not give the settings cell says nothing about it this round.
            if not w or cell is None:
                return 0
            # Nor does one behind the node seen last (reads fall back to a second node): its older
            # cell would tell a recovery again.
            block = block_of(cell)
            if block is not None:
                if block < w.get('block', -1):
                    return 0
                w['block'] = block
            root = pending_root(cell.get('output_data'))
            if not root:
                if w.get('root') is not None or any('told' in x for x in w['subs']):
                    w['root'] = None
                    for x in w['subs']:
                        x.pop('told', None)
                    self.save()
                return 0
            w['root'] = root
            rid = recovery_id(cell, root)
            subs = [x for x in w['subs'] if x.get('told') != rid]
        message = dict(MESSAGE, tag='recovery-' + account[2:10])
        for sub in subs:
            # One browser's push failing does not keep the others from being told.
            try:
                code = self.send(sub, message)
            except Exception as e:
                code = 'failed ' + str(e)[:80]
            self.log('push recovery', account[:12], code)
            with self.lock:
                if code in (404, 410):
                    w['subs'] = [x for x in w['subs'] if x['endpoint'] != sub['endpoint']]
                elif isinstance(code, int) and 200 <= code < 300:
                    sub['told'] = rid
                self.save()
        return len(subs)

    def put(self, account, sub, owner=False):
        """Watch the account for this browser, or refresh it: a refreshed wallet goes to the end. A
        browser shown to be its holder's (`owner`, a passkey of the account answered) may take the place
        of one that was not; any other only refreshes its own place or takes a free one, and is refused
        (False) when the wallet's list is full, so nobody can push the holder's browsers out. When the
        wallets are too many, those with no holder's browser leave first,
        then the one refreshed longest ago."""
        entry = {'endpoint': sub['endpoint'], 'keys': {'p256dh': sub['keys']['p256dh'], 'auth': sub['keys']['auth']}, 'owner': bool(owner)}
        with self.lock:
            w = self.state.get(account) or {'subs': [], 'root': None}
            old = next((x for x in w['subs'] if x['endpoint'] == entry['endpoint']), None)
            rest = [x for x in w['subs'] if x['endpoint'] != entry['endpoint']]
            if old is not None:
                entry['owner'] = entry['owner'] or bool(old.get('owner'))
                if 'told' in old:
                    entry['told'] = old['told']
            elif len(rest) >= SUBS_MAX:
                if not owner:
                    return False
                rest.remove(next((x for x in rest if not x.get('owner')), rest[0]))
            w['subs'] = rest + [entry]
            self.state.pop(account, None)
            while len(self.state) >= self.most():
                leaving = next((a for a, v in self.state.items() if not any(x.get('owner') for x in v['subs'])), None)
                self.state.pop(leaving if leaving is not None else next(iter(self.state)))
            self.state[account] = w
            self.save()
            return True

    def ask(self, body, cells_of, rp_ids, origins):
        """A browser's ask, past the caller's own checks (the account's form, the per-client limit):
        (status, answer). The wallet must exist on chain (its settings cell), so filling the list
        costs real accounts; a `proof` (proof_ok) makes the browser its holder's."""
        account = body['account']
        if body.get('off'):
            self.off(account, body.get('endpoint'))
            return 200, {'watching': False}
        sub = body.get('subscription') or {}
        if not subscription_ok(sub):
            return 400, {'error': 'a browser push subscription from a known push service'}
        settings = settings_of(account, cells_of(account))
        if settings is None:
            return 404, {'error': 'no wallet with guardians by that id'}
        proof = body.get('proof')
        owner = isinstance(proof, str) and proof_ok(account, sub['endpoint'], proof, settings, rp_ids, origins)
        if proof is not None and not owner:
            return 403, {'error': "that is not this wallet's passkey answering for this browser"}
        if not self.put(account, sub, owner):
            return 409, {'error': "this wallet's alerts are full: turn them on with your passkey", 'full': True}
        return 200, {'watching': True, 'owner': owner}

    def off(self, account, endpoint):
        with self.lock:
            w = self.state.get(account)
            if w:
                w['subs'] = [x for x in w['subs'] if x['endpoint'] != endpoint]
                if not w['subs']:
                    self.state.pop(account)
                self.save()

    def run(self, cells_of, every=EVERY):
        """Look at every watched wallet each `every` seconds, for good (a daemon thread's body)."""
        while True:
            time.sleep(every)
            with self.lock:
                accounts = list(self.state)
            for a in accounts:
                try:
                    self.look(a, cells_of(a))
                except Exception as e:
                    self.log('recovery look failed', a[:12], str(e)[:120])
