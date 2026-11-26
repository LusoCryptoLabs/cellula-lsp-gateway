"""Web Push from the gateway, with the standard library and `cryptography` only.

A browser that subscribed gives an endpoint (its push service: FCM, Mozilla, Apple) and two
keys. A message to it is encrypted for those keys (RFC 8291, aes128gcm) and signed by the
gateway's VAPID key (RFC 8292), so the push service delivers it and only that browser reads it.
`test_webpush.py` checks the encryption against the example in RFC 8291 section 5.
"""
import base64, json, os, struct, time, urllib.parse, urllib.request

from cryptography.hazmat.primitives import hashes, hmac, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def b64u(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def unb64u(text):
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def _hmac(key, data):
    h = hmac.HMAC(key, hashes.SHA256())
    h.update(data)
    return h.finalize()


def _expand(prk, info, length):
    # HKDF-Expand for one block, which is all these lengths need.
    return _hmac(prk, info + b'\x01')[:length]


def _public_bytes(key):
    return key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def encrypt(plaintext, ua_public, auth, salt=None, sender=None):
    """The aes128gcm body for one browser: its p256dh public key and auth secret (bytes)."""
    salt = salt or os.urandom(16)
    sender = sender or ec.generate_private_key(ec.SECP256R1())
    as_public = _public_bytes(sender)
    shared = sender.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public))
    ikm = _expand(_hmac(auth, shared), b'WebPush: info\x00' + ua_public + as_public, 32)
    prk = _hmac(salt, ikm)
    cek = _expand(prk, b'Content-Encoding: aes128gcm\x00', 16)
    nonce = _expand(prk, b'Content-Encoding: nonce\x00', 12)
    # One record: the message, then the delimiter of the last record.
    cipher = AESGCM(cek).encrypt(nonce, plaintext + b'\x02', None)
    return salt + struct.pack('>I', 4096) + bytes([len(as_public)]) + as_public + cipher


def load_vapid(path):
    """The gateway's VAPID key, made on first use and kept at `path`."""
    if not os.path.exists(path):
        key = ec.generate_private_key(ec.SECP256R1())
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as f:
            f.write(pem)
    with open(path, 'rb') as f:
        return serialization.load_pem_private_key(f.read(), None)


def vapid_public(key):
    """What a browser passes as `applicationServerKey`."""
    return b64u(_public_bytes(key))


def vapid_header(endpoint, key, subject):
    origin = '{0.scheme}://{0.netloc}'.format(urllib.parse.urlsplit(endpoint))
    head = b64u(json.dumps({'typ': 'JWT', 'alg': 'ES256'}, separators=(',', ':')).encode())
    claims = b64u(json.dumps({'aud': origin, 'exp': int(time.time()) + 12 * 3600, 'sub': subject}, separators=(',', ':')).encode())
    r, s = decode_dss_signature(key.sign(f'{head}.{claims}'.encode(), ec.ECDSA(hashes.SHA256())))
    token = f'{head}.{claims}.{b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))}'
    return f'vapid t={token}, k={vapid_public(key)}'


def send(subscription, message, key, subject, ttl=86400):
    """Deliver `message` (a dict, sent as JSON) to one subscription. Returns the push service's
    HTTP status: 201 accepted; 404 or 410 means the subscription is gone."""
    body = encrypt(json.dumps(message).encode(), unb64u(subscription['keys']['p256dh']), unb64u(subscription['keys']['auth']))
    req = urllib.request.Request(subscription['endpoint'], body, method='POST', headers={
        'content-encoding': 'aes128gcm',
        'content-type': 'application/octet-stream',
        'ttl': str(ttl),
        'urgency': 'normal',
        'authorization': vapid_header(subscription['endpoint'], key, subject),
        'user-agent': 'cellula-lsp-gateway',
    })
    try:
        with urllib.request.urlopen(req, timeout=20) as res:
            return res.status
    except urllib.error.HTTPError as e:
        return e.code
