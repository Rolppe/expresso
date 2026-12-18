#!/usr/bin/env python3
"""devt_smoke.py — kehitystila devt:on/off ja bt:off (kayttajan tehtava 18.12.2026: apista paalle pantava
kehitystila, josta brew temperature off / 40-110 C).

Todentaa oikealla BrewData-luokalla ja commands.handle_command:lla:
1. oletus: dev pois, bt:off hylataan, bt 0<x<=150 kuten ennen, tallennus = bt
2. devt:on: bt 40-110 kelpaa, 30 ja 120 hylataan, arvo ei tallennu (get_saved_brew_temperature = vanha)
3. bt:off: Thermostat.run pitaa lammittimen pois IDLE/BREW/WATER-tiloissa kylmallakin kattilalla, STEAM lammittaa
4. bt:<arvo> tai bt:on palauttaa lammityksen; devt:off palauttaa tallennetun bt:n ja nollaa offin
5. telemetria: live_payload kantaa dev/bt_off vain kehitystilassa
6. WiFi-sallilista: devt:, bt:

    python3 testit/devt_smoke.py        RESULT: <n> failed, epanolla paluuarvo jos punaisia
"""

import io
import json
import os
import sys
import types
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
FW = os.environ.get('FW') or os.path.join(HERE, '..', 'pico')
sys.path.insert(0, FW)
clock = [1000]
utime_mod = types.ModuleType('utime')
utime_mod.ticks_ms = lambda: clock[0]
utime_mod.ticks_diff = lambda a, b: a - b
utime_mod.ticks_add = lambda a, b: a + b
sys.modules['utime'] = utime_mod
bluetooth = types.ModuleType('bluetooth')
bluetooth.UUID = lambda x: x
bluetooth.FLAG_READ = 1; bluetooth.FLAG_NOTIFY = 2; bluetooth.FLAG_WRITE = 4
sys.modules['bluetooth'] = bluetooth
mp = types.ModuleType('micropython'); mp.const = lambda x: x
sys.modules['micropython'] = mp

import classes as C           # noqa: E402
import commands as CMD       # noqa: E402
import preset                # noqa: E402
import bluetooth_handler as BH  # noqa: E402
import wifilink              # noqa: E402

FAILED = []


def check(name, ok, info=''):
    print(('ok   ' if ok else 'FAIL ') + name + (('  ' + str(info)) if info else ''))
    if not ok:
        FAILED.append(name)


class UtimeMock:
    ticks_ms = staticmethod(lambda: clock[0])
    ticks_diff = staticmethod(lambda a, b: a - b)
    ticks_add = staticmethod(lambda a, b: a + b)
    sleep_ms = staticmethod(lambda ms: None)


class PinMock:
    IN, OUT, PULL_DOWN = 0, 1, 2

    def __init__(self, pin_num=0, mode=None, pull=None, value=0):
        self.v = value

    def value(self, x=None):
        if x is None:
            return self.v
        self.v = 1 if x else 0


class Sensor:
    def __init__(self, t): self.t = t
    def read_temperature(self): return self.t
    def c1_active(self): return False


class Relay:
    def __init__(self): self.v = 0; self.hist = []
    def value(self, x=None):
        if x is None: return self.v
        self.v = 1 if x else 0; self.hist.append(self.v)


def make(t=60.0):
    sensor = Sensor(t)
    calc = C.HeatingSpeedCalculator(UtimeMock, None)
    bd = C.BrewData(PinMock, None, preset.PINS, preset.TARGET_TEMPERATURES, preset.FEATURES, calc, sensor, None, UtimeMock)
    bd.boiler_temperature = t
    bd.mode = 'IDLE'
    bd.setting_changed = False
    relay = Relay()
    th = C.Thermostat(bd, {}, relay, sensor, UtimeMock)
    return bd, th, relay, sensor


def cmd(bd, c):
    with redirect_stdout(io.StringIO()):
        CMD.handle_command(bd, c)


def heats(th, relay, mode, n=25):
    th.brew_data.mode = mode
    relay.hist = []
    for _ in range(n):
        clock[0] += 200
        with redirect_stdout(io.StringIO()):
            th.run()
    return 1 in relay.hist


# 1. oletus
bd, th, relay, sensor = make()
check('1a. dev pois ja brew_off pois oletuksena', not bd.dev_mode and not bd.brew_off)
cmd(bd, 'bt:off')
check('1b. bt:off hylataan ilman kehitystilaa', not bd.brew_off)
cmd(bd, 'bt:30')
check('1c. bt:30 kelpaa ilman kehitystilaa (0<x<=150 ennallaan) ja tallentuu', bd.brew_temperature == 30 and bd.setting_changed)
cmd(bd, 'bt:151')
check('1d. bt:151 hylataan', bd.brew_temperature == 30)
cmd(bd, 'bt:94')

# 2. devt:on
bd.setting_changed = False
cmd(bd, 'devt:on')
check('2a. devt:on kytkee kehitystilan', bd.dev_mode)
cmd(bd, 'bt:40'); a = bd.brew_temperature
cmd(bd, 'bt:110'); b = bd.brew_temperature
check('2b. bt 40 ja 110 kelpaavat', a == 40 and b == 110, (a, b))
cmd(bd, 'bt:30'); cmd(bd, 'bt:120')
check('2c. bt 30 ja 120 hylataan kehitystilassa', bd.brew_temperature == 110, bd.brew_temperature)
check('2d. kehitystilan bt ei tallennu', bd.get_saved_brew_temperature() == 94 and not bd.setting_changed,
      (bd.get_saved_brew_temperature(), bd.setting_changed))

# 3. bt:off
bd.brew_temperature = 97
cmd(bd, 'bt:off')
check('3a. bt:off kehitystilassa asettaa brew_off', bd.brew_off)
sensor.t = 60.0; bd.boiler_temperature = 60.0
for mode in ('IDLE', 'warming up', 'BREW', 'WATER'):
    check('3b. %s: lammitin pois bt:off-tilassa kylmalla kattilalla' % mode, not heats(th, relay, mode), relay.hist[-3:])
check('3c. STEAM lammittaa edelleen', heats(th, relay, 'STEAM'))

# 4. paluu
cmd(bd, 'bt:on')
check('4a. bt:on poistaa offin ja IDLE lammittaa', not bd.brew_off and heats(th, relay, 'IDLE'))
cmd(bd, 'bt:off'); cmd(bd, 'bt:80')
check('4b. bt:<arvo> poistaa offin', not bd.brew_off and bd.brew_temperature == 80)
cmd(bd, 'bt:off'); cmd(bd, 'devt:off')
check('4c. devt:off nollaa offin ja palauttaa tallennetun bt:n', not bd.dev_mode and not bd.brew_off and bd.brew_temperature == 94,
      (bd.dev_mode, bd.brew_off, bd.brew_temperature))
check('4d. devt:off:n jalkeen saved = bt', bd.get_saved_brew_temperature() == 94)
check('4e. devt:off:n jalkeen IDLE lammittaa', heats(th, relay, 'IDLE'))

# 5. telemetria
p = BH.live_payload(bd)
check('5a. dev-avaimet puuttuvat kehitystilan ulkopuolella', 'dv' not in p, p)
cmd(bd, 'devt:on'); p = BH.live_payload(bd)
check('5b. dv=1 kehitystilassa', p.get('dv') == 1, p)
cmd(bd, 'bt:off'); p = BH.live_payload(bd)
check('5c. dv=2 offissa', p.get('dv') == 2, p)
check('5d. live-paketti (tila cooling down) mahtuu MAX_NOTIFY:yn', len(json.dumps(p)) <= BH.MAX_NOTIFY, len(json.dumps(p)))

# 6. wifi
check('6. wifi-sallilista: devt: ja bt:', 'devt:' in wifilink.ALLOWED_PREFIX and 'bt:' in wifilink.ALLOWED_PREFIX)

print('RESULT: %d failed' % len(FAILED))
sys.exit(1 if FAILED else 0)
