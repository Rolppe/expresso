# ============================================================================
# BREW LOG STORE (flash queue of unacked shots) — V-4904
# ============================================================================
# One file per shot, oldest first, removed only by an ack that names its id. File: one JSON line (the log
# without its rows), then the rows as int32 blocks (32 B/row, at most about 21 KB).
# A flash write stalls the other core, so the caller decides when to call step(): never during a shot or
# with the pump relay on. Until step() returns True the log lives only in the caller's RAM.

import json
import os

from brew_logger import _Rows

DIR = 'brewlog'
MAX_LOGS = 8                # worst case about 170 KB; the free flash has not been measured yet
REST_MS = 3000              # pump and core 1 executor idle this long before the queue touches the flash
MAX_WAITING = 3             # finished logs held in RAM while they cannot be written
SUFFIX = '.log'
TMP = 'write.tmp'
BAD = 'last.bad'            # the latest unreadable file is kept for diagnosis, older ones are replaced
LAST_ID = 'last_id'


class BrewStore:
    def __init__(self, path=DIR, max_logs=MAX_LOGS):
        self.path = path
        self.max_logs = max_logs
        self._ids = []
        self._last_id = 0
        self._log = None        # being written
        self._f = None
        self._block = 0
        self._scan()

    def _p(self, name):
        return self.path + '/' + name

    def _name(self, log_id):
        return self._p('%05d%s' % (log_id, SUFFIX))

    def _scan(self):
        try:
            os.mkdir(self.path)
        except OSError:
            pass                # already there; a real failure shows in listdir
        try:
            names = os.listdir(self.path)
        except OSError as e:
            print('BREW_STORE scan failed: %r' % (e,))
            return
        for name in names:
            if name.endswith(SUFFIX):
                try:
                    self._ids.append(int(name[:-len(SUFFIX)]))
                except ValueError:
                    print('BREW_STORE skip %s' % name)
        self._ids.sort()
        try:
            with open(self._p(LAST_ID)) as f:
                self._last_id = int(f.read())
        except (OSError, ValueError):
            pass
        if self._ids:
            self._last_id = max(self._last_id, self._ids[-1])
        print('BREW_STORE logs=%d last_id=%d' % (len(self._ids), self._last_id))

    def ids(self):
        return list(self._ids)

    def max_id(self):
        """Largest id ever stored, acked ones included: the logger continues from it, so the app never
        sees one id on two shots."""
        return self._last_id

    def busy(self):
        return self._log is not None

    def add(self, log):
        """Start storing a log. step() does the writing."""
        if self._log is not None:
            raise RuntimeError('store busy')
        self._log = log
        self._block = 0

    def step(self):
        """Write one piece. True when the log is safely in the queue. OSError (flash full) or MemoryError: nothing is
        queued, the tmp file is gone and the caller still has the log."""
        log = self._log
        if log is None:
            return False
        try:
            if self._f is None:
                self._f = open(self._p(TMP), 'wb')
                meta = {k: v for k, v in log.items() if k != 'samples'}
                self._f.write(json.dumps(meta).encode() + b'\n')
                return False
            if log['samples'].write_block(self._f, self._block):
                self._block += 1
                return False
            self._close()
            with open(self._p(LAST_ID + '.tmp'), 'w') as f:
                f.write(str(log['id']))
            os.rename(self._p(LAST_ID + '.tmp'), self._p(LAST_ID))
            os.rename(self._p(TMP), self._name(log['id']))
        except (OSError, MemoryError):
            self._log = None
            try:
                self._close()
            except OSError:
                pass
            self._remove(self._p(TMP))
            raise
        self._log = None
        self._last_id = log['id']
        self._ids.append(log['id'])
        print('BREW_STORE stored id=%d logs=%d' % (log['id'], len(self._ids)))
        while len(self._ids) > self.max_logs:
            old = self._ids.pop(0)
            self._remove(self._name(old))
            print('BREW_STORE full: dropped oldest id=%d' % old)
        return True

    def head(self):
        """The oldest readable log, or None. Reads flash: not during a shot."""
        while self._ids:
            log_id = self._ids[0]
            try:
                with open(self._name(log_id), 'rb') as f:
                    log = json.loads(f.readline())
                    if log['id'] != log_id:
                        raise ValueError('id %s' % log['id'])
                    rows = _Rows(log['n_samples'])
                    rows.read_from(f, log['n_samples'])
                log['samples'] = rows
                return log
            except (OSError, ValueError, KeyError, TypeError) as e:
                print('BREW_STORE unreadable id=%d: %r' % (log_id, e))
                self._ids.pop(0)
                try:
                    os.rename(self._name(log_id), self._p(BAD))
                except OSError:
                    pass
        return None

    def ack(self, log_id):
        """Remove the log with this id. False if the queue does not have it."""
        if log_id not in self._ids:
            return False
        self._ids.remove(log_id)
        self._remove(self._name(log_id))
        return True

    def _close(self):
        f, self._f = self._f, None
        if f is not None:
            f.close()

    def _remove(self, path):
        try:
            os.remove(path)
        except OSError:
            pass


class BrewQueue:
    """Finished logs from the logger to the flash and from there, oldest first, to brew_data.pending_brew_log,
    which BLE, Wi-Fi and brew_log? send. All flash work is here and only at rest. An ack only sets
    brew_data.brew_log_acked, so an ack during a shot removes its file after the shot."""

    def __init__(self, store, utime):
        self.store = store
        self.utime = utime
        self._waiting = []      # finished logs not in the flash yet, oldest first
        self._full = False      # the last write failed: serve from RAM until an ack or a new log
        self._rest_since = None

    def put(self, log):
        self._waiting.append(log)
        self._full = False
        if len(self._waiting) > MAX_WAITING:
            # Never the first one while it is being written or sent
            print('BREW_STORE RAM full: dropped id=%d' % self._waiting.pop(1)['id'])

    def _at_rest(self, bd):
        # The phase-controlled pump is off between mains cycles, so one zero is not rest
        diag = getattr(bd, 'diag', None)
        tsens = getattr(bd, 'temperature_sensor', None)
        if (bd.brew_logger.is_active() or bd.RELAY_PUMP.value() or (diag is not None and diag.quiet) or
                (tsens is not None and tsens.c1_executing())):
            self._rest_since = None
            return False
        now = self.utime.ticks_ms()
        if self._rest_since is None:
            self._rest_since = now
        return self.utime.ticks_diff(now, self._rest_since) >= REST_MS

    def step(self, bd):
        """One piece of flash work: write, then ack, then load the next log to send."""
        if not self._at_rest(bd):
            return
        if self._waiting and not self._full:
            if not self.store.busy():
                self.store.add(self._waiting[0])
            try:
                if self.store.step():
                    self._waiting.pop(0)
            except (OSError, MemoryError) as e:
                self._full = True
                print('BREW_STORE write failed, log stays in RAM: %r' % (e,))
        elif bd.brew_log_acked is not None:
            log_id = bd.brew_log_acked
            bd.brew_log_acked = None
            self.store.ack(log_id)
            self._waiting = [w for w in self._waiting if w['id'] != log_id]
            self._full = False
        elif bd.pending_brew_log is None:
            try:
                log = self.store.head()
            except MemoryError as e:
                self._rest_since = None     # try again after a new rest period, not every 30 ms
                print('BREW_STORE load failed: %r' % (e,))
                return
            if log is None and self._waiting:
                log = self._waiting[0]
            if log is not None:
                bd.pending_brew_log = log
                bd.brew_log_tx_reset = True
                bd.brew_log_send_requested = True
