#!/usr/bin/env python3
"""eXpresso Pico development tool — runs without anyone at the machine.

Default link (PICO_LINK=zero, ZERO-USB 1.10.2026): the Pico is on the Zero's USB, and ser2net there
serves it as raw TCP 192.0.2.10:2217 → the Pico's USB serial device. No adb, app or
charger is involved. PICO_LINK=phone is the old chain: adb forward tcp:2217 → OnePlus
(192.0.2.11:5555) → PicoBridgeService → USB-CDC → Pico. Every REPL operation starts with
devsafe: Ctrl-C (firmware's finally drives relays off), then devsafe.enter() reads the relay pins
back and must report [0, 0, 0] before anything else runs. The 8 s hardware watchdog is fed
throughout; a tool that dies leaves a Pico that resets itself.

Usage:
  pico_dev.py safe                      relays off + read-back, then machine.reset()
  pico_dev.py cmd <command> [seconds]   send "CMD <command>" to the running firmware (no interrupt)
                                        and print serial output for <seconds> (default 3)
  pico_dev.py shot <seconds> [out.log]  CMD pvent (TILAUS-H purku, keskeyttaa jos ei ok), sitten tshot:<seconds>,
                                        capture PI/TS lines until TS_END
                                        (shot/hold: out.log ei saa olla olemassa, LOG_EXISTS)
  pico_dev.py hold <s> [out.log]        CMD pvent (TILAUS-H purku, keskeyttaa jos ei ok), sitten tshot:40 ja
                                        tshot:stop <s> s EU_HOLDin jalkeen: pelkka esiuutto, ei uuttoa
  pico_dev.py pcap <ms>[:<bar>[:<phase_us>]] [out.log]  CMD pcap:<ms>[:<bar>[:<phase_us>]], capture
                                        PCAP lines until PCAP_END
  pico_dev.py psweep <ms>:<bar>[:<n>[:<mult>]] [out.log]  CMD psweep:<ms>:<bar>[:<n>[:<mult>]],
                                        capture PSWEEP/PCAP lines until PSWEEP_END
  pico_dev.py plen <bar>[:<reps>] [out.log]  CMD plen:..., capture PLEN lines until PLEN_END:
                                        gap-length sweep, tests for half-cycle quantisation
  pico_dev.py pgap <bar>[:<n>[:<spacing_ms>]] [out.log]  CMD pgap:..., capture PGAP lines until
                                        PGAP_END: several 20 ms gaps, alignment searched in-run
  pico_dev.py pstep <bar>[:<hold_ms>[:<tail_ms>]] [out.log]  CMD pstep:..., capture PSTEP lines
                                        until PSTEP_END: one skipped mains cycle at target pressure
  pico_dev.py phold <s> [out.log]       CMD phold:<s>, capture PHOLD lines until PHOLD_END
  pico_dev.py vkello <bar> [out.log]    CMD vkello:<bar> (0 = rise ends at plateau only), capture VKELLO lines until VKELLO_END
  pico_dev.py vsweep <reps|h1-h3> [out.log]   CMD vsweep:<reps 1-5> (h<reps>: sparse strokes at hold pressure, hsweep.py): vent, rise to plateau, lock the mains clock, then
                                        single 10 ms gaps at 0..19 ms from the clock edge + sham + 20 ms,
                                        reps times; VSWEEP/VKELLO lines until VSWEEP_END
  pico_dev.py klamp <s> [out.log]       CMD klamp:<s 10-120>: throttle warm-up — continuous pump to the
                                        plateau, hold that pressure until the pump is unlimited
                                        (duty_avg >= 0.95 for 3 s); KLAMP lines until KLAMP_END
  pico_dev.py capture <seconds> [out]   print/save serial output (no interrupt)
  pico_dev.py watch <wait_s> [out]      passive: send nothing, start recording at the first PI/PB/TS/EU_START/EB_ line the
                                        firmware prints (brew switch change) and stop at PB_END/TS_END/BREW_COMPLETE (max 600 s); NO_TRIGGER after wait_s (V-4053);
                                        wait_s 0 = wait without limit
  pico_dev.py verify <MANIFEST.json>    SHA-256 of every file on the Pico vs. the manifest
  pico_dev.py watchdog-test             Ctrl-C and stop feeding: the Pico must reset itself (≤ 8 s)
  pico_dev.py flash <MANIFEST.json>     write the manifest's files from its folder over the serial link:
                                        devsafe, changed files to <name>.new and SHA-256 checked, then
                                        renamed, full verify, reset (VERIFIED n/n, FLASH_OK/FLASH_FAIL)
                                        needs brew=0 pend=0 in the last DIAG_HB of the DIAGNET log
                                        (PICO_DIAG_HOST = ssh host of the collector, unset = this machine);
                                        --force passes a missing or old DIAG_HB, never a running shot
  pico_dev.py mpy <MANIFEST.json> <out>  precompile the manifest's .py files (not boot.py, main.py) with
                                        mpy-cross (MPY_CROSS or mpy-cross on PATH, must emit mpy v6) into
                                        <out>, copy the rest, write <out>/MANIFEST.json; flash of that
                                        manifest removes every /X.py that a /X.mpy entry replaces
                                        (a .py wins the import over a .mpy, V-4052)
  pico_dev.py manifest <MANIFEST.json>  rewrite the manifest from the files beside it; entries without a
                                        local file (secrets.py) are kept as they are, local_config.py is
                                        left out (flash writes it when it exists)
  pico_dev.py restore <set> [seconds]   phone link only: flash a set from the phone backup, wait for
                                        RESTORE_OK/FAIL (default 420 s: 20260928-kuri1 ran past 300 s)
  pico_dev.py charger on|off            phone link only: switch the hub's charger (Shelly via HA)

With PICO_LINK=phone and PICO_CHARGER_CYCLE=1 every operation except `charger` runs with the charger off and powers it again
when done if PICO_CHARGER_CYCLE=1 (CHARGER_CYCLE, off by default; needs Home Assistant). The Zero link has no charger to cycle.

Lock: one run at a time per machine, flock on PICO_DEV_LOCK (default /tmp/pico_dev.lock); a second run
exits 1 with "PICO_BUSY pid=.. op=.. since=..". SIGTERM/SIGHUP run the charger restore (exit 128+signum).
Exception: restore installs no signal handler (the app's flasher keeps writing; charger on by hand afterwards).
The lock is per machine (shared by all users there, file mode 0666, V-3700): runs on the Mac and on
palvelin do not see each other.

Source of truth: pico_dev.py in this repository.
"""
import base64
import datetime
import fcntl
import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time

import localenv  # noqa: F401  local.env -> os.environ (README: Local configuration)

# Mac: /opt/homebrew/bin/adb; palvelin: ~/.local/share/platform-tools/adb (PICO_ADB overrides)
# palvelin: /usr/bin/adb from PATH when neither exists
ADB = os.environ.get('PICO_ADB') or next(
    (a for a in ('/opt/homebrew/bin/adb', os.path.expanduser('~/.local/share/platform-tools/adb'))
     if os.path.exists(a)), None) or shutil.which('adb') or 'adb'
LINK = os.environ.get('PICO_LINK', 'zero')
ZERO = os.environ.get('PICO_ZERO', '192.0.2.10')  # example address (RFC 5737): set your own
PHONE = os.environ.get('PICO_PHONE', '192.0.2.11:5555')  # example address (RFC 5737): set your own
PORT = 2217
APP = 'com.example.silvia_pico_ui'

# Phone link only. With the hub's PD charger powered the phone can drop the USB2 hub and the Pico,
# so every USB operation can cut the charger through a Shelly (Home Assistant, ../ha/ha.sh) first and
# power it again when done. Off by default: needs that Home Assistant setup. PICO_CHARGER_CYCLE=1 enables.
CHARGER_CYCLE = os.environ.get('PICO_CHARGER_CYCLE', '0') == '1'
CHARGER_ENTITY = os.environ.get('PICO_CHARGER_ENTITY', 'switch.shellyplus1pm_example')
HA_SH = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'ha', 'ha.sh')
PICO_VID = '2e8a'
LOCK_PATH = os.environ.get('PICO_DEV_LOCK', '/tmp/pico_dev.lock')


def adb(*args, check=True):
    # errors='replace': logcat carries non-UTF-8 bytes, and a decode crash mid-restore turned the
    # charger back on while the flasher was still writing (23.9.2026)
    return subprocess.run([ADB, '-s', PHONE] + list(args), capture_output=True, text=True,
                          errors='replace', check=check)


def charger(on):
    r = subprocess.run([HA_SH, 'palvelu', 'switch.turn_on' if on else 'switch.turn_off',
                        json.dumps({'entity_id': CHARGER_ENTITY})], capture_output=True, text=True)
    ok = r.returncode == 0
    print('CHARGER %s%s' % ('on' if on else 'off', '' if ok else ' FAILED: ' + (r.stderr or r.stdout).strip()[-200:]))
    return ok


def pico_on_usb():
    r = adb('shell', 'cat /sys/bus/usb/devices/*/idVendor', check=False)
    return PICO_VID in r.stdout.split()


class ChargerOff:
    """Charger off and the Pico enumerated for the block; charger back on afterwards, also on error."""

    def __enter__(self):
        if not CHARGER_CYCLE or LINK == 'zero':
            return self
        subprocess.run([ADB, 'connect', PHONE], capture_output=True)
        # otg_switch drops to 0 on boot and after idling; adbd runs as root on this build
        adb('shell', 'grep -q 1 /sys/class/power_supply/usb/otg_switch || '
                     'echo 1 > /sys/class/power_supply/usb/otg_switch', check=False)
        charger(False)
        end = time.time() + 30
        while not pico_on_usb():
            if time.time() > end:
                print('PICO_NOT_ON_USB after charger off (30 s)')
                break
            time.sleep(1)
        return self

    def __exit__(self, *exc):
        if CHARGER_CYCLE and LINK != 'zero':
            charger(True)
        return False


def acquire_lock(op):
    """One pico_dev.py run at a time (28.9.2026: two captures overlapped). Held until the process dies.

    The lock is shared by every user on the machine (mikko and claude, V-3700): the file is created
    world-writable (0666, umask bypassed by fchmod), and an existing file is opened without O_CREAT,
    because /tmp is sticky and protected_regular refuses O_CREAT on another user's file."""
    try:
        fd = os.open(LOCK_PATH, os.O_RDWR)
    except FileNotFoundError:
        fd = os.open(LOCK_PATH, os.O_RDWR | os.O_CREAT, 0o666)
    except PermissionError:
        st = os.stat(LOCK_PATH)
        sys.exit('PICO_LOCK_PERM %s: omistaja uid=%d tila=%o; aja kerran omistajana: chmod 666 %s'
                 % (LOCK_PATH, st.st_uid, st.st_mode & 0o777, LOCK_PATH))
    if os.fstat(fd).st_uid == os.geteuid():
        os.fchmod(fd, 0o666)  # also repairs an old 0600 lock left by an earlier version
    f = os.fdopen(fd, 'r+')
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.seek(0)
        sys.exit('PICO_BUSY %s: toinen pico_dev.py-ajo on kesken; odota tai lopeta se' % f.read().strip())
    f.seek(0)
    f.truncate()
    f.write('pid=%d op=%s since=%s' % (os.getpid(), op, time.strftime('%Y-%m-%d %H:%M:%S')))
    f.flush()
    return f


def install_signal_exit():
    """SIGTERM/SIGHUP -> SystemExit, so __exit__ (charger back on) and finally blocks run (27.9.2026)."""
    def handler(signum, frame):
        sys.exit(128 + signum)
    signal.signal(signal.SIGTERM, handler)
    signal.signal(signal.SIGHUP, handler)


def ensure_bridge():
    # Only start the app bridge and the forward. Do not open probe connections: the bridge serves one
    # client, and a probe closing right after the real client connects restores the old USB listener
    # over the new one, so the real client receives nothing (seen 17.9.2026).
    if LINK == 'zero':
        return
    subprocess.run([ADB, 'connect', PHONE], capture_output=True)
    adb('shell', 'input', 'keyevent', 'KEYCODE_WAKEUP', check=False)
    adb('shell', 'am', 'start', '-n', APP + '/.MainActivity', '--ez', 'espressopico_start_bridge', 'true',
        check=False)
    if on_phone():
        # palvelin runs on the phone itself: the bridge listens on this 127.0.0.1, and an adb
        # forward would take the port first, so the bridge could not bind it (25.9.2026)
        adb('forward', '--remove', 'tcp:%d' % PORT, check=False)
    else:
        adb('forward', 'tcp:%d' % PORT, 'tcp:%d' % PORT, check=False)
    time.sleep(2)


def on_phone():
    # Binding succeeds only to an address of this host
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.bind((PHONE.split(':')[0], 0))
        return True
    except OSError:
        return False
    finally:
        s.close()


class LinkTimeout(RuntimeError):
    def __init__(self, msg, buf=b''):
        RuntimeError.__init__(self, msg)
        self.buf = buf


def wake_port():
    # Direct ssh to the Zero; a machine whose key may not open the port goes through PICO_DIAG_HOST.
    ssh = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5']
    wake = 'timeout 8 python3 -c "import serial; serial.Serial(\'/dev/hubi0\', 115200).close()"'
    routes = [ssh + ['zero', wake]]
    if os.environ.get('PICO_DIAG_HOST'):
        routes.append(ssh + [os.environ['PICO_DIAG_HOST'], 'ssh -o BatchMode=yes zero ' + shlex.quote(wake)])
    for route in routes:
        try:
            if subprocess.run(route, capture_output=True, timeout=15).returncode == 0:
                return
        except (subprocess.TimeoutExpired, OSError):
            pass


class Link:
    def __init__(self):
        ensure_bridge()
        self._connect()
        hello = self.drain(0.8)
        if LINK != 'zero' and b'ERR usb closed' in hello:
            # USB re-enumerated (Pico reset): restart the app so it reopens the port
            # Sama uusinta kuin ensimmaisessa yhteydessa: tassa ilman sita laturisyklin jalkeinen komento kaatui
            # 'Connection refused' (26.9.2026: pit:6, 4 x shot/cmd, ennen sita 25.9.2026 b-ajo)
            self.reopen()

    def reopen(self):
        self.s.close()
        if LINK != 'zero':
            adb('shell', 'am', 'force-stop', APP, check=False)
            time.sleep(2)
            ensure_bridge()
        self._connect()
        self.drain(0.8)

    def _connect(self):
        host = ZERO if LINK == 'zero' else '127.0.0.1'
        if LINK == 'zero':
            # After every Pico re-enumeration the ser2net raw port passed nothing either way until
            # /dev/hubi0 was opened once directly on the Zero (seen three times 5.10.2026, after
            # flash resets). An open and close there is enough; failure here is not fatal.
            wake_port()
        for attempt in range(10):
            try:
                self.s = socket.create_connection((host, PORT), timeout=5)
                break
            except OSError:
                time.sleep(1.5)
        else:
            sys.exit('bridge not reachable on %s:%d' % (host, PORT))
        self.s.settimeout(0.3)

    def drain(self, seconds):
        buf = b''
        end = time.time() + seconds
        while time.time() < end:
            try:
                d = self.s.recv(65536)
                if d:
                    buf += d
                    end = max(end, time.time() + 0.2)
            except socket.timeout:
                pass
        return buf

    def until(self, marker, seconds):
        buf = b''
        end = time.time() + seconds
        while time.time() < end:
            try:
                d = self.s.recv(65536)
                if d:
                    buf += d
                    # Noise after the marker (e.g. the BLE app's "Received: 'sync'") must not defeat the
                    # match; drop it (23.9.2026, verify crashed twice)
                    if marker in buf:
                        return buf[:buf.index(marker) + len(marker)]
            except socket.timeout:
                pass
        raise LinkTimeout('timeout waiting for %r, tail %r' % (marker, buf[-200:]), buf)

    def send(self, data):
        self.s.sendall(data)

    def start(self, command, run):
        """Send a command that may run the pump, after proof that the link carries both ways: the firmware answers
        an unknown command and does nothing else. The first connection after a flash can be mute (30.12.2026).
        run = the run as the card names it ('shot 20'); kortin_lupa.py (expresso-dev) reads the CMD_NOT_SENT line:
        a run that was never sent does not use up its permit."""
        self.send(b'CMD linkcheck\r\n')
        try:
            self.until(b'CMD_UNKNOWN linkcheck', 5)
        except LinkTimeout:
            print('CMD_NOT_SENT %s' % run, file=sys.stderr)
            sys.exit(3)
        self.send(('CMD %s\r\n' % command).encode())

    # ---- raw REPL (after devsafe) ----
    def enter_devsafe(self):
        def enter_raw():
            self.send(b'\r\x03\x03')
            out = self.drain(1.0)
            self.send(b'\x02')
            self.drain(0.3)
            # Kasa voi olla niin täynnä, ettei raw REPL:n koodin käännös (2560 tavua) mahdu (19.12.2026, MEM_FREE-vaihe
            # kaatui MemoryErroriin): kerää roskat ensin tavallisessa REPL:ssä, jonka rivikäännös on pieni.
            # b3ca3f3 ei riittänyt (laitekokeilu 19.12.2026): kaatunut main.py on ajettu __main__-nimiavaruudessa, joten sen
            # tuonnit (functions, classes ...) pysyvät elossa ja gc.collect() ei vapauta niitä. Pudota ne ja ladatut moduulit
            # yhdellä rivillä (lyhyt käännös) ennen keräystä.
            self.send(b"import gc,sys;[globals().pop(k) for k in list(globals()) if k[:2]!='__' and k not in ('gc','sys')];"
                      b"[sys.modules.pop(k) for k in list(sys.modules) if k not in ('gc','sys','devsafe','machine','utime','time','micropython','builtins')];"
                      b"gc.collect()\r\n")
            self.drain(0.5)
            self.send(b'\x01')
            self.until(b'raw REPL; CTRL-B to exit\r\n>', 5)
            # Pehmeä reset raw REPL:stä (Ctrl-D tyhjällä): VM ja kasa alustetaan puhtaaksi, eikä main.py käynnisty, kun
            # reset tehdään raw-tilasta (MicroPython rp2 ajaa main.py:n vain tavallisen REPL-tilan jälkeen). Kasa-ansa
            # V-4052: 19.12.2026 reset+flash-kortti kaatui silti MemoryErroriin, koska bootin main täytti kasan ennen Ctrl-C:tä.
            # Laitekokeilua ei ole vielä tehty.
            self.send(b'\x04')
            self.until(b'soft reboot\r\n', 5)
            self.until(b'raw REPL; CTRL-B to exit\r\n>', 8)
            return out

        try:
            out = enter_raw()
        except LinkTimeout as e:
            if e.buf:
                raise
            # Silent bridge (tail b'') crashed the run without reopening it (23.9.2026)
            print('LINK_REOPEN raw REPL silent, reopening bridge')
            self.reopen()
            out = enter_raw()
        # Bootissa kaatunut main jättää kasan täyteen (V-4052: MemoryError 2560 tavun koodin käännöksessä):
        # pudota ladatut moduulit ja kerää roskat ennen ensimmäistä exec-kutsua. Ei GPIO-kosketusta.
        self.send(b"import gc,sys\nfor k in list(sys.modules):\n if k not in ('gc','sys','devsafe','machine','utime','time','micropython'): del sys.modules[k]\ngc.collect()\nprint('MEM_FREE', gc.mem_free())\n\x04")
        try:
            print(self.until(b'\x04>', 10).decode('utf-8', 'replace').strip()[-120:])
        except LinkTimeout as e:
            print('MEM_FREE_FAIL %s' % e)
        res = self.exec("try:\n import devsafe\n ok = devsafe.enter()\nexcept ImportError:\n"
                        " from machine import Pin\n for n in (11, 12, 13): Pin(n, Pin.OUT, value=0).value(0)\n"
                        " ok = [Pin(n).value() for n in (11, 12, 13)] == [0, 0, 0]\n print('NO_DEVSAFE relays off ok=%s' % ok)\n"
                        "print('SAFE_OK' if ok else 'SAFE_FAIL')")
        print(out.decode('utf-8', 'replace').strip()[-300:])
        print(res.strip())
        if 'SAFE_OK' not in res:
            self.reset()
            sys.exit('relays did not read back 0 — aborted before any operation')

    def exec(self, code, seconds=30):
        # Feed the watchdog at the start of every chunk of work. start_watchdog() first: the soft reboot in
        # enter_devsafe() re-imports devsafe with _wdt = None, so feed() alone is a no-op while the hardware WDT
        # started by main.py keeps running and resets the Pico 8 s later, mid-copy (flash broke at classes.py
        # three times 21.12.2026). WDT(timeout=) on a running WDT only reloads it.
        code = "try:\n import devsafe; devsafe.start_watchdog().feed()\nexcept Exception:\n pass\n" + code
        self.send(code.encode() + b'\x04')
        r = self.until(b'\x04>', seconds)
        body = r[r.index(b'OK') + 2:-2]
        out, err = body.split(b'\x04', 1)
        if err.strip():
            raise RuntimeError(err.decode('utf-8', 'replace'))
        return out.decode('utf-8', 'replace')

    def reset(self):
        # In raw REPL code runs on Ctrl-D; a full reset also re-initialises BLE
        self.send(b'import machine\nmachine.reset()\x04')
        time.sleep(1.5)


def cmd(command, seconds=3.0):
    link = Link()
    link.start(command, command)
    reply = link.drain(seconds).decode('utf-8', 'replace')
    print(reply)
    if 'CMD_OK ' + command not in reply:
        print('CMD_NO_REPLY %s: sent, may have run; read the device log before a retry' % command, file=sys.stderr)
        sys.exit(4)


def capture(seconds, out_path=None, stop_marker=None, link=None):
    link = link or Link()
    out = open(out_path, 'ab') if out_path else None
    # Wall-clock stamp in the log file only (not stdout): run times give the mains drift rate r
    # between runs (expresso-dev VERKKOKELLO.md, VERKON-MUUTOSNOPEUS).
    stamp = lambda tag: out and (out.write(('# %s %s\n' % (tag, time.strftime('%Y-%m-%dT%H:%M:%S%z'))).encode()), out.flush())
    stamp('CAPTURE_START')
    end = time.time() + seconds
    tail = b''
    while time.time() < end:
        try:
            d = link.s.recv(65536)
        except socket.timeout:
            continue
        if not d:
            break
        sys.stdout.write(d.decode('utf-8', 'replace'))
        sys.stdout.flush()
        if out:
            out.write(d)
            out.flush()
        tail = (tail + d)[-4096:]
        if stop_marker and stop_marker in tail:
            end = min(end, time.time() + 2)
    stamp('CAPTURE_END')
    return tail


WATCH_TRIGGER = re.compile(rb'(?m)^(PI|PI_[A-Z_]+|PB_[A-Z_]+|TS_[A-Z_]+|EU_START|EB_[A-Z0-9_]+|SW_BREW 1) ?')
WATCH_SHOT = re.compile(rb'(?m)^(PI|PI_[A-Z_]+|PB|PB_[A-Z_]+|TS|TS_[A-Z_]+|EU_START|EB_[A-Z0-9_]+) ')
WATCH_SWITCH_ONLY_S = 10   # SW_BREW 1 seen but no shot line within this: the switch reached the firmware, the shot did not start
WATCH_STOP = (b'PB_END', b'TS_END', b'BREW_COMPLETE')
WATCH_STOP_GRACE_S = 3   # EB_* summary lines may follow BREW_COMPLETE


def watch(wait_s, out_path=None, max_run_s=600):
    """Passive capture started by the firmware, not by the agent (T1, V-4053): sends nothing, waits for the
    first PI/PB/TS/EU_START/EB_ line (the brew switch started a shot), records from that line to
    PB_END/TS_END/BREW_COMPLETE (+3 s), at most max_run_s (600 s: a full extraction is longer than 180 s)."""
    link = Link()
    buf = b''
    unlimited = float(wait_s) <= 0   # wait_s 0 = wait forever: the switch press may come tomorrow (user 19.12.2026)
    t_wait = float('inf') if unlimited else time.time() + float(wait_s)
    print('WATCH_WAIT %s: press the brew switch' % ('unlimited' if unlimited else '%.0f s' % float(wait_s)))
    m = None
    while time.time() < t_wait:
        try:
            d = link.s.recv(65536)
        except socket.timeout:
            continue
        if not d:
            break
        buf = (buf + d)[-8192:]
        m = WATCH_TRIGGER.search(buf)
        if m:
            break
    if not m:
        print('NO_TRIGGER: no PI/PB/TS line in %.0f s (firmware did not react to the switch, or is in REPL)' % float(wait_s))
        return 2
    print('WATCH_TRIGGER %s' % time.strftime('%H:%M:%S'))
    first = buf[m.start():]
    sys.stdout.write(first.decode('utf-8', 'replace'))
    sys.stdout.flush()
    out = open(out_path, 'ab') if out_path else None
    if out:
        out.write(('# WATCH_TRIGGER %s\n' % time.strftime('%Y-%m-%dT%H:%M:%S%z')).encode())
        out.write(first)
        out.flush()
    tail = first[-4096:]
    t_trig = time.time()
    sw_only = m.group(1).startswith(b'SW_BREW')
    end = t_trig + max_run_s
    while time.time() < end:
        if sw_only and time.time() - t_trig > WATCH_SWITCH_ONLY_S and not WATCH_SHOT.search(tail):
            print('WATCH_NO_SHOT: SW_BREW 1 seen, no shot line in %d s (switch read ok, shot did not start)' % WATCH_SWITCH_ONLY_S)
            break
        try:
            d = link.s.recv(65536)
        except socket.timeout:
            continue
        if not d:
            break
        sys.stdout.write(d.decode('utf-8', 'replace'))
        sys.stdout.flush()
        if out:
            out.write(d)
            out.flush()
        tail = (tail + d)[-4096:]
        if any(k in tail for k in WATCH_STOP):
            end = min(end, time.time() + WATCH_STOP_GRACE_S)
    print('WATCH_END')
    return 0


def bootcap(seconds, out_path=None):
    """Soft-reboot from the normal REPL (Ctrl-C, Ctrl-D: runs boot.py/main.py) and record the output on the SAME
    connection, so a boot traceback or MemoryError is not lost to a reconnect (19.12.2026: capture after safe was empty).
    Relays: main.py's own start-up drives them; run only on a card (reset)."""
    link = Link()
    link.send(b'\x03\x03')
    link.drain(0.5)
    link.send(b'\x04')
    return capture(float(seconds), out_path, link=link)


def vent(link, run, out=None):
    """TILAUS-H: pvent purkaa paineen kayttajan syklilla (solenoidi 0,5 s paalle, 0,2 s pois) ennen pumppua. True = purku
    paattyi ok; muuten kutsuja ei kaynnista pumppua. Yhteinen shotille ja holdille (kayttaja 26.9. ja 31.12.2026)."""
    link.start('pvent', run)
    end, buf = time.time() + 150, b''       # 200 sykliä x 0,7 s = karkausraja
    # Rivin loppuun asti: PVENT_END ja reason= voivat tulla eri lohkoissa (c1x-20261020-hold1: 'bar=-1.33 r' -> HOLD_ABORT)
    vent_done = lambda b: b'PVENT_END' in b and b'\n' in b[b.find(b'PVENT_END'):]
    while time.time() < end and not vent_done(buf):
        try:
            d = link.s.recv(65536)
        except socket.timeout:
            d = b''
        if d:
            sys.stdout.write(d.decode('utf-8', 'replace')); sys.stdout.flush()
            if out: out.write(d); out.flush()
            buf = (buf + d)[-8192:]
        else:
            time.sleep(0.02)
    line = buf[buf.find(b'PVENT_END'):].split(b'\n', 1)[0] if b'PVENT_END' in buf else b''
    if b'reason=ok' not in line:
        print('\n%s_ABORT purku ei onnistunut: %s' % (run.split()[0].upper(), line.decode('utf-8', 'replace') or 'ei PVENT_END-rivia'))
        return False
    time.sleep(0.5)                          # IDLE ennen tshotia (pressure_vent_run palauttaa tilan)
    return True


def shot(seconds, out_path=None):
    # One connection for the vent, the command and the capture: reopening the bridge in between lost the
    # first 24 s of test shot 1 (17.9.2026)
    link = Link()
    out = open(out_path, 'ab') if out_path else None
    ok = vent(link, 'shot %s' % seconds, out)
    if out: out.close()
    if not ok:
        return 1
    link.send(('CMD tshot:%s\r\n' % seconds).encode())
    capture(float(seconds) + 60, out_path, stop_marker=b'TS_END', link=link)
    return 0


def hold(hold_s, out_path=None):
    # Pelkka esiuutto (kayttaja 26.9.2026: laiteajot vain 2,5 barin pidolla, kunnes esiuutto on hyvaksytty).
    # pit on rajattu 6 s:iin, joten tshot:<n> ei yksin estaisi uuttoa nopealla taytolla: tshot:stop lahtee
    # <hold_s> s EU_HOLDin jalkeen ja heti, jos uuton TS-rivi silti tulee. Sama yhteys kuin shot().
    # TILAUS-H ensin (kayttaja 26.9.2026: pakkautunut paine ei ole todellinen tilanne, painetta taytyy keratä):
    # pvent purkaa paineen kayttajan syklilla, ja pumppu kaynnistyy vain, jos purku paattyi ok. 26.9. o-z ajettiin ilman.
    link = Link()
    link.s.settimeout(0.1)
    out = open(out_path, 'ab') if out_path else None
    if not vent(link, 'hold %s' % hold_s, out):
        return 1
    link.send(b'CMD tshot:40\r\n')
    end, stop_at, sent, buf = time.time() + 100, None, False, b''
    while time.time() < end:
        try:
            d = link.s.recv(65536)
        except socket.timeout:
            d = b''
        if d:
            sys.stdout.write(d.decode('utf-8', 'replace')); sys.stdout.flush()
            if out: out.write(d); out.flush()
            buf = (buf + d)[-8192:]
            if stop_at is None and b'EU_HOLD' in buf:
                stop_at = time.time() + float(hold_s)
        brew = b'\nTS ' in buf
        if not sent and (brew or b'EU_END' in buf or (stop_at is not None and time.time() >= stop_at)):
            link.send(b'CMD tshot:stop\r\n')
            sent = True
            print('\nHOLD_STOP %s' % ('brew' if brew else 'hold'))
        if b'TS_END' in buf:
            end = min(end, time.time() + 2)
        if not d:
            time.sleep(0.02)
    return 0


def pcap(ms, out_path=None):
    # One connection for the command and the capture, same pattern as shot(): the bridge serves
    # a single client (single-client serial link). ms is <ms>[:<bar>] (korjaus 4); the whole argument
    # goes to the firmware unchanged, only the <ms> part feeds the host-side timeout.
    ms_part = ms.split(':', 1)[0]
    link = Link()
    link.start('pcap:%s' % ms, 'pcap %s' % ms)
    # Settling is now event-driven and can take up to PCAP_SETTLE_MAX_MS (15 s, korjaus 4) before the
    # capture itself even starts, on top of the pre-existing 20 s margin.
    tail = capture(float(ms_part) / 1000.0 + 15 + 20, out_path, stop_marker=b'PCAP_END', link=link)
    text = tail.decode('utf-8', 'replace')
    line = next((l for l in text.splitlines() if l.startswith('PCAP_END')), None)
    reason = line.split('reason=')[-1].strip() if line and 'reason=' in line else None
    if not line or reason != 'ok':
        print('PCAP_FAIL reason=%s' % (reason or 'no_end'))
        return 1
    return 0


def psweep(arg, out_path=None):
    # Same pattern as pcap(), but stop marker is PSWEEP_END and timeout is at least 180 s
    # (PWM-1B4-PYYHKAISY): a sweep is seven segments and six trim steps at the default n=5.
    link = Link()
    link.start('psweep:%s' % arg, 'psweep %s' % arg)
    tail = capture(180, out_path, stop_marker=b'PSWEEP_END', link=link)
    text = tail.decode('utf-8', 'replace')
    line = next((l for l in text.splitlines() if l.startswith('PSWEEP_END')), None)
    reason = line.split('reason=')[-1].strip() if line and 'reason=' in line else None
    if not line or reason != 'ok':
        print('PSWEEP_FAIL reason=%s' % (reason or 'no_end'))
        return 1
    return 0


def plen(arg, out_path=None):
    # Gap-length sweep: does the cut quantise to mains half cycles? Stop marker PLEN_END.
    link = Link()
    link.start('plen:%s' % arg, 'plen %s' % arg)
    tail = capture(300, out_path, stop_marker=b'PLEN_END', link=link)
    text = tail.decode('utf-8', 'replace')
    line = next((l for l in text.splitlines() if l.startswith('PLEN_END')), None)
    reason = line.split('reason=')[-1].strip() if line and 'reason=' in line else None
    if not line or reason != 'ok':
        print('PLEN_FAIL reason=%s' % (reason or 'no_end'))
        return 1
    return 0


def pgap(arg, out_path=None):
    # Same pattern as pstep(): several 20 ms gaps with the alignment searched during the run.
    link = Link()
    link.start('pgap:%s' % arg, 'pgap %s' % arg)
    tail = capture(300, out_path, stop_marker=b'PGAP_END', link=link)
    text = tail.decode('utf-8', 'replace')
    line = next((l for l in text.splitlines() if l.startswith('PGAP_END')), None)
    reason = line.split('reason=')[-1].strip() if line and 'reason=' in line else None
    if not line or reason != 'ok':
        print('PGAP_FAIL reason=%s' % (reason or 'no_end'))
        return 1
    return 0


def vkello(arg, out_path=None):
    link = Link()
    link.start('vkello:%s' % arg, 'vkello %s' % arg)
    tail = capture(300, out_path, stop_marker=b'VKELLO_END', link=link)
    text = tail.decode('utf-8', 'replace')
    line = next((l for l in text.splitlines() if l.startswith('VKELLO_END')), None)
    reason = line.split('reason=')[-1].strip() if line and 'reason=' in line else None
    if not line or reason != 'ok':
        print('VKELLO_FAIL reason=%s' % (reason or 'no_end')); return 1
    return 0


def vsweep(reps, out_path=None):
    # Phase sweep of single 10 ms gaps from the mains clock edge (TILAUS-K/L step 1, 24.9.2026).
    link = Link()
    link.start('vsweep:%s' % reps, 'vsweep %s' % reps)
    end = 'HSWEEP_END' if str(reps).startswith('h') else 'VSWEEP_END'   # h<reps>: sparse strokes at hold pressure
    tail = capture(300, out_path, stop_marker=end.encode(), link=link)
    text = tail.decode('utf-8', 'replace')
    line = next((l for l in text.splitlines() if l.startswith(end)), None)
    reason = line.split('reason=')[-1].split()[0].strip() if line and 'reason=' in line else None
    if not line or reason != 'ok':
        print('VSWEEP_FAIL reason=%s' % (reason or 'no_end')); return 1
    return 0


def klamp(seconds, out_path=None):
    # Throttle warm-up (24.9.2026): success is reason=done — the plateau pressure is held with the
    # pump unlimited. timeout means the throttle still needed limiting when the time ran out.
    link = Link()
    link.start('klamp:%s' % seconds, 'klamp %s' % seconds)
    tail = capture(float(seconds) + 20, out_path, stop_marker=b'KLAMP_END', link=link)
    text = tail.decode('utf-8', 'replace')
    line = next((l for l in text.splitlines() if l.startswith('KLAMP_END')), None)
    reason = line.split('reason=')[-1].split()[0].strip() if line and 'reason=' in line else None
    if not line or reason != 'done':
        print('KLAMP_FAIL reason=%s' % (reason or 'no_end')); return 1
    return 0


def pstep(arg, out_path=None):
    # Same pattern as psweep(), stop marker PSTEP_END. The timeout is 300 s because the run itself
    # is up to 25 s and the device then prints up to 14000 raw samples, 20 to a line.
    link = Link()
    link.start('pstep:%s' % arg, 'pstep %s' % arg)
    tail = capture(300, out_path, stop_marker=b'PSTEP_END', link=link)
    text = tail.decode('utf-8', 'replace')
    line = next((l for l in text.splitlines() if l.startswith('PSTEP_END')), None)
    reason = line.split('reason=')[-1].strip() if line and 'reason=' in line else None
    if not line or reason != 'ok':
        print('PSTEP_FAIL reason=%s' % (reason or 'no_end'))
        return 1
    return 0


def phold(seconds, out_path=None):
    # One connection for the command and the capture, same pattern as pcap()/shot(): the bridge
    # serves a single client (single-client serial link).
    link = Link()
    link.start('phold:%s' % seconds, 'phold %s' % seconds)
    tail = capture(float(seconds) + 20, out_path, stop_marker=b'PHOLD_END', link=link)
    text = tail.decode('utf-8', 'replace')
    line = next((l for l in text.splitlines() if l.startswith('PHOLD_END')), None)
    reason = line.split('reason=')[-1].split()[0].strip() if line and 'reason=' in line else None
    if not line or reason not in ('ok', 'stop'):
        print('PHOLD_FAIL reason=%s' % (reason or 'no_end'))
        return 1
    return 0


def pico_sha(link, name):
    # 'missing' when the file does not exist on the Pico
    return link.exec("import uhashlib,ubinascii\ntry:\n f=open(%r,'rb')\nexcept OSError:\n print('missing')\nelse:\n"
                     " h=uhashlib.sha256()\n while True:\n  b=f.read(512)\n  if not b: break\n  h.update(b)\n f.close()\n"
                     " print(ubinascii.hexlify(h.digest()).decode())" % name).strip()


def verify_link(link, manifest, results=None):
    bad = n = 0
    for name in shadowed(manifest):
        if pico_sha(link, name) != 'missing':
            bad += 1
            print('%-32s SHADOWS %s.mpy' % (name, name[:-3]))
    for e in manifest:
        if e.get('skipped'):
            continue
        h = pico_sha(link, e['name'])
        n += 1
        ok = h == e['sha256']
        bad += not ok
        if results is not None:
            results.append((e['name'], h, ok))
        print('%-32s %s' % (e['name'], 'OK' if ok else 'MISMATCH ' + h[:12]))
    print('VERIFIED %d/%d' % (n - bad, n))
    return bad == 0


def verify(manifest_path):
    manifest = json.load(open(manifest_path))
    link = Link()
    link.enter_devsafe()
    ok = verify_link(link, manifest)
    link.reset()
    return ok


def local_sha(path):
    with open(path, 'rb') as f:
        return hashlib.sha256(f.read()).hexdigest()


def manifest(manifest_path):
    # Zero link: no phone set, so the manifest is computed from the files beside it. An entry without
    # a local file (secrets.py lives only on the Pico and in the phone sets) is kept unchanged.
    base = os.path.dirname(os.path.abspath(manifest_path))
    old = {e['name']: e for e in json.load(open(manifest_path))} if os.path.exists(manifest_path) else {}
    names = set(old)
    for pattern in ('*.py', 'scale_cal.json', 'lib/*.py'):
        names.update('/' + os.path.relpath(p, base) for p in glob.glob(os.path.join(base, pattern)))
    names.difference_update(LOCAL_ONLY)
    out = []
    for name in sorted(names):
        path = base + name
        if os.path.exists(path):
            out.append({'name': name, 'sha256': local_sha(path), 'size': os.path.getsize(path)})
        else:
            out.append(old[name])
            print('KEPT %s (no local file)' % name)
    with open(manifest_path, 'w') as f:
        json.dump(out, f, indent=2)
        f.write('\n')
    print('MANIFEST %s: %d entries' % (manifest_path, len(out)))
    return True


# Files that exist only in this checkout and on the Pico (.gitignore): kept out of MANIFEST.json and
# written by flash when present, so the committed manifest stays the same for everyone.
LOCAL_ONLY = ('/local_config.py',)

MPY_CROSS = os.environ.get('MPY_CROSS') or shutil.which('mpy-cross') or 'mpy-cross'
MPY_KEEP_PY = ('/boot.py', '/main.py')   # firmware entry points are run as .py


def mpy(manifest_path, out_dir):
    # .mpy set from a .py manifest (UUTTO-PIM1-ANALYYSI-20261216.md, V3): bytecode compiled here does not
    # take the Pico's heap at import. Entries without a local file (secrets.py) are kept as they are.
    # src and src_sha256 tie each file to the source it was built from; flash() refuses the set when they differ.
    # -march=armv7emsp: the Pico 2 W (RP2350); the flag only matters for native/viper code, of which there is none.
    base = os.path.dirname(os.path.realpath(manifest_path))
    out = os.path.realpath(out_dir)
    if out == base:
        print('MPY_FAIL out is the source folder')
        return False
    try:
        ver = subprocess.run([MPY_CROSS, '--version'], capture_output=True, text=True, timeout=10).stdout
    except OSError as exc:
        print('MPY_FAIL %s: %s' % (MPY_CROSS, exc))
        return False
    if 'mpy v6' not in ver:
        print('MPY_FAIL %s emits %r, the Pico needs mpy v6' % (MPY_CROSS, ver.strip()))
        return False
    src_entries = json.load(open(manifest_path))
    entries = []
    for e in src_entries:
        src = base + e['name']
        if e.get('skipped') or not os.path.exists(src):
            entries.append(e)
            print('KEPT %s (no local file)' % e['name'])
            continue
        name = e['name']
        if name.endswith('.py') and name not in MPY_KEEP_PY:
            name = name[:-3] + '.mpy'
        dst = out + name
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        src_sha = local_sha(src)
        if name == e['name']:
            shutil.copyfile(src, dst)
        else:
            r = subprocess.run([MPY_CROSS, '-march=armv7emsp', '-s', e['name'][1:], '-o', dst, src],
                               capture_output=True, text=True, timeout=60)
            if r.returncode != 0:
                print('MPY_FAIL %s: %s' % (e['name'], (r.stderr or r.stdout).strip()[-300:]))
                return False
        entries.append({'name': name, 'sha256': local_sha(dst), 'size': os.path.getsize(dst),
                        'src': os.path.relpath(src, out), 'src_sha256': src_sha})
    with open(os.path.join(out, 'MANIFEST.json'), 'w') as f:
        json.dump(entries, f, indent=2)
        f.write('\n')
    print('MPY_OK %s: %d entries, %d -> %d B' % (out, len(entries), sum(e.get('size', 0) for e in src_entries),
                                                  sum(e.get('size', 0) for e in entries)))
    return True


def stale_sources(entries, base):
    # Names in an .mpy set whose source changed after pico_dev.py mpy, or that do not say what they were built from.
    # Entries without a local file (secrets.py) are only compared on the Pico. A .py-only set has no build step.
    if not any(e['name'].endswith('.mpy') for e in entries):
        return []
    stale = []
    for e in entries:
        if e['name'] in LOCAL_ONLY or not os.path.exists(base + e['name']):
            continue
        src = os.path.join(base, e.get('src') or '')
        if not e.get('src') or not os.path.isfile(src) or local_sha(src) != e.get('src_sha256'):
            stale.append(e['name'])
    return stale


def shadowed(manifest):
    # /X.py next to a /X.mpy entry wins the import, so the .mpy would never run (V-4052)
    names = {e['name'] for e in manifest}
    return [n[:-4] + '.py' for n in sorted(names) if n.endswith('.mpy') and n[:-4] + '.py' not in names]


POST_RESET_S = 60       # deadline for the post-reset reconnect + verify
POST_RESET_WAIT_S = 4   # the Pico needs a moment to come back after machine.reset()
DIAG_HB_MAX_AGE_S = 130 # two DIAG_HB periods; an older line does not tell the current state
FLASH_CHUNK = 1024      # bytes per raw REPL exec; every exec feeds the 8 s watchdog


def git_flash_warnings(base):
    # Warnings before a flash: local HEAD behind its upstream branch, or a dirty tree under the firmware dir.
    # Returns (head, [warning, ...]). No network: compares against the last fetched upstream.
    def git(*a):
        r = subprocess.run(['git', '-C', base] + list(a), capture_output=True, text=True, timeout=20)
        return r.returncode, r.stdout.strip()
    warns = []
    rc, head = git('rev-parse', 'HEAD')
    if rc:
        return 'unknown', ['git HEAD unreadable']
    rc, behind = git('rev-list', '--count', 'HEAD..@{u}')
    if rc:
        warns.append('no upstream branch, cannot tell if HEAD is behind')
    elif behind != '0':
        warns.append('local HEAD is %s commit(s) behind its upstream branch' % behind)
    rc, dirty = git('status', '--porcelain', '--', '.')
    if dirty:
        warns.append('dirty tree under %s: %d path(s)' % (base, len(dirty.splitlines())))
    return head, warns


def diag_tail():
    # Last lines of the newest DIAGNET day log plus the log host's clock: (epoch, text). PICO_DIAG_HOST is the ssh host
    # that runs diagnet/keraaja.py; unset = this machine. shot-*.log files are copies, so only the day logs match.
    script = ('f=$(ls -t ~/.local/state/expresso-diag/[0-9]*.log 2>/dev/null | head -n 1); date +%s; '
              '[ -n "$f" ] && tail -n 4000 "$f"')
    host = os.environ.get('PICO_DIAG_HOST')
    argv = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', host, script] if host else ['sh', '-c', script]
    try:
        out = subprocess.run(argv, capture_output=True, timeout=30).stdout.decode('utf-8', 'replace')
        now, _, text = out.partition('\n')
        return int(now), text
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0, ''


def shot_state(now, text):
    # State from the last DIAG_HB (every 60 s and at a shot start/end): 'idle', 'busy' or 'unknown', with the reason.
    hbs = [l for l in text.splitlines() if ' DIAG_HB ' in l]
    if not hbs:
        return 'unknown', 'no DIAG_HB in the DIAGNET log (set PICO_DIAG_HOST to the ssh host of the collector)'
    m = re.search(r'^(\S+) .* brew=(\d+) pend=(\d+)', hbs[-1])
    try:
        age = now - datetime.datetime.fromisoformat(m.group(1)).timestamp()
    except (AttributeError, ValueError):
        return 'unknown', 'last DIAG_HB unreadable: %s' % hbs[-1][:120]
    what = 'brew=%s pend=%s, %d s old' % (m.group(2), m.group(3), age)
    if age > DIAG_HB_MAX_AGE_S:
        return 'unknown', 'last DIAG_HB too old: ' + what
    return ('idle' if m.group(2) == m.group(3) == '0' else 'busy'), what


def reconnect_verify(manifest, results, seconds=POST_RESET_S):
    # New connection after the reset (the old socket belongs to the dead session), retried until the deadline.
    end = time.time() + seconds
    time.sleep(POST_RESET_WAIT_S)
    last = 'no attempt'
    while time.time() < end:
        link = None
        try:
            link = Link()
            link.enter_devsafe()
            del results[:]
            ok = verify_link(link, manifest, results)
            link.reset()
            return ok
        except (Exception, SystemExit) as exc:
            last = str(exc)[:200]
            print('POST_RESET_RETRY %s' % last)
            time.sleep(2)
    print('POST_RESET_TIMEOUT after %d s: %s' % (seconds, last))
    return False


def write_verify_log(base, head, results, verdict):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'testit',
                        'flash-%s-verify.log' % time.strftime('%Y%m%d'))
    with open(path, 'a') as f:
        f.write('%s git_head=%s verdict=%s\n' % (time.strftime('%Y-%m-%dT%H:%M:%S'), head, verdict))
        for name, h, ok in results:
            f.write('  %-32s %s %s\n' % (name, h, 'OK' if ok else 'MISMATCH'))
    print('VERIFY_LOG %s' % path)
    return path


def flash(manifest_path, force=False):
    # Zero link flash (EXPRESSO-ZERO-FLASH, 5.10.2026). Not mpremote: it does not feed the devsafe
    # watchdog, so the Pico would reset 8 s into the copy, and it skips the relay read-back. Same order
    # as the app's PicoFlasher (same sequence as the app): Ctrl-C, relays off + read-back, then files.
    # Changed files go to <name>.new and are hashed on the Pico before any rename, so a broken copy
    # leaves the old firmware whole.
    manifest = json.load(open(manifest_path))
    base = os.path.dirname(os.path.abspath(manifest_path))
    entries = [e for e in manifest if not e.get('skipped')]
    # A .py set compiles on the Pico at import and main.py dies in MemoryError at boot (V-4173, twice).
    # Not a --force matter: such a set never boots.
    raw = [e['name'] for e in entries if e['name'].endswith('.py') and os.path.exists(base + e['name'])
           and e['name'] not in MPY_KEEP_PY + LOCAL_ONLY]
    if raw:
        print('FLASH_FAIL source set, not .mpy: %s (run: pico_dev.py mpy, flash pico-mpy/MANIFEST.json)' % ' '.join(raw))
        return False
    for name in LOCAL_ONLY:
        if os.path.exists(base + name) and all(e['name'] != name for e in entries):
            entries.append({'name': name, 'sha256': local_sha(base + name), 'size': os.path.getsize(base + name)})
    for e in entries:
        path = base + e['name']
        if os.path.exists(path) and local_sha(path) != e['sha256']:
            print('FLASH_FAIL local %s does not match the manifest (run: pico_dev.py manifest)' % path)
            return False
    # Not a --force matter either: the set would run other code than the tree shows. An older version is flashed
    # from a worktree of that commit, with its own pico_dev.py mpy.
    stale = stale_sources(entries, base)
    if stale:
        print('FLASH_FAIL stale .mpy set, source changed or not recorded: %s (run: pico_dev.py mpy)' % ' '.join(stale))
        return False
    head, warns = git_flash_warnings(base)
    for w in warns:
        print('FLASH_WARN %s' % w)
    if warns and not force:
        print('FLASH_FAIL warnings above; rerun with --force to flash anyway')
        return False
    # Last step before the link: Ctrl-C would cut a running shot or lose a shot log not yet sent (V-4966).
    # --force passes only an unknown state (crashed firmware sends no DIAG_HB), never a busy one.
    shot, why = shot_state(*diag_tail())
    print('FLASH_SHOT_STATE %s: %s' % (shot, why))
    if shot == 'busy' or (shot == 'unknown' and not force):
        print('FLASH_FAIL needs brew=0 pend=0%s' % ('' if shot == 'busy' else '; --force if the firmware is down'))
        return False
    link = Link()
    link.enter_devsafe()
    todo = []
    for e in entries:
        path = base + e['name']
        h = pico_sha(link, e['name'])
        if h == e['sha256']:
            continue
        if not os.path.exists(path):
            print('FLASH_FAIL %s differs on the Pico and has no local file' % e['name'])
            link.reset()
            return False
        todo.append(e)
    print('FLASH_PLAN %d/%d changed: %s' % (len(todo), len(entries), ' '.join(e['name'] for e in todo) or '-'))
    try:
        for e in todo:
            data = open(base + e['name'], 'rb').read()
            t0 = time.time()
            link.exec("import gc,ubinascii\ngc.collect()\n_f=open(%r,'wb')" % (e['name'] + '.new'))
            for i in range(0, len(data), FLASH_CHUNK):
                link.exec("_f.write(ubinascii.a2b_base64(%r))" % base64.b64encode(data[i:i + FLASH_CHUNK]).decode())
            link.exec("_f.close()")
            h = pico_sha(link, e['name'] + '.new')
            if h != e['sha256']:
                raise RuntimeError('%s.new sha256 %s' % (e['name'], h[:12]))
            print('WROTE %-32s %6d B %.1f s' % (e['name'], len(data), time.time() - t0))
        for e in todo:
            link.exec("import os\ntry:\n os.remove(%r)\nexcept OSError:\n pass\nos.rename(%r, %r)"
                      % (e['name'], e['name'] + '.new', e['name']))
        for name in shadowed(manifest):
            if pico_sha(link, name) != 'missing':
                link.exec("import os\nos.remove(%r)" % name)
                print('REMOVED %s (shadowed %s.mpy)' % (name, name[:-3]))
    except Exception as exc:
        print('FLASH_FAIL %s' % exc)
        for e in todo:
            try:
                link.exec("import os\ntry:\n os.remove(%r)\nexcept OSError:\n pass" % (e['name'] + '.new'))
            except Exception:
                pass
        link.reset()
        return False
    ok = verify_link(link, manifest)
    link.reset()
    if not ok:
        print('FLASH_FAIL verify')
        return False
    # Boot/reset order unchanged; the check runs on a fresh connection after the reset.
    results = []
    ok = reconnect_verify(manifest, results)
    write_verify_log(base, head, results, 'OK' if ok else 'FAIL')
    print('FLASH_OK' if ok else 'FLASH_FAIL post-reset')
    return ok


def restore(set_name, seconds=420):
    if LINK == 'zero':
        sys.exit('restore is the phone link; on the Zero link use: pico_dev.py flash <MANIFEST.json>')
    # The app's flasher writes the set over USB; wait for its verdict in logcat so the charger stays
    # off until the flash is over (no serial link before RESTORE_OK).
    # One argument: adb shell joins its argv with spaces, so a split format string reaches date as two
    # Fresh app process first: after the CHARGER_CYCLE re-enumeration the running app can still hold
    # the dead USB handle, and the flasher then fails at once with 'no size ack for /api_functions.py'
    # (logcat: 'USB get_status request failed'; klamp1 and vsweep1 24.9.2026, force-stop fixed both).
    adb('shell', 'am', 'force-stop', APP, check=False)
    time.sleep(2)
    since = adb('shell', "date '+%m-%d %H:%M:%S.000'").stdout.strip()
    adb('shell', 'am', 'start', '-n', APP + '/.MainActivity', '--es', 'espressopico_restore_backup', set_name)
    end = time.time() + seconds
    while time.time() < end:
        time.sleep(3)
        log = adb('logcat', '-d', '-T', since, check=False).stdout
        for line in log.splitlines():
            if 'RESTORE_OK' in line or 'RESTORE_FAIL' in line or 'FLASH_BLOCKED' in line:
                print(line.strip())
                return 'RESTORE_OK' in line
    print('RESTORE_TIMEOUT after %d s' % seconds)
    return False


def safe():
    link = Link()
    link.enter_devsafe()
    link.reset()


def watchdog_test():
    link = Link()
    link.enter_devsafe()
    link.s.close()
    print('stopped feeding at %s; waiting for the watchdog reset' % time.strftime('%H:%M:%S'))
    t0 = time.time()
    time.sleep(15)
    # A reset re-enumerates USB: restart the app so it reopens the port and the bridge (the Zero's
    # ser2net reopens /dev/hubi0 on the next connection by itself)
    if LINK != 'zero':
        adb('shell', 'am', 'force-stop', APP, check=False)
    time.sleep(2)
    link = Link()
    link.send(b'CMD dev:resume\r\n')
    out = link.drain(4).decode('utf-8', 'replace')
    print(out.strip()[-300:])
    alive = 'CMD_OK dev:resume' in out
    print('WATCHDOG_TEST %s (%.0f s after last feed the firmware %s)' % (
        'PASS' if alive else 'FAIL', time.time() - t0, 'answers CMD again' if alive else 'does not answer'))
    return alive


def main(op):
    if op == 'safe':
        safe()
    elif op == 'cmd':
        cmd(sys.argv[2], float(sys.argv[3]) if len(sys.argv) > 3 else 3.0)
    elif op == 'shot':
        sys.exit(shot(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None))
    elif op == 'hold':
        sys.exit(hold(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None))
    elif op == 'pcap':
        sys.exit(pcap(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None))
    elif op == 'psweep':
        sys.exit(psweep(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None))
    elif op == 'plen':
        sys.exit(plen(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None))
    elif op == 'pgap':
        sys.exit(pgap(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None))
    elif op == 'vkello':
        sys.exit(vkello(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None))
    elif op == 'vsweep':
        sys.exit(vsweep(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None))
    elif op == 'klamp':
        sys.exit(klamp(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None))
    elif op == 'pstep':
        sys.exit(pstep(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None))
    elif op == 'phold':
        sys.exit(phold(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None))
    elif op == 'capture':
        capture(float(sys.argv[2]), sys.argv[3] if len(sys.argv) > 3 else None)
    elif op == 'bootcap':
        bootcap(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
    elif op == 'watch':
        sys.exit(watch(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None))
    elif op == 'verify':
        sys.exit(0 if verify(sys.argv[2]) else 1)
    elif op == 'flash':
        sys.exit(0 if flash(sys.argv[2], '--force' in sys.argv[3:]) else 1)
    elif op == 'manifest':
        sys.exit(0 if manifest(sys.argv[2]) else 1)
    elif op == 'watchdog-test':
        watchdog_test()
    elif op == 'restore':
        sys.exit(0 if restore(sys.argv[2], float(sys.argv[3]) if len(sys.argv) > 3 else 420) else 1)
    else:
        sys.exit(__doc__)


OPS = ('safe', 'cmd', 'shot', 'hold', 'pcap', 'psweep', 'plen', 'pgap', 'vkello', 'vsweep', 'klamp', 'pstep', 'phold', 'capture', 'bootcap', 'watch',
       'verify', 'flash', 'manifest', 'watchdog-test', 'restore')
NO_ARG_OPS = ('safe', 'watchdog-test')


def args_error(op, args):
    """Why this command line cannot run, or None. Runs before the lock, the charger and the link."""
    if op in NO_ARG_OPS:
        return None
    if not args:
        return '%s: argument missing' % op
    if args[0].startswith('--'):
        return '%s: unknown option %s' % (op, args[0])
    if op in ('verify', 'flash') and not os.path.isfile(args[0]):
        return '%s: no such manifest: %s' % (op, args[0])
    return None


if __name__ == '__main__':
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    if '-h' in sys.argv[1:] or '--help' in sys.argv[1:]:
        print(__doc__)
        sys.exit(0)
    op = sys.argv[1]
    if op == 'mpy' and len(sys.argv) > 3:
        sys.exit(0 if mpy(sys.argv[2], sys.argv[3]) else 1)
    if op == 'manifest' and len(sys.argv) > 2:
        sys.exit(0 if manifest(sys.argv[2]) else 1)
    if op == 'charger' and len(sys.argv) > 2 and sys.argv[2] in ('on', 'off'):
        sys.exit(0 if charger(sys.argv[2] == 'on') else 1)
    if op not in OPS:
        sys.exit(__doc__)
    bad = args_error(op, sys.argv[2:])
    if bad:
        sys.exit('ARGS_BAD %s (pico_dev.py --help)' % bad)
    # shot/hold liittaisivat vanhaan lokiin (26.9. a2/b2 erotettiin kasin): kieltaydy ennen laturia ja yhteytta
    if op in ('shot', 'hold') and len(sys.argv) > 3 and os.path.exists(sys.argv[3]) and os.path.getsize(sys.argv[3]) > 0:
        sys.exit('LOG_EXISTS %s: loki on jo olemassa, %s ei liita siihen; anna uusi nimi' % (sys.argv[3], op))
    _lock = acquire_lock(op)
    # restore: the app's flasher keeps writing, so the charger stays off on a kill; run `pico_dev.py charger on` by hand after RESTORE_OK/FAIL
    if op != 'restore':
        install_signal_exit()
    with ChargerOff():
        main(op)
