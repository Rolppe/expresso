#!/usr/bin/env python3
"""Smoke test for pico_dev.py Link.until noise handling, enter_devsafe bridge reopen and the link probe before a run.
No device, no network, no adb; never runs pico_dev.py as a CLI."""
import os
import socket
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC_DIR = os.path.abspath(os.path.join(HERE, '..'))
sys.path.insert(0, SRC_DIR)
import pico_dev  # noqa: E402

LINK = pico_dev.Link
NOISE = b"OK hi\x04\x04>Received: 'sync'\r\n"
results = []


def check(name, ok, info=''):
    results.append(ok)
    print('%s %s %s' % ('PASS' if ok else 'FAIL', name, info))


class FakeSock:
    def __init__(self, chunks=(), on_send=None):
        self.chunks = list(chunks)
        self.sent = []
        self.on_send = on_send

    def recv(self, n):
        if self.chunks:
            return self.chunks.pop(0)
        raise socket.timeout()

    def sendall(self, data):
        self.sent.append(data)
        if self.on_send:
            self.on_send(self, data)

    def settimeout(self, seconds):
        pass

    def close(self):
        pass


def make_link(sock):
    link = object.__new__(LINK)
    link.s = sock
    return link


# (a)
link = make_link(FakeSock([NOISE]))
r = link.until(b'\x04>', 2)
check('a until drops noise', r.endswith(b'\x04>') and b'Received' not in r, repr(r))

# (b)
link = make_link(FakeSock([NOISE]))
r = link.exec('print(1)')
check('b exec with noise', r.strip() == 'hi', repr(r))

# (c)
link = make_link(FakeSock())
try:
    link.until(b'X', 0.5)
    check('c timeout', False, 'no exception')
except pico_dev.LinkTimeout as e:
    check('c timeout', e.buf == b'', repr(e.buf))


# (d)
def good_send(sock, data):
    if data == b'\x01':
        sock.chunks.append(b'raw REPL; CTRL-B to exit\r\n>')
    elif data == b'\x04':  # soft reset from raw REPL (enter_devsafe, V-4052)
        sock.chunks += [b'soft reboot\r\n', b'raw REPL; CTRL-B to exit\r\n>']  # until() drops bytes after its marker
    elif data.endswith(b'\x04'):
        sock.chunks.append(b'OK SAFE_OK\r\n\x04\x04>')


calls = []
link = make_link(FakeSock())


def fake_reopen():
    calls.append(1)
    link.s = FakeSock(on_send=good_send)


link.reopen = fake_reopen
ok_d = True
info = ''
try:
    link.enter_devsafe()
except SystemExit as e:
    ok_d = False
    info = 'SystemExit %s' % e
except Exception as e:  # noqa: BLE001
    ok_d = False
    info = repr(e)
ok_d = ok_d and len(calls) == 1

calls2 = []
link2 = make_link(FakeSock(on_send=lambda sock, data: sock.chunks.append(b'junk') if data == b'\x01' else None))
link2.reopen = lambda: calls2.append(1)
try:
    link2.enter_devsafe()
    ok_d = False
    info += ' nonempty: no exception'
except pico_dev.LinkTimeout:
    ok_d = ok_d and len(calls2) == 0
check('d devsafe reopen', ok_d, 'reopen=%d/%d %s' % (len(calls), len(calls2), info))


# (e) a mute link: nothing but the probe is sent; (f) a live link: the run starts after the probe
import contextlib  # noqa: E402
import io  # noqa: E402

real_link, real_until, real_capture = pico_dev.Link, pico_dev.Link.until, pico_dev.capture
pico_dev.Link.until = lambda self, marker, seconds: real_until(self, marker, min(seconds, 0.2))
pico_dev.capture = lambda *a, **k: b''
RUNS = [('cmd', 'kswp:20:4', 'kswp:20:4', 'kswp:20:4'), ('shot', '20', 'pvent', 'shot 20'), ('hold', '5', 'pvent', 'hold 5'),
        ('pcap', '20', 'pcap:20', 'pcap 20'), ('phold', '5', 'phold:5', 'phold 5')]
for name, arg, wire, run in RUNS:
    sock = FakeSock()
    pico_dev.Link = lambda: make_link(sock)
    err, code = io.StringIO(), None
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        try:
            getattr(pico_dev, name)(arg)
        except SystemExit as e:
            code = e.code
    check('e %s mute link' % name, code == 3 and sock.sent == [b'CMD linkcheck\r\n']
          and err.getvalue() == 'CMD_NOT_SENT %s\n' % run, '%s %r %r' % (code, sock.sent, err.getvalue()))
    sock = FakeSock(on_send=lambda k, d: k.chunks.append(b'CMD_UNKNOWN linkcheck\r\n') if b'linkcheck' in d else None)
    link = make_link(sock)
    link.start(wire, run)
    check('f %s live link' % name, sock.sent == [b'CMD linkcheck\r\n', ('CMD %s\r\n' % wire).encode()], repr(sock.sent))
# (g) TILAUS-H: the pump run starts only after a vent that ended ok; a failed vent never starts the pump
for reason in ('ok', 'vent_runaway'):
    def answer(k, d):
        if b'linkcheck' in d:
            k.chunks.append(b'CMD_UNKNOWN linkcheck\r\n')
        elif b'pvent' in d:
            k.chunks += [b'PVENT_END cycles=3 bar=0.10 r', b'eason=%s\r\n' % reason.encode()]
    sock = FakeSock(on_send=answer)
    pico_dev.Link = lambda: make_link(sock)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = pico_dev.shot('20')
    want = [b'CMD linkcheck\r\n', b'CMD pvent\r\n'] + ([b'CMD tshot:20\r\n'] if reason == 'ok' else [])
    check('g shot vent %s' % reason, sock.sent == want and code == (0 if reason == 'ok' else 1)
          and ('SHOT_ABORT' in out.getvalue()) == (reason != 'ok'), '%s %r' % (code, sock.sent))
pico_dev.Link, pico_dev.capture = real_link, real_capture
pico_dev.Link.until = real_until

n = sum(results)
if n == len(results):
    print('LINK_SMOKE OK %d/%d' % (n, n))
    sys.exit(0)
print('LINK_SMOKE FAIL %d/%d' % (n, len(results)))
sys.exit(1)
