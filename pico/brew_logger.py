# ============================================================================
# BREW SESSION LOGGER (on-device, RAM only) — EXPRESSO-UUTTOLOKI 5.10.2026
# ============================================================================
# Port of the August 2026 brew_logger (phone files/firmware/brew_logger.py, 10.8.2026) to the current
# firmware, so every real shot reaches the app's brew_shots.jsonl again (KAYTTAJAN-TIEDOT luku 7). The
# app is unchanged, so the export keeps the August v3 format byte for byte:
#   row = [t_ms, T_x10, P_x100, F_x100, hx_a_raw, hx_b_raw, W_x10, flags], flags bit0 pump, bit1 heater
#   events = [[name, t_ms], ...], session_start / phase_<NAME> / log_stop / session_end
# Differences from August, all for this firmware:
# - No pump edge events: the phase-controlled pump switches every mains cycle, which would put thousands
#   of edges into the meta JSON (August already dropped heater edges for that reason, L6 MemoryError).
#   The relay state stays in every row's flags. Events are capped at MAX_EVENTS.
# - Sampling runs from the BLE task (brew_log_service), not inside the shot loops, so the approved control
#   loops keep their timing. Rows carry their own t_ms, so a missed 100 ms slot is a gap, not a shift.
# - export_dict hands its lists over instead of deep-copying them: the copy doubled the peak heap.
# - print instead of debug_log, which this firmware does not have.
# - Rows are ints in array blocks (_Rows), not a list of lists: see ROWS_PER_BLOCK.

from array import array

MAX_SESSION_MS = 65000      # hard cap on a session (pre + brew + soft release)
MIN_SESSION_MS = 15000      # a shorter brew-switch run is not a shot: logged with kind 'short'
MIN_ACTION_MS = 500         # shorter than this = nothing to draw: discarded
# A log with a 'kind' is an action log: the app lists it under Action logs and asks no weight. A shot has none.
KIND_SHORT = 'short'
KIND_TEST = 'test'
SAMPLE_INTERVAL_MS = 100    # 10 Hz
MAX_EVENTS = 40
# Rows a session can hold (MAX_SESSION_MS at 10 Hz plus the slot at t=0 and one spare). start() reserves
# them all: storage that grows mid-shot needs a free block mid-shot (MemoryError 15.11.2026, shot lost).
MAX_ROWS = MAX_SESSION_MS // SAMPLE_INTERVAL_MS + 2
ROW_INTS = 8
# MicroPython's gc mark stack holds 64 objects. A list of more than 64 row lists overflows it and the
# collector rescans the whole heap: 25 -> 38 ms per collect from about row 64 on (V-3601, 29.12.2026).
# 40 rows per block = 17 objects of 1280 B: far below 64, and no single 21 KB block is needed.
ROWS_PER_BLOCK = 40
# diagnet.DiagNet or None (EXPRESSO-DIAGNET 20.10.2026): main.py sets it; every row also goes to the network
SINK = None

_ST_IDLE = 0
_ST_RECORDING = 1
_ST_READY = 2

# brew_data.mode -> the August phase names the app knows
_PHASES = (
    ('pre-infusion', 'PRE_INFUSION'),
    ('brew loop', 'BREW'),
    ('soft pressure release', 'SOFT_RELEASE'),
)


def phase_of(mode):
    for prefix, name in _PHASES:
        if mode.startswith(prefix):
            return name
    return None


class _Rows:
    """Sample rows in fixed int blocks. Reads like a list of rows: len(), [i], [a:b] and iteration."""

    def __init__(self, reserve=0):
        self._blocks = []
        self._n = 0
        try:
            while len(self._blocks) * ROWS_PER_BLOCK < reserve:
                self._add_block()
        except MemoryError:
            pass                # heap too tight to reserve it all: append() adds the rest, the shot records

    def _add_block(self):
        self._blocks.append(array('i', bytes(4 * ROW_INTS * ROWS_PER_BLOCK)))

    def append(self, row):
        b, k = divmod(self._n, ROWS_PER_BLOCK)
        if b == len(self._blocks):
            self._add_block()
        block = self._blocks[b]
        k *= ROW_INTS
        for v in row:
            block[k] = v
            k += 1
        self._n += 1

    def trim(self):
        """Free the reserved blocks no row reached."""
        del self._blocks[(self._n + ROWS_PER_BLOCK - 1) // ROWS_PER_BLOCK:]

    def write_block(self, f, b):
        """Write block b to a binary file. False when there is no such block (all rows written)."""
        n = min(self._n - b * ROWS_PER_BLOCK, ROWS_PER_BLOCK)
        if n <= 0:
            return False
        f.write(memoryview(self._blocks[b])[:n * ROW_INTS])
        return True

    def read_from(self, f, n):
        """Fill an empty _Rows with n rows written by write_block. ValueError if the file is short."""
        for b in range((n + ROWS_PER_BLOCK - 1) // ROWS_PER_BLOCK):
            if b == len(self._blocks):
                self._add_block()
            k = min(n - self._n, ROWS_PER_BLOCK)
            if f.readinto(memoryview(self._blocks[b])[:k * ROW_INTS]) != 4 * ROW_INTS * k:
                raise ValueError('short file')
            self._n += k

    def __len__(self):
        return self._n

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [self[j] for j in range(*i.indices(self._n))]
        if i < 0:
            i += self._n
        if not 0 <= i < self._n:
            raise IndexError('row')
        b, k = divmod(i, ROWS_PER_BLOCK)
        k *= ROW_INTS
        return list(self._blocks[b][k:k + ROW_INTS])


class BrewSessionLogger:
    def __init__(self, utime, last_id=0):
        self.utime = utime
        self._state = _ST_IDLE
        self._t0 = 0
        self._next_sample = 0
        self._samples = _Rows()
        self._events = []
        self._truncated = False
        self._id = last_id      # brew_store's largest id: a reboot must not reuse one
        self._phase = None
        self._w0 = None
        self._scale_at_end_g = 0.0
        self._scale_meta = None
        self._kind = None

    def start(self, now, weight_g=None, scale_meta=None, kind=None):
        """New shot (brew switch on). Finished shots are in brew_store.BrewQueue."""
        self._id = (self._id + 1) & 0xFFFF or 1
        self._t0 = now
        self._samples = None    # drop the old rows before reserving the new ones
        try:
            import gc
            gc.collect()
        except ImportError:
            pass
        self._samples = _Rows(MAX_ROWS)
        self._events = [['session_start', 0]]
        self._truncated = False
        self._next_sample = now
        self._phase = None
        self._w0 = weight_g     # session tare: W in the rows is weight minus this
        self._scale_at_end_g = 0.0
        self._scale_meta = scale_meta
        self._kind = kind
        self._state = _ST_RECORDING
        print('BREW_LOG start id=%d v=3' % self._id)
        if SINK is not None:
            SINK.shot_start()

    def _event(self, name, t_ms):
        if len(self._events) < MAX_EVENTS:
            self._events.append([name, t_ms])

    def session_weight(self, weight_g):
        if weight_g is None:
            return 0.0
        return weight_g - (self._w0 if self._w0 is not None else weight_g)

    def tick(self, now, temp_c, press_bar, flow_g_s, weight_g, pump_on, heater_on, hx_a=0, hx_b=0, mode=None):
        """Call often while a shot runs; samples at 10 Hz. Returns True when the session just became READY
        (MAX_SESSION_MS reached)."""
        if self._state != _ST_RECORDING:
            return False
        if self._w0 is None and weight_g is not None:
            self._w0 = weight_g
        t_ms = self._rel_ms(now)
        if t_ms >= MAX_SESSION_MS:
            self._truncated = True
            return self._finalize(now, weight_g, 'max')
        if mode is not None:
            phase = phase_of(mode)
            if phase is not None and phase != self._phase:
                self._phase = phase
                self._event('phase_' + phase, t_ms)
        # Slots on a 100 ms grid from the start, not 100 ms after the last sample: called every ~30 ms,
        # the latter gave 120 ms rows (8.3 Hz, smoke 5.10.2026). A late call takes the slot it is in and
        # skips the ones it missed.
        if self.utime.ticks_diff(now, self._next_sample) >= 0:
            self._next_sample = self.utime.ticks_add(self._next_sample, SAMPLE_INTERVAL_MS)
            while self.utime.ticks_diff(now, self._next_sample) >= 0:
                self._next_sample = self.utime.ticks_add(self._next_sample, SAMPLE_INTERVAL_MS)
            row = [
                t_ms,
                int(round((temp_c or 0.0) * 10.0)),
                int(round((press_bar or 0.0) * 100.0)),
                int(round((flow_g_s or 0.0) * 100.0)),
                int(hx_a),
                int(hx_b),
                int(round(self.session_weight(weight_g) * 10.0)),
                (1 if pump_on else 0) | ((1 if heater_on else 0) << 1),
            ]
            self._samples.append(row)
            if SINK is not None:
                SINK.sample(row)
        return False

    def end_session(self, now, weight_g, reason='spr_end'):
        """Stop logging (before the solenoid dumps the group). True if the session became READY,
        False if it was discarded as too short or was not recording."""
        if self._state != _ST_RECORDING:
            return False
        t_ms = self._rel_ms(now)
        self._event('log_stop', t_ms)
        self._event('log_stop_' + reason, t_ms)
        return self._finalize(now, weight_g, reason)

    def is_active(self):
        return self._state == _ST_RECORDING

    def is_ready(self):
        return self._state == _ST_READY

    def session_id(self):
        return self._id

    def export_dict(self):
        """The brew_log body for BLE. Hands the rows and the event list over and returns to IDLE: the log
        then lives only in brew_data.pending_brew_log until the app acks it."""
        samples, events = self._samples, self._events
        samples.trim()          # in place: the reserved tail goes, no copy of the rows
        out = {
            'type': 'brew_log',
            'v': 3,
            'id': self._id,
            'sample_hz': 10,
            'duration_ms': samples[-1][0] if samples else 0,
            'n_samples': len(samples),
            'n_events': len(events),
            'truncated': self._truncated,
            'scale_at_end_g': round(self._scale_at_end_g, 2),
            'samples': samples,
            'events': events,
        }
        if self._scale_meta is not None:
            out['scale_meta'] = self._scale_meta
        if self._kind is not None:
            out['kind'] = self._kind
        self.abandon()
        return out

    def abandon(self):
        if SINK is not None and self._state == _ST_RECORDING:
            SINK.shot_end('abandon', len(self._samples))
        self._samples = _Rows()
        self._events = []
        self._scale_meta = None
        self._state = _ST_IDLE

    def _rel_ms(self, now):
        d = self.utime.ticks_diff(now, self._t0)
        return d if d > 0 else 0

    def _finalize(self, now, weight_g, reason):
        t_ms = self._rel_ms(now)
        if SINK is not None:
            SINK.shot_end(reason, len(self._samples))
        if t_ms < MIN_ACTION_MS or not len(self._samples):
            print('BREW_LOG discard id=%d t=%d < %d reason=%s' % (self._id, t_ms, MIN_ACTION_MS, reason))
            self._state = _ST_IDLE      # shot_end already went out above
            self.abandon()
            return False
        if self._kind is None and t_ms < MIN_SESSION_MS:
            self._kind = KIND_SHORT
        self._event('session_end', t_ms)
        self._scale_at_end_g = self.session_weight(weight_g)
        self._state = _ST_READY
        print('BREW_LOG ready id=%d n=%d ev=%d trunc=%d end_w=%.1f reason=%s' % (
            self._id, len(self._samples), len(self._events), 1 if self._truncated else 0,
            self._scale_at_end_g, reason))
        return True


def brew_log_service(brew_data, utime):
    """One logger step from the BLE task: a sample while a shot records, the hand-over to the queue
    once the session is READY, and one step of the queue's flash work at rest. Never raises - the log must not take a task down with it."""
    log = getattr(brew_data, 'brew_logger', None)
    if log is None:
        return
    try:
        if log.is_active():
            hx_a = hx_b = 0
            scale = getattr(brew_data, 'tray_scale', None)
            if scale is not None:
                hx_a, hx_b = scale.raw_a, scale.raw_b
            log.tick(utime.ticks_ms(), brew_data.boiler_temperature, brew_data.pressure, brew_data.flow,
                     brew_data.weight, brew_data.RELAY_PUMP.value(), brew_data.RELAY_HEATER.value(),
                     hx_a, hx_b, brew_data.mode)
        if log.is_ready():
            brew_data.brew_queue.put(log.export_dict())
        brew_data.brew_queue.step(brew_data)
    except Exception as e:
        print('BREW_LOG service error: %r' % (e,))
        try:
            log.abandon()
        except Exception:
            pass
