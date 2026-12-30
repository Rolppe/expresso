#!/usr/bin/env python3
"""Smoke test for pico_dev.flash post-reset verify, verify log and git guard. Mock link: no device, no network."""
import datetime
import glob
import hashlib
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..')))
import pico_dev  # noqa: E402

results = []


def check(name, ok):
    results.append(ok)
    print('%s %s' % ('PASS' if ok else 'FAIL', name))


tmp = tempfile.mkdtemp()
data = b'print(1)\n'
good = hashlib.sha256(data).hexdigest()
open(os.path.join(tmp, 'main.py'), 'wb').write(data)
mpath = os.path.join(tmp, 'MANIFEST.json')
json.dump([{'name': '/main.py', 'sha256': good, 'size': len(data)}], open(mpath, 'w'))

state = {'sessions': 0, 'post_hash': good}


class FakeLink:
    def __init__(self):
        state['sessions'] += 1
        self.n = state['sessions']

    def enter_devsafe(self):
        pass

    def reset(self):
        pass


def fake_sha(link, name):
    return good if link.n == 1 else state['post_hash']


pico_dev.Link = FakeLink
pico_dev.pico_sha = fake_sha
pico_dev.POST_RESET_WAIT_S = 0
pico_dev.git_flash_warnings = lambda base: ('deadbeef', [])
NOW = 1767080000


def hb(brew, pend, age=10):
    t = datetime.datetime.fromtimestamp(NOW - age, datetime.timezone.utc).isoformat(timespec='milliseconds')
    return '%s d29b64c6 DIAG_HB up_s=9 rssi=-70 brew=%d pend=%d err=0\n' % (t, brew, pend)


diag = {'text': hb(0, 0)}
pico_dev.diag_tail = lambda: (NOW, diag['text'])
time.sleep(0)
before = set(glob.glob(os.path.join(HERE, 'flash-*-verify.log')))
logs_dir_before = set(glob.glob(os.path.join(HERE, 'flash-*-verify.log')))
logpath = os.path.join(HERE, 'flash-%s-verify.log' % time.strftime('%Y%m%d'))
saved = open(logpath).read() if os.path.exists(logpath) else None

check('post-reset match -> OK', pico_dev.flash(mpath) is True and state['sessions'] == 2)
state.update(sessions=0, post_hash='bad')
check('post-reset mismatch -> FAIL', pico_dev.flash(mpath) is False)
log = open(logpath).read()
check('log has head, hash, MISMATCH', 'deadbeef' in log and 'MISMATCH' in log and good in log)

pico_dev.git_flash_warnings = lambda base: ('deadbeef', ['dirty'])
state.update(sessions=0, post_hash=good)
check('warning without --force blocks before link', pico_dev.flash(mpath) is False and state['sessions'] == 0)
check('warning with --force proceeds', pico_dev.flash(mpath, True) is True)

# V-4966: shot state from the last DIAG_HB, checked before the link opens
def flash_with(text, force=False):
    diag['text'] = text
    state.update(sessions=0, post_hash=good)
    return pico_dev.flash(mpath, force), state['sessions']


pico_dev.git_flash_warnings = lambda base: ('deadbeef', [])
check('brew=1 blocks before link, also with --force',
      flash_with(hb(0, 0, 60) + hb(1, 0)) == (False, 0) and flash_with(hb(1, 0), True) == (False, 0))
check('pend=1 blocks before link, also with --force',
      flash_with(hb(0, 1)) == (False, 0) and flash_with(hb(0, 1), True) == (False, 0))
check('last DIAG_HB decides', flash_with(hb(1, 0, 60) + hb(0, 0))[0] is True)
check('old or missing DIAG_HB blocks', flash_with(hb(0, 0, 600)) == (False, 0) and flash_with('') == (False, 0))
check('missing DIAG_HB with --force proceeds', flash_with('', True)[0] is True)

# V-4173: a .py source set never boots, so it is refused before the link, also with --force
src = os.path.join(tmp, 'SRC.json')
open(os.path.join(tmp, 'functions.py'), 'wb').write(data)
with open(src, 'w') as f:
    json.dump([{'name': n, 'sha256': good, 'size': len(data)} for n in ('/main.py', '/functions.py')], f)
diag['text'] = hb(0, 0)
state.update(sessions=0, post_hash=good)
check('.py set blocks before link, also with --force',
      pico_dev.flash(src) is False and pico_dev.flash(src, True) is False and state['sessions'] == 0)

# an .mpy set is flashed only when its recorded sources are the ones in the tree, also with --force
srcdir, setdir = os.path.join(tmp, 'pico'), os.path.join(tmp, 'pico-mpy')
os.mkdir(srcdir)
for n in ('main.py', 'functions.py'):
    open(os.path.join(srcdir, n), 'wb').write(data)
fake_cross = os.path.join(tmp, 'mpy-cross')
with open(fake_cross, 'w') as f:
    f.write('#!/bin/sh\n[ "$1" = --version ] && { echo "mpy-cross emitting mpy v6.3"; exit; }\ncp "$6" "$5"\n')
os.chmod(fake_cross, 0o755)
pico_dev.MPY_CROSS = fake_cross
smanifest, mset = os.path.join(srcdir, 'MANIFEST.json'), os.path.join(setdir, 'MANIFEST.json')
with open(smanifest, 'w') as f:
    json.dump([{'name': n, 'sha256': good, 'size': len(data)} for n in ('/main.py', '/functions.py')]
              + [{'name': '/secrets.py', 'sha256': good, 'size': 1}], f)


def flash_set(force=False):
    state.update(sessions=0, post_hash=good)
    return pico_dev.flash(mset, force), state['sessions']


pico_dev.shadowed = lambda manifest: []
check('mpy builds the set', pico_dev.mpy(smanifest, setdir) is True)
built = json.load(open(mset))
check('mpy records src and src_sha256', [(e.get('src'), e.get('src_sha256')) for e in built]
      == [('../pico/main.py', good), ('../pico/functions.py', good), (None, None)])
check('fresh .mpy set proceeds', flash_set() == (True, 2))
for n in ('functions.py', 'main.py'):
    open(os.path.join(srcdir, n), 'ab').write(b'# edited\n')
    check('%s edited after mpy blocks before link, also with --force' % n,
          flash_set() == (False, 0) and flash_set(True) == (False, 0))
    open(os.path.join(srcdir, n), 'wb').write(data)
with open(mset, 'w') as f:
    json.dump([{k: v for k, v in e.items() if not k.startswith('src')} for e in built], f)
check('.mpy set without src blocks before link', flash_set() == (False, 0) and flash_set(True) == (False, 0))

# restore log file to its prior state
if saved is None:
    os.remove(logpath)
else:
    open(logpath, 'w').write(saved)
print('RESULT %s %d/%d' % ('PASS' if all(results) else 'FAIL', sum(results), len(results)))
sys.exit(0 if all(results) else 1)
