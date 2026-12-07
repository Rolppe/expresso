#!/usr/bin/env python3
"""lepopaine_smoke.py — jaannospaineen purku ja solenoidin viive (LEPOPAINE 7.12.2026).

Tarkistaa:
  1. relayguard.pump_then_solenoid_off: pumppu pois ensin, solenoidi vasta >= 20 ms jalkeen;
     aiemmasta pumpun sammutuksesta odotetaan vain loppu, yli 20 ms sitten -> ei odotusta.
  2. functions._vent_end: EU_VENT-rivi (p0, p, ms, T) ja uuton huippupaineen viritys.
  3. Lahde: functions.py:ssa ja backflush.py:ssa ei ole pumpun ja solenoidin samanaikaista sulkua
     ilman apufunktiota.

    python3 testit/lepopaine_smoke.py       RESULT: <n> failed
"""
import io
import os
import re
import sys
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
PICO = os.path.join(HERE, '..', 'pico')
sys.path.insert(0, PICO)

import relayguard  # noqa: E402

FAILS = []


def check(name, ok, detail=''):
    print('%s %s %s' % ('OK  ' if ok else 'FAIL', name, detail))
    if not ok:
        FAILS.append(name)


class Clock:
    def __init__(self):
        self.ms = 1000
        self.slept = []

    def ticks_ms(self):
        return self.ms

    def ticks_diff(self, a, b):
        return a - b

    def sleep_ms(self, n):
        self.slept.append(n)
        self.ms += n


class Pin:
    def __init__(self, name, log, clock):
        self.name, self.log, self.clock, self.v = name, log, clock, 1

    def value(self, v=None):
        if v is None:
            return self.v
        self.v = v
        self.log.append((self.clock.ms, self.name, v))


# 1. Apufunktio
c = Clock(); log = []
pump, sol = Pin('pump', log, c), Pin('sol', log, c)
relayguard.pump_then_solenoid_off(pump, sol, c)
check('1a pumppu pois ensin', log[0][1:] == ('pump', 0), log)
check('1b solenoidi 20 ms pumpun jalkeen', log[1][1:] == ('sol', 0) and log[1][0] - log[0][0] >= 20, log)

c = Clock(); log = []
pump, sol = Pin('pump', log, c), Pin('sol', log, c)
t_off = c.ms; c.ms += 8
relayguard.pump_then_solenoid_off(pump, sol, c, t_off)
check('1c aiemmasta sammutuksesta vain loppu (12 ms)', c.slept == [12], c.slept)

c = Clock(); log = []
pump, sol = Pin('pump', log, c), Pin('sol', log, c)
t_off = c.ms; c.ms += 500
relayguard.pump_then_solenoid_off(pump, sol, c, t_off)
check('1d yli 20 ms sitten -> ei odotusta', c.slept == [] and sol.v == 0, c.slept)

# 2. _vent_end
import functions  # noqa: E402


class BD:
    boiler_temperature = 98.4
    shot_peak_armed = False


bd = BD(); c = Clock(); t0 = c.ms; c.ms += 140
buf = io.StringIO()
with redirect_stdout(buf):
    functions._vent_end(bd, c, 7.02, t0, 1.85)
line = buf.getvalue().strip()
check('2a EU_VENT-rivi', line == 'EU_VENT p0=7.02 p=1.85 ms=140 T=98.4', line)
check('2b huippu viritetty purun jalkeen', bd.shot_peak_armed is True)

# 3. Lahde
for fn in ('functions.py', 'backflush.py'):
    src = open(os.path.join(PICO, fn)).read()
    bad = re.findall(r'RELAY_PUMP\.value\(0\)[;\s]*RELAY_SOLENOID\.value\(0\)', src) + \
        re.findall(r'RELAY_SOLENOID\.value\(0\)[;\s]*RELAY_PUMP\.value\(0\)', src)
    check('3 %s: ei samanaikaista sulkua ilman viivetta' % fn, not bad, bad)

print('RESULT: %d failed' % len(FAILS))
sys.exit(1 if FAILS else 0)
