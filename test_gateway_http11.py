"""HTTP/1.1 keep-alive when GATEWAY_HTTP11 is set (gateway.py, Handler): two requests on one
connection, and a body too large closes it. Control: without it, HTTP/1.0 closes after each reply.
Run: python3 test_gateway_http11.py"""
import http.client, json, os, sys, tempfile, threading

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
open(os.path.join(tmp, 'op.token'), 'w').write('x')
os.environ.update(GATEWAY_STATE=os.path.join(tmp, 'tenants.json'), GATEWAY_BACKUPS=os.path.join(tmp, 'backups'),
                  LSP_OPERATOR_TOKEN_FILE=os.path.join(tmp, 'op.token'), GATEWAY_HTTP11='1', RENT_PER_MONTH='0')
sys.path.insert(0, HERE)
import gateway as g  # noqa: E402


def check(cond, what):
    print(('ok   ' if cond else 'FAIL ') + what, flush=True)
    if not cond:
        os._exit(1)


server = g.Server(('127.0.0.1', 0), g.Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
port = server.server_address[1]


def ask(conn, body=b'{}'):
    # Room is not rented here (RENT_PER_MONTH 0): a 404 that asks nothing of the LSP.
    conn.request('POST', '/lsp/rent', body=body, headers={'content-type': 'application/json'})
    r = conn.getresponse()
    data = r.read()
    return r, data


conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
r1, d1 = ask(conn)
sock = conn.sock
r2, d2 = ask(conn)
check(r1.status == 404 and json.loads(d1)['error'] == 'room is not rented here', 'the gateway answers')
check(r1.version == 11 and not r1.will_close, 'HTTP/1.1, the connection kept')
check(r2.status == 404 and conn.sock is sock, 'the second request on the same connection')

r3, d3 = ask(conn, b'x' * ((1 << 20) + 1))
check(json.loads(d3)['error'] == 'request too large' and r3.will_close, 'a body too large: refused, and the connection closed')

g.Handler.protocol_version = 'HTTP/1.0'
conn = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
r4, _ = ask(conn)
check(r4.version == 10 and r4.will_close, 'THE CONTROL: HTTP/1.0 closes after each reply')
server.shutdown()
print('all http/1.1 checks passed')
