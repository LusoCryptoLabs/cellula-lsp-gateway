"""webpush.encrypt against the worked example of RFC 8291, section 5: the same keys, secret and
salt must give byte for byte the same message. Run: python3 test_webpush.py"""
import os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import webpush

PLAINTEXT = b'When I grow up, I want to be a watermelon'
AS_PRIVATE = 'yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw'
UA_PUBLIC = 'BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4'
UA_PRIVATE = 'q1dXpw3UpT5VOmu_cf_v6ih07Aems3njxI-JWgLcM94'
AUTH = 'BTBZMqHH6r4Tts7J_aSIgg'
SALT = 'DGv6ra1nlYgDCS1FRnbzlw'
EXPECTED = ('DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_'
            'yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN')


def private_key(text):
    return ec.derive_private_key(int.from_bytes(webpush.unb64u(text), 'big'), ec.SECP256R1())


def test_rfc8291_example():
    body = webpush.encrypt(PLAINTEXT, webpush.unb64u(UA_PUBLIC), webpush.unb64u(AUTH), webpush.unb64u(SALT), private_key(AS_PRIVATE))
    assert webpush.b64u(body) == EXPECTED, webpush.b64u(body)


def test_the_browser_can_read_it():
    # The receiving side of RFC 8291, done by hand: a fresh message decrypts with the UA's key.
    ua = private_key(UA_PRIVATE)
    body = webpush.encrypt(b'a payment waits', webpush.unb64u(UA_PUBLIC), webpush.unb64u(AUTH))
    salt, as_public, cipher = body[:16], body[21:86], body[86:]
    shared = ua.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public))
    ikm = webpush._expand(webpush._hmac(webpush.unb64u(AUTH), shared), b'WebPush: info\x00' + webpush.unb64u(UA_PUBLIC) + as_public, 32)
    prk = webpush._hmac(salt, ikm)
    plain = AESGCM(webpush._expand(prk, b'Content-Encoding: aes128gcm\x00', 16)).decrypt(webpush._expand(prk, b'Content-Encoding: nonce\x00', 12), cipher, None)
    assert plain == b'a payment waits\x02'


def test_vapid_header_shape(tmp=None):
    path = os.path.join(os.environ.get('TMPDIR', '/tmp'), f'vapid-test-{os.getpid()}.pem')
    try:
        key = webpush.load_vapid(path)
        header = webpush.vapid_header('https://fcm.googleapis.com/fcm/send/abc', key, 'https://testnet.cellula.id')
        assert header.startswith('vapid t=') and f', k={webpush.vapid_public(key)}' in header
        assert len(webpush.unb64u(webpush.vapid_public(key))) == 65
        assert webpush.load_vapid(path).private_numbers() == key.private_numbers()
    finally:
        os.path.exists(path) and os.remove(path)


if __name__ == '__main__':
    for name, fn in list(globals().items()):
        if name.startswith('test_'):
            fn()
            print('ok', name)
