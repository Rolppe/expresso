"""V-4904 smoke: pico/brew_store.py, the flash queue of unacked brew logs, on the host.

  python3 testit/brew_store_smoke.py

Order, ack by id, restart, id continuity, broken and short files, flash full, upper limit.
Exit 0 = RESULT: 0 failed.
"""
import contextlib, io, os, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'pico'))
import brew_logger as BL
import brew_store as BS

fails = []
def check(name, cond, extra=''):
    print(('PASS ' if cond else 'FAIL ') + name + (' — ' + extra if extra else ''))
    if not cond: fails.append(name)

def mklog(i, n=97):
    rows = BL._Rows()
    for k in range(n):
        rows.append([k * 100, 934 + i, 800, -150, 8388607, -8388608, 450, 3])
    return {'type': 'brew_log', 'v': 3, 'id': i, 'n_samples': n, 'events': [['session_start', 0]], 'samples': rows}

def quiet(fn, *a):
    o = io.StringIO()
    with contextlib.redirect_stdout(o):
        r = fn(*a)
    return r, o.getvalue()

def put(s, log):
    s.add(log)
    n = 1
    while not s.step():
        n += 1
        assert n < 100
    return n

root = tempfile.mkdtemp()
path = os.path.join(root, 'q')
s, _ = quiet(BS.BrewStore, path)
check('empty queue: no head, max_id 0', s.head() is None and s.max_id() == 0)
a, b = mklog(1), mklog(2, 652)
n, _ = quiet(put, s, a)
check('write is split: meta, one block per step, finish', n == 1 + 3 + 1, '%d steps' % n)
quiet(put, s, b)
h = s.head()
check('two shots without a fetch: both kept, oldest first', s.ids() == [1, 2] and h['id'] == 1)
check('rows and metadata come back intact', list(h['samples']) == list(a['samples']) and h['events'] == a['events']
      and {k: v for k, v in h.items() if k != 'samples'} == {k: v for k, v in a.items() if k != 'samples'})
check('ack with an unknown id removes nothing', s.ack(9) is False and s.ids() == [1, 2])
check('late ack of a newer log leaves the oldest', s.ack(2) and s.ids() == [1])
quiet(put, s, b)
check('ack of the head brings the next', s.ack(1) and s.head()['id'] == 2)
check('652 rows intact', list(s.head()['samples']) == list(b['samples']))

s, _ = quiet(BS.BrewStore, path)
check('restart keeps the queue', s.ids() == [2] and s.max_id() == 2)
s.ack(2)
s, _ = quiet(BS.BrewStore, path)
check('restart with an empty queue: ids still continue', s.ids() == [] and s.max_id() == 2)

s.add(mklog(3)); quiet(s.step); quiet(s.step)       # reset mid-write
s._close()
s, _ = quiet(BS.BrewStore, path)
check('reset mid-write: nothing half-written in the queue', s.ids() == [])
for i in (3, 4, 5):
    quiet(put, s, mklog(i))
with open(s._name(3), 'r+b') as f:
    f.truncate(500)
with open(s._name(4), 'wb') as f:
    f.write(b'\xff\x00garbage\n')
s, _ = quiet(BS.BrewStore, path)
h, out = quiet(s.head)
check('short and broken files are skipped and printed', h['id'] == 5 and s.ids() == [5]
      and out.count('unreadable') == 2, out.strip())

real = BL._Rows.write_block
def full(self, f, i):
    if i == 1: raise OSError(28, 'ENOSPC')
    return real(self, f, i)
BL._Rows.write_block = full
log = mklog(6)
try:
    quiet(put, s, log); err = None
except OSError as e:
    err = e
BL._Rows.write_block = real
check('flash full: OSError, queue unchanged, no tmp left, log still whole', err is not None and s.ids() == [5]
      and not os.path.exists(s._p(BS.TMP)) and len(log['samples']) == 97 and not s.busy())
quiet(put, s, log)
check('the same log can be stored later', s.ids() == [5, 6])

s, _ = quiet(BS.BrewStore, os.path.join(root, 'lim'), 3)
outs = ''.join(quiet(put, s, mklog(i))[1] for i in range(1, 6))
check('upper limit: oldest dropped and printed', s.ids() == [3, 4, 5] and outs.count('dropped oldest') == 2
      and len([x for x in os.listdir(s.path) if x.endswith('.log')]) == 3)

def mkact(i): return dict(mklog(i), kind='short')
s, _ = quiet(BS.BrewStore, os.path.join(root, 'act'), 2)
for log in [mklog(1), mklog(2)] + [mkact(i) for i in range(3, 9)]:
    quiet(put, s, log)
check('actions have their own limit and push out no shot', s.ids() == [1, 2, 5, 6, 7, 8], str(s.ids()))
s, _ = quiet(BS.BrewStore, os.path.join(root, 'act'), 2)
check('restart keeps shots and actions apart, id continues', s.ids() == [1, 2, 5, 6, 7, 8] and s.max_id() == 8
      and s._actions == {5, 6, 7, 8})
order = []
while True:
    log, _ = quiet(s.head)
    if log is None: break
    order.append((log['id'], log.get('kind'))); s.ack(log['id'])
check('shots are sent first, then actions with their kind', order == [(1, None), (2, None)] + [(i, 'short') for i in (5, 6, 7, 8)]
      and not [x for x in os.listdir(s.path) if x.endswith(('.log', '.act'))], str(order))

for log in (mkact(9), mkact(10)):
    quiet(put, s, log)
def full_while_two(self, f, b):
    if len(s._actions) > 1: raise OSError(28)
    return real(self, f, b)
BL._Rows.write_block = full_while_two
_, out = quiet(put, s, mklog(11))
BL._Rows.write_block = real
check('flash full: the oldest action gives its room to the shot', s.ids() == [10, 11] and s._actions == {10}, out.strip())

class T:
    ticks_ms = staticmethod(lambda: 0)
q = BS.BrewQueue(s, T)
_, out = quiet(lambda: [q.put(x) for x in (mklog(12), mklog(13), mkact(14), mklog(15))])
check('RAM full: an action is dropped before a shot', [w['id'] for w in q._waiting] == [12, 13, 15], out.strip())

print('\nRESULT: %d failed' % len(fails)); sys.exit(1 if fails else 0)
