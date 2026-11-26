"""The opening fee and the outside cap in dollars (gateway.py): with
OPENING_FEE_USD and OUTSIDE_MOST_USD set they follow the CKB price the exchanges agree on, within a
floor and a ceiling; with no fresh price they are OPENING_FEE_CKB and OUTSIDE_MOST_CKB; a fee owed
keeps the CKB it was owed in. Each with its control. The exchanges and the LSP are stand-ins.
Run: python3 test_gateway_usd_amounts.py"""
import json, os, subprocess, sys, tempfile, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'), OPENING_FEE_CKB='500', OPENING_FEE_USD='1.1',
                  OPENING_FEE_FLOOR_CKB='100', OPENING_FEE_CEILING_CKB='10000', OUTSIDE_MOST_CKB='200',
                  OUTSIDE_MOST_USD='5.5', OUTSIDE_MOST_FLOOR_CKB='200', OUTSIDE_MOST_CEILING_CKB='50000')
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

CKB = 10**8
NOW = 1_800_000_000


def at(usd, when=NOW):
    return {'usd': usd, 'at': when, 'from': {}}


def pure():
    # $1.10 at $0.000785 is 1,401.3 CKB: the fee rounds up to 1,402, the outside cap down.
    assert g.usd_in_shannons(1.1, 1, 10**6, True, at(0.000785), NOW) == 1402 * CKB
    assert g.usd_in_shannons(1.1, 1, 10**6, False, at(0.000785), NOW) == 1401 * CKB
    assert g.usd_in_shannons(1.1, 1500, 10**6, True, at(0.000785), NOW) == 1500 * CKB, 'the floor'
    assert g.usd_in_shannons(1.1, 1, 1000, True, at(0.000785), NOW) == 1000 * CKB, 'the ceiling'
    assert g.usd_in_shannons(1.1, 1, 10**6, True, None, NOW) is None, 'no price'
    assert g.usd_in_shannons(1.1, 1, 10**6, True, at(0.000785, NOW - g.SPEND_STALE - 1), NOW) is None, 'stale'
    assert g.usd_in_shannons(1.1, 1, 10**6, True, at(0.000785, NOW - g.SPEND_STALE), NOW) == 1402 * CKB, 'control: a week old still counts'
    assert g.usd_in_shannons(0, 1, 10**6, True, at(0.000785), NOW) is None, 'off at 0'
    # 1.1 / 0.011 is 100.00000000000001 in floats: still 100 CKB, not 101.
    assert 1.1 / 0.011 > 100
    assert g.usd_in_shannons(1.1, 1, 10**6, True, at(0.011), NOW) == 100 * CKB, 'float noise does not add a CKB'
    print('ok dollars become whole CKB, up or down, within floor and ceiling, none when stale or off')

    # The fee follows the price both ways and stays inside its bounds.
    g.spend_price = at(0.000785)
    assert g.opening_fee_now(NOW) == 1402 * CKB
    g.spend_price = at(0.00785)  # CKB ten times up: about 141 CKB, still $1.10
    assert g.opening_fee_now(NOW) == 141 * CKB, g.opening_fee_now(NOW)
    g.spend_price = at(0.0000785)  # ten times down: 14,013 CKB, held at the ceiling
    assert g.opening_fee_now(NOW) == 10000 * CKB
    g.spend_price = at(0.785)  # a wrong price, a thousand times up: held at the floor
    assert g.opening_fee_now(NOW) == 100 * CKB
    g.spend_price = None
    assert g.opening_fee_now(NOW) == 500 * CKB, 'no price: OPENING_FEE_CKB'
    g.spend_price = at(0.000785, NOW - g.SPEND_STALE - 1)
    assert g.opening_fee_now(NOW) == 500 * CKB, 'stale price: OPENING_FEE_CKB'
    # Control: with no dollar fee the fixed CKB fee holds whatever the price.
    g.OPENING_FEE_USD = 0
    g.spend_price = at(0.000785)
    assert g.opening_fee_now(NOW) == 500 * CKB and g.fee_on()
    g.OPENING_FEE, g.OPENING_FEE_USD = 0, 0
    assert not g.fee_on(), 'control: both off, no fee asked'
    g.OPENING_FEE, g.OPENING_FEE_USD = 500 * CKB, 1.1
    print('ok the fee is $1.10 of CKB at any price, 100 to 10,000 CKB, else 500 CKB; control holds')

    # The outside cap: $5.50 at $0.000785 is 7,006 CKB, down; 200 CKB without a price.
    g.spend_price = at(0.000785)
    assert g.outside_most_now(NOW) == 7006 * CKB, g.outside_most_now(NOW)
    g.spend_price = None
    assert g.outside_most_now(NOW) == 200 * CKB
    g.OUTSIDE_MOST_USD = 0
    g.spend_price = at(0.000785)
    assert g.outside_most_now(NOW) == 200 * CKB, 'control: off, OUTSIDE_MOST_CKB'
    g.OUTSIDE_MOST_USD = 5.5
    print('ok the outside cap is $5.50 of CKB, else 200 CKB; control holds')

    # A token priced in dollars needs no CKB price for a dollar fee: $1.10 is 1.10 RUSD.
    g.TOKENS['RUSD'] = {'usd': 1, 'decimals': 8}
    g.spend_price = None
    assert g.token_fee('RUSD') == 110_000_000, g.token_fee('RUSD')
    g.OPENING_FEE_USD = 0
    assert g.token_fee('RUSD') is None, 'control: a CKB fee in a token still needs a price'
    g.OPENING_FEE_USD = 1.1
    del g.TOKENS['RUSD']
    print('ok a dollar fee in a dollar token is priced without the CKB price; control holds')

    # A fee owed keeps the CKB it was owed in: a later price changes nothing for it.
    g.fees.clear()
    g.fees_save = lambda: None
    g.spend_price = at(0.000785, int(time.time()))
    t = 'ef' * 32
    g.fee_owed(t, wallet=None)
    assert g.fees[t]['fee'] == 1402 * CKB, g.fees[t]
    g.spend_price = at(0.00785, int(time.time()))
    g.fee_owed(t, wallet=None)
    assert g.fees[t]['fee'] == 1402 * CKB, 'owed once, at the price of its opening'
    u = '12' * 32
    g.fee_owed(u, wallet=None)
    assert g.fees[u]['fee'] == 141 * CKB, 'control: a new opening owes at the new price'
    print('ok a fee owed keeps its CKB; a new one is priced now')


PRICES = {'cg': 0.000785, 'bn': '0.000786'}


class Stand(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith('/cg'):
            return self.answer({'nervos-network': {'usd': PRICES['cg']}} if PRICES['cg'] else None)
        if self.path.startswith('/bn'):
            return self.answer({'price': PRICES['bn']} if PRICES['bn'] else None)
        self.answer(None)

    def do_POST(self):
        self.rfile.read(int(self.headers.get('content-length') or 0))
        self.answer({'jsonrpc': '2.0', 'id': 1, 'result': {}})

    def answer(self, data):
        raw = json.dumps(data).encode()
        self.send_response(200 if data is not None else 502)
        self.send_header('content-type', 'application/json')
        self.send_header('content-length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass


def served():
    """The gateway as it runs: /lsp/capacity says the fee and the outside cap at the kept price, and
    moves with it; SPEND_USD off does not stop the price being read."""
    stand = HTTPServer(('127.0.0.1', 0), Stand)
    threading.Thread(target=stand.serve_forever, daemon=True).start()
    fake = f'http://127.0.0.1:{stand.server_port}'

    def run(state_dir, port, **env):
        e = dict(os.environ, GATEWAY_STATE=os.path.join(state_dir, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(state_dir, 'backups'),
                 GATEWAY_PORT=str(port), LSP_RPC=fake, CKB_RPC=fake, HUB_RPC=fake, LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'),
                 PRICE_URL_COINGECKO=fake + '/cg', PRICE_URL_BINANCE=fake + '/bn', SPEND_PRICE_SECONDS='1', SPEND_USD='0', **env)
        return subprocess.Popen([sys.executable, os.path.join(HERE, 'gateway.py')], env=e, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def said(port, until):
        c = None
        for _ in range(100):
            try:
                c = json.load(urllib.request.urlopen(f'http://127.0.0.1:{port}/lsp/capacity', timeout=5))
                if until(c):
                    return c
            except Exception:
                pass
            time.sleep(0.2)
        return c

    with tempfile.TemporaryDirectory() as d:
        port = 18661
        gw = run(d, port)
        try:
            # $1.10 at the higher price, 0.000786: 1,399.5, up to 1,400; $5.50: 6,997.4, down to 6,997.
            c = said(port, lambda c: c.get('opening_fee') == 1400 * CKB)
            assert c['opening_fee'] == 1400 * CKB and c['outside_most'] == 6997 * CKB and c['opening_fee_usd'] == 1.1, c
            assert 'spend_max' not in c, 'SPEND_USD stays off'
            print('ok /lsp/capacity says 1,400 CKB fee and 6,997 CKB outside cap at $0.000786')
            PRICES.update(cg=0.00157, bn='0.00157')  # CKB doubles
            c = said(port, lambda c: c.get('opening_fee') == 701 * CKB)
            assert c['opening_fee'] == 701 * CKB and c['outside_most'] == 3503 * CKB, c
            print('ok the price doubles: the fee is 701 CKB and the cap 3,503 CKB, the same dollars')
        finally:
            gw.terminate()
            gw.wait(5)
    # Control: no dollar settings, the fixed CKB values whatever the exchanges say.
    with tempfile.TemporaryDirectory() as d:
        port = 18662
        gw = run(d, port, OPENING_FEE_USD='0', OUTSIDE_MOST_USD='0')
        try:
            c = said(port, lambda c: 'opening_fee' in c)
            assert c['opening_fee'] == 500 * CKB and c['outside_most'] == 200 * CKB and 'opening_fee_usd' not in c, c
            print('ok control: without dollar settings, 500 CKB and 200 CKB')
        finally:
            gw.terminate()
            gw.wait(5)
    stand.shutdown()


if __name__ == '__main__':
    pure()
    served()
