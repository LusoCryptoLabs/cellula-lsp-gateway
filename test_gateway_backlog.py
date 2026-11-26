"""The gateway's listen backlog (gateway.py, Server): 256, not Python's 5, so a burst of tenants
connecting at one instant is queued, not refused (a 100-tenant ring; measured:
200 at once through a tunnel lost 22 to 27% to the gateway and none to a server with a
backlog of 511). Reads the class out of gateway.py and records what it passes to listen(), with the
stock server as the control. Run: python3 test_gateway_backlog.py"""
import ast, os, socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
tree = ast.parse(open(os.path.join(HERE, 'gateway.py'), encoding='utf-8').read())
keep = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'Server']
ns = {'ThreadingHTTPServer': ThreadingHTTPServer}
exec(compile(ast.Module(body=keep, type_ignores=[]), 'gateway.py', 'exec'), ns)
Server = ns['Server']


def backlog(cls):
    srv = cls(('127.0.0.1', 0), BaseHTTPRequestHandler, bind_and_activate=False)
    seen = []
    real = srv.socket
    class Recording:
        def __getattr__(self, name):
            return getattr(real, name)
        def listen(self, n):
            seen.append(n)
            return real.listen(n)
    srv.socket = Recording()
    try:
        srv.server_bind()
        srv.server_activate()
    finally:
        real.close()
    return seen[0]


assert backlog(Server) == 256, backlog(Server)
# Control: the stock server listens with 5.
assert backlog(ThreadingHTTPServer) == 5, backlog(ThreadingHTTPServer)
# And the gateway serves with it.
assert "Server(('127.0.0.1', PORT), Handler).serve_forever()" in open(os.path.join(HERE, 'gateway.py'), encoding='utf-8').read()
print('ok')
