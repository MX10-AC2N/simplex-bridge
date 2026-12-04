#!/usr/bin/env python3
"""F-17 regression — runs the REAL healthcheck.py against a stub `websockets`.

Proves:
  * the client is opened with a frame limit above websockets 17.x's 1 MiB
    default, so a large /_contacts answer is not read as "daemon dead";
  * the invariant-14 call shape (`open_timeout`) is kept;
  * a ConnectionClosed from the daemon makes the check fail (exit 1) and the
    cause is printed for the health log;
  * the TCP-only fallback still reports healthy but warns on stderr, so a
    broken client install no longer hides silently.
"""
import asyncio
import contextlib
import io
import os
import runpy
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
HC = os.path.join(HERE, '..', 'healthcheck.py')
FAILS = []


def ck(desc, cond, detail=''):
    print(('  ✓ ' if cond else '  ✗ ') + desc + ('' if cond else f'  [{detail}]'))
    if not cond:
        FAILS.append(desc)


class ConnectionClosed(Exception):
    pass


def run(connect, tcp_ok=True, importable=True):
    seen = {}

    def fake_connect(url, **kw):
        seen.update(kw)
        return connect()

    mod = types.ModuleType('websockets')
    mod.connect = fake_connect
    saved = sys.modules.get('websockets')
    if importable:
        sys.modules['websockets'] = mod
    else:
        sys.modules['websockets'] = None  # makes `import websockets` raise
    err = io.StringIO()
    code = 0
    import socket
    real_socket = socket.socket

    class FakeSock:
        def __init__(self, *a):
            pass

        def settimeout(self, t):
            pass

        def connect(self, addr):
            if not tcp_ok:
                raise OSError('refused')

        def close(self):
            pass

    # asyncio itself needs real sockets, so only fake them for the TCP fallback.
    if not importable:
        socket.socket = FakeSock
    try:
        with contextlib.redirect_stderr(err):
            runpy.run_path(HC, run_name='__main__')
    except SystemExit as e:
        code = e.code
    finally:
        socket.socket = real_socket
        if saved is None:
            sys.modules.pop('websockets', None)
        else:
            sys.modules['websockets'] = saved
    return code, err.getvalue(), seen


class GoodWS:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def send(self, data):
        pass

    async def recv(self):
        return '{"resp":{}}'


class ClosedWS(GoodWS):
    async def recv(self):
        raise ConnectionClosed('closed before reply')


print('--- healthy daemon ---')
code, err, seen = run(GoodWS)
ck('exit 0 when the daemon answers', code == 0, code)
ck('frame limit raised above the 1 MiB default',
   seen.get('max_size', 0) > 1024 * 1024, seen)
ck('open_timeout still passed (invariant 14)', seen.get('open_timeout') == 5, seen)

print('--- ConnectionClosed ---')
code, err, _ = run(ClosedWS)
ck('exit 1 on ConnectionClosed', code == 1, code)
ck('cause reported on stderr', 'ConnectionClosed' in err, err)

print('--- websockets not importable ---')
code, err, _ = run(GoodWS, importable=False)
ck('TCP fallback still healthy', code == 0, code)
ck('fallback is announced, not silent', 'TCP-only' in err, err)
code, _, _ = run(GoodWS, importable=False, tcp_ok=False)
ck('TCP fallback unhealthy when nothing listens', code == 1, code)

print(f'\n=== RESULT: {len(FAILS)} failed ===')
sys.exit(1 if FAILS else 0)
