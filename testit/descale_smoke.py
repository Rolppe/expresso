#!/usr/bin/env python3
"""descale_smoke.py — kalkinpoisto-ohjelma (pico/descale.py) valelaitteilla, oikea BrewData ja relevartio.

Simulaatio: ei todista pulssien vesimäärää eikä lämpötilaa laitteella.

    python3 testit/descale_smoke.py       RESULT: <n> failed
"""

import ast
import asyncio
import os
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'pico'))

sys.modules.setdefault('devsafe', types.SimpleNamespace(feed=lambda: None))
import classes              # noqa: E402
import commands             # noqa: E402
import descale as D         # noqa: E402
import preset               # noqa: E402
import relayguard as G      # noqa: E402

ACID_N, RINSE_N = D.ACID[1], D.RINSES[0][1]
TOTAL_N = ACID_N + sum(r[1] for r in D.RINSES)


class Pin:
    IN, OUT, PULL_DOWN = 0, 1, 2
    def __init__(self, n=None, mode=None, pull=None, value=0): self.v = value
    def value(self, v=None):
        if v is None: return self.v
        self.v = 1 if v else 0


class Rig:
    """Clock, machine and user. user(rig) runs on every step and may turn the brew switch."""
    def __init__(self, path, user):
        self.ms, self.path, self.user = 0, path, user
        self.bar, self.pulses, self.modes, self.dry = 0.0, [], [], 0
        self.confirms, self.temp, self.cool_rate, self.first_pulse_temp = 0, 48.0, 0.0, None
        sensor = types.SimpleNamespace(read_temperature=lambda: self.temp, c1_active=lambda: False,
                                       c1_temperature=lambda: None, c1_ms=lambda: None)
        ps = types.SimpleNamespace(gain=1.0, offset=0.0, get_pressure=lambda: self.bar,
                                   pressure_sensor=types.SimpleNamespace(read_u16=lambda: 0))
        self.bd = classes.BrewData(Pin, None, preset.PINS, preset.TARGET_TEMPERATURES, preset.FEATURES,
                                   None, sensor, ps, utime=self)
        self.bd.relay_guard.read_pressure = lambda: (self.bar, self.bar)
        self.pump, self.sol, self.heater = self.bd.get_relays()
        self.sw = self.bd.get_switches()[0]
        self.targets = set()
        self.thermostat = types.SimpleNamespace(run=self.thermo)
        self.pump_prev = 0

    # utime
    def ticks_ms(self): return self.ms
    def ticks_us(self): return self.ms * 1000
    def ticks_diff(self, a, b): return a - b
    def ticks_add(self, a, b): return a + b
    def sleep_us(self, us): pass

    def sleep_ms(self, ms):      # utime.sleep_ms: blocking, used by pump_then_solenoid_off
        self.ms += ms

    def thermo(self):
        if self.bd.mode.startswith('DESCALE_'):
            self.targets.add(self.bd.get_target_temperature())
        self.heater.value(1)

    async def step(self, ms):    # asyncio.sleep_ms
        self.ms += ms
        self.temp -= self.cool_rate * ms / 60000     # C/min
        self.bd.relay_guard.poll()
        p = self.pump.value()
        if p and not self.pump_prev:
            self.pulses.append(self.bd.mode)
            if self.first_pulse_temp is None:
                self.first_pulse_temp = self.temp
        self.pump_prev = p
        if p and not self.sol.value():
            self.dry += 1
        if not self.modes or self.modes[-1] != self.bd.mode:
            self.modes.append(self.bd.mode)
        self.user(self)
        if self.ms > 4 * 3600 * 1000:
            raise RuntimeError('ohjelma ei paattynyt')

    def run(self, rinse_only=False):
        aio = types.SimpleNamespace(sleep_ms=self.step)
        return asyncio.run(D.descale_run(self.bd, self.thermostat, self, aio, rinse_only, self.path))

    def all_off(self):
        return not (self.pump.value() or self.sol.value() or self.heater.value()) and self.bd.is_idle()


def confirming(r):
    """User who fills the tank and toggles the switch off -> on for every phase."""
    m = r.bd.mode
    if m.startswith('DESCALE_WAIT_'):
        if r.sw.v and getattr(r, 'seen', None) != m:
            r.sw.v = 0
        elif not r.sw.v:
            r.sw.v, r.seen = 1, m
            r.confirms += 1
    elif m == 'DESCALE_END':
        r.sw.v = 0


def after_pulses(n, action):
    def user(r):
        if len(r.pulses) >= n and r.bd.mode != 'DESCALE_END':
            action(r)
        else:
            confirming(r)
    return user


def branch_taken(src, call, acid, switch, water=False):
    """Evaluates the real if/elif conditions of main.py that lead to the call `call`: would it run?"""
    chains = []

    def walk(node, conds):
        if isinstance(node, ast.If):
            for n in node.body: walk(n, conds + [(node.test, True)])
            for n in node.orelse: walk(n, conds + [(node.test, False)])
            return
        if isinstance(node, ast.Call) and getattr(node.func, 'id', None) == call:
            chains.append(conds)
        for n in ast.iter_child_nodes(node): walk(n, conds)

    walk(ast.parse(src), [])
    on, off = types.SimpleNamespace(value=lambda: 1), types.SimpleNamespace(value=lambda: 0)
    env = {'brew_data': types.SimpleNamespace(acid_left=acid, throttle_set=0), 'getattr': getattr,
           'SWITCH_BREW': on if switch else off, 'SWITCH_WATER': on if water else off, 'SWITCH_STEAM': off,
           'test_shot_seconds': None if switch else 5, 'kswp_req': None if switch else (3, [1])}
    return [all(bool(eval(compile(ast.Expression(t), 'main.py', 'eval'), env)) == want for t, want in c)
            for c in chains]


def main():
    fails = []

    def check(name, cond, extra=''):
        print(('ok   ' if cond else 'FAIL ') + name + (' — ' + str(extra) if not cond else ''))
        if not cond:
            fails.append(name)

    tmp = tempfile.TemporaryDirectory()
    path = os.path.join(tmp.name, 'descale_state.json')

    # A. full programme
    r = Rig(path, confirming)
    reason = r.run()
    check('A1 koko ohjelma: done', reason == 'done', reason)
    check('A2 pulssit vaiheittain', [r.pulses.count('DESCALE_' + p[0]) for p in (D.ACID,) + D.RINSES]
          == [p[1] for p in (D.ACID,) + D.RINSES] and len(r.pulses) == TOTAL_N, len(r.pulses))
    check('A3 jokainen vaihe kuitattiin kytkimesta', r.confirms == 3, r.confirms)
    check('A4 tavoite vain %d C' % D.DESCALE_TEMP_C, r.targets == {D.DESCALE_TEMP_C}, r.targets)
    check('A5 pumppu ei kay venttiili kiinni', r.dry == 0, r.dry)
    check('A6 lopuksi releet pois, IDLE', r.all_off(), r.bd.mode)
    check('A7 happolippu poistui', D.load_acid_left(path) is False)
    check('A8 tauko katkaisee vartion kayntijakson',
          min(p[3] for p in (D.ACID,) + D.RINSES) > G.PUMP_RUN_GAP_MS)

    # B. nothing starts without a person at the machine
    r = Rig(path, lambda r: None)
    reason = r.run()
    check('B1 ei kuittausta: timeout, ei pulsseja', reason == 'timeout' and not r.pulses, (reason, r.pulses))
    check('B2 lippu ei noussut ennen happoa', D.load_acid_left(path) is False)

    def on_until_end(r):
        if r.bd.mode == 'DESCALE_END':
            r.sw.v = 0
    r = Rig(path, on_until_end)
    r.sw.v = 1
    reason = r.run()
    check('B3 kytkin valmiiksi paalla ei kay kuittauksesta', reason == 'timeout' and not r.pulses, reason)

    # C. aborts during acid; the flag stays and the next run only rinses
    def switch_off(r): r.sw.v = 0
    def blocked(r): r.bar = D.BLOCKED_BAR
    def dev_safe(r): r.bd.dev_safe = True
    for tag, action, want in (('C1 kytkin', switch_off, 'switch'), ('C2 tukos', blocked, 'blocked'),
                              ('C3 dev_safe', dev_safe, 'devsafe')):
        D.save_acid_left(False, path)
        r = Rig(path, after_pulses(3, action))
        t_reason = r.run()
        check(tag + ': ' + want, t_reason == want, t_reason)
        check(tag + ': pumppu seis heti, releet pois', len(r.pulses) == 3 and r.all_off(), (len(r.pulses), r.bd.mode))
        check(tag + ': happolippu jai', D.load_acid_left(path) is True)

    def guard_cut(r): r.pump.value(0)
    D.save_acid_left(False, path)
    r = Rig(path, after_pulses(2, guard_cut))
    reason = r.run()
    check('C4 vartio katkaisi pumpun: pump', reason == 'pump' and r.all_off(), reason)

    r = Rig(path, confirming)
    reason = r.run()
    check('C5 seuraava ajo vain huuhtelee', reason == 'done' and len(r.pulses) == TOTAL_N - ACID_N
          and 'DESCALE_ACID' not in r.modes, (reason, len(r.pulses)))
    check('C6 lippu poistui huuhtelun jalkeen', D.load_acid_left(path) is False)

    # D. an aborted rinse keeps the flag
    D.save_acid_left(True, path)
    r = Rig(path, after_pulses(RINSE_N + 1, switch_off))
    reason = r.run()
    check('D1 huuhtelun keskeytys jattaa lipun', reason == 'switch' and D.load_acid_left(path) is True, reason)

    # E. the flag cannot be written: no acid is pumped
    r = Rig(os.path.join(tmp.name, 'puuttuu', 'x.json'), confirming)
    reason = r.run()
    check('E1 lippu ei tallennu: state, ei pulsseja', reason == 'state' and not r.pulses, reason)

    # G. a hot boiler cools before the acid; the switch is not asked for before that
    D.save_acid_left(False, path)
    r = Rig(path, confirming)
    r.temp, r.cool_rate = 95.0, 1.0
    reason = r.run()
    waits = [m for m in r.modes if m.startswith('DESCALE_')]
    check('G1 kuuma kattila: done', reason == 'done', reason)
    check('G2 jaahdytys ennen kuittausta', waits[:2] == ['DESCALE_COOL', 'DESCALE_WAIT_ACID'], waits[:3])
    check('G3 happo vasta <= %d C' % D.ACID_MAX_C, r.first_pulse_temp <= D.ACID_MAX_C, r.first_pulse_temp)
    check('G4 tavoite jaahdytyksessa %d C' % D.DESCALE_TEMP_C, r.targets == {D.DESCALE_TEMP_C}, r.targets)
    r = Rig(path, confirming)
    r.temp = 200.0                      # TemperatureSensor: permanent fault
    reason = r.run()
    check('G5 ei jaahdy tai anturivika: hot, ei pulsseja', reason == 'hot' and not r.pulses and r.all_off()
          and D.load_acid_left(path) is False, (reason, len(r.pulses)))
    r = Rig(path, dev_safe)
    r.temp = 95.0
    reason = r.run()
    check('G6 dev_safe keskeyttaa jaahdytyksen', reason == 'devsafe' and not r.pulses, reason)
    D.save_acid_left(True, path)
    r = Rig(path, confirming)
    r.temp = 95.0
    reason = r.run()
    check('G7 pelkka huuhtelu ei odota jaahtymista', reason == 'done' and 'DESCALE_COOL' not in r.modes, reason)

    # H. warning flag in BrewData, and main.py reads it at boot before anything heats
    r = Rig(path, after_pulses(3, switch_off))
    D.save_acid_left(False, path)
    r.run()
    check('H1 keskeytys: acid_left paalla', r.bd.acid_left is True)
    r.sw.v = 0
    r.user = confirming
    r.run()
    check('H2 huuhtelu: acid_left pois', r.bd.acid_left is False)
    with open(os.path.join(HERE, '..', 'pico', 'main.py')) as f:
        src = f.read()
    order = [src.find(s) for s in ('brew_data.acid_left = load_acid_left()', "print('ACID_LEFT",
                                   'await run_backflush(', 'await fast_heatup(', 'if brew_data.acid_left:\n            LED')]
    check('H3 main.py: varoitus ennen lammitysta, LED silmukassa', -1 not in order and order == sorted(order), order)

    # J. acid in the boiler: neither the backflush at boot nor any shot starts
    check('J1 pesu: vain ilman happoa', branch_taken(src, 'run_backflush', False, True) == [True]
          and branch_taken(src, 'run_backflush', True, True) == [False])
    check('J2 uuttokytkin: vain ilman happoa', branch_taken(src, 'run_shot', False, True) == [True, False]
          and branch_taken(src, 'run_shot', True, True) == [False, False])
    check('J3 tshot: vain ilman happoa', branch_taken(src, 'run_shot', False, False) == [False, True]
          and branch_taken(src, 'run_shot', True, False) == [False, False])
    check('J4 kswp: vain ilman happoa', branch_taken(src, 'throttle_set_run', False, False) == [False, True]
          and branch_taken(src, 'throttle_set_run', True, False) == [False, False])
    check('J5 kuumavesikytkin: vain ilman happoa', branch_taken(src, 'hot_water_run', False, False, True) == [True]
          and branch_taken(src, 'hot_water_run', True, False, True) == [False])

    # F. commands
    bd = Rig(path, confirming).bd
    commands.handle_command(bd, 'descale')
    check('F1 descale', bd.take_descale_request() == 'full' and bd.take_descale_request() is None)
    commands.handle_command(bd, 'descale:rinse')
    check('F2 descale:rinse', bd.take_descale_request() == 'rinse')
    bd.dev_safe = True
    commands.handle_command(bd, 'descale')
    check('F3 dev_safe hylkaa', bd.take_descale_request() is None)

    tmp.cleanup()
    print('RESULT: %d failed' % len(fails))
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
