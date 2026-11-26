"""The spend cap in dollars (gateway.py): /lsp/capacity says `spend_max`, about
SPEND_USD of CKB at the price two exchanges agree on, down to a hundred CKB and within bounds; one
exchange alone, prices that disagree or a stale price change nothing. The exchanges are stand-ins.
Run: python3 test_gateway_spend_cap.py"""
import json, os, subprocess, sys, tempfile, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'), SPEND_USD='25')
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402

CKB = 10**8
NOW = 1_800_000_000


def kept(**said):
    return g.spend_price_from(said, NOW)


def pure():
    # Both exchanges, within 3%: the higher price is kept, so the smaller cap.
    k = kept(coingecko=0.00138, binance=0.00142)
    assert k and k['usd'] == 0.00142 and k['at'] == NOW, k
    assert kept(coingecko=0.00138, binance=0.0015) is None, 'prices 8.7% apart change nothing'
    assert kept(coingecko=0.00138) is None, 'one exchange alone changes nothing'
    assert kept() is None
    print('ok a price is kept only when both exchanges say it, within 3%')

    # $25 at $0.001382 is 18,089 CKB: 18,000, down to a hundred.
    at = {'usd': 0.001382, 'at': NOW}
    assert g.spend_max(at, NOW) == 18000 * CKB, g.spend_max(at, NOW)
    assert g.spend_max({'usd': 0.00139, 'at': NOW}, NOW) == 17900 * CKB, 'down, never up: 17,985 is 17,900'
    assert g.spend_max({'usd': 0.0001, 'at': NOW}, NOW) == 100000 * CKB, 'a price far down stops at the ceiling'
    assert g.spend_max({'usd': 0.1, 'at': NOW}, NOW) == 1000 * CKB, 'a price far up stops at the floor'
    assert g.spend_max(at, NOW + 7 * 86400) == 18000 * CKB, 'control: a week old still says it'
    assert g.spend_max(at, NOW + 7 * 86400 + 1) is None, 'older than a week says nothing'
    assert g.spend_max(None, NOW) is None
    g.SPEND_USD = 0
    assert g.spend_max(at, NOW) is None, 'off when SPEND_USD is 0'
    g.SPEND_USD = 25
    print('ok the cap is $25 of CKB, down to a hundred, within 1,000 and 100,000, none when stale or off')


PRICES = {'cg': 0.00139, 'bn': '0.001385'}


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
    stand = HTTPServer(('127.0.0.1', 0), Stand)
    threading.Thread(target=stand.serve_forever, daemon=True).start()
    fake = f'http://127.0.0.1:{stand.server_port}'

    def run(state_dir, port, **env):
        e = dict(os.environ, GATEWAY_STATE=os.path.join(state_dir, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(state_dir, 'backups'),
                 GATEWAY_PORT=str(port), LSP_RPC=fake, CKB_RPC=fake, HUB_RPC=fake, LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'),
                 PRICE_URL_COINGECKO=fake + '/cg', PRICE_URL_BINANCE=fake + '/bn', SPEND_PRICE_SECONDS='1', **env)
        return subprocess.Popen([sys.executable, os.path.join(HERE, 'gateway.py')], env=e, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def said(port, want_key=True):
        for _ in range(100):
            try:
                c = json.load(urllib.request.urlopen(f'http://127.0.0.1:{port}/lsp/capacity', timeout=5))
                if not want_key or 'spend_max' in c:
                    return c
            except Exception:
                pass
            time.sleep(0.2)
        return c

    with tempfile.TemporaryDirectory() as d:
        port = 18651
        gw = run(d, port)
        try:
            c = said(port)
            assert c.get('spend_max') == 17900 * CKB and c['ckb_usd'] == 0.00139 and c['spend_usd'] == 25, c
            print('ok /lsp/capacity says spend_max: 17,900 CKB at the higher of 0.00139 and 0.001385')
            # The exchanges move apart: the cap stays where it was.
            PRICES['bn'] = '0.0012'
            time.sleep(2.5)
            c = said(port)
            assert c['spend_max'] == 17900 * CKB and c['ckb_usd'] == 0.00139, c
            print('ok prices that disagree leave the cap as it was')
        finally:
            gw.terminate()
            gw.wait(5)
        # A restart with both exchanges down starts from the price it kept.
        PRICES.update(cg=None, bn=None)
        gw = run(d, port)
        try:
            c = said(port)
            assert c.get('spend_max') == 17900 * CKB, c
            print('ok a restart with the exchanges down still says the kept cap')
        finally:
            gw.terminate()
            gw.wait(5)
    # Control: SPEND_USD 0 says no spend_max at all, the exchanges answering.
    PRICES.update(cg=0.00139, bn='0.001385')
    with tempfile.TemporaryDirectory() as d:
        port = 18652
        gw = run(d, port, SPEND_USD='0')
        try:
            c = said(port, want_key=False)
            time.sleep(2.5)
            c = said(port, want_key=False)
            assert 'spend_max' not in c and 'channels_left' in c, c
            print('ok control: off, /lsp/capacity says no spend_max')
        finally:
            gw.terminate()
            gw.wait(5)
    stand.shutdown()


if __name__ == '__main__':
    pure()
    served()
