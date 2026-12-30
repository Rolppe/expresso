#!/usr/bin/env python3
"""hsweep_smoke.py — vaihepyyhkäisy harvoilla iskuilla, vsweep:h<reps> (V-3601, T19).

Virtuaalikello ja laitteen sijaiset vsweep_smokesta; iskumalli on oma: isku syntyy, kun rele on päällä nousevan
puolijakson alkavassa nollakohdassa Z, ja paine nousee ja väreilee viiveellä L. `shift` siirtää viivettä vain harvoilla
iskuilla (edellinen isku yli 30 ms sitten): juuri tämä epäily mitataan. Odotus D = −shift.

    python3 testit/hsweep_smoke.py       RESULT: <n> failed
"""
import asyncio
import math
import random
import sys
from contextlib import redirect_stdout

import vsweep_smoke as V
import hsweep as H
import hsweep_analyysi as HA
from verkkokello import Verkkokello

F, U = V.F, V.U
T = 1e6 / V.F_MAINS
LAG = 20800          # Z -> väreilyn huippu: täydellä syklillä kello asettuu niin, että lohko on 8,5–18,7 ms


class Plant:
    def __init__(self, pump, solenoid, shift=0, delta=0.36, bump=0.5, tau=2.0, dead=False, seed=1, noise=0.03):
        self.pump, self.shift, self.delta, self.bump, self.tau, self.dead = pump, shift, delta, bump, tau, dead
        self.p, self.last, self.k, self.on_at, self.z_last, self.act = 0.0, 0, 1, None, -10**9, []
        self.rnd, self.noise = random.Random(seed), noise     # raakanäytteen kohina, sd (bar)
        self.fire_peak = 0.0
        pump.hook = solenoid.hook = lambda: self.advance(U.us)

    def advance(self, now):
        while self.k * T <= now:
            z = self.k * T
            self.k += 1
            if self.pump.v and self.on_at is None: self.on_at = z
            if self.pump.v and not self.dead and z - self.on_at > 1.2e6:
                self.act.append((z, LAG + (self.shift if z - self.z_last > 30000 else 0)))
                self.z_last = z
        for s in [s for s in self.act if now - s[0] > s[1] + 10000]:
            self.act.remove(s); self.p += self.delta
        self.p *= math.exp(-(now - self.last) / 1e6 / self.tau)
        self.last = now

    def bar(self, now):
        self.advance(now)
        x = self.p + self.rnd.gauss(0, self.noise)
        for z, lag in self.act:
            a = (now - z - lag) / 20000
            if a > -0.5: x += self.delta * (a + 0.5) + self.bump * 0.5 * (1 + math.cos(2 * math.pi * a))
        return x


def run(reps=3, stall=0, us_per_line=3000, abort_at=None, gain_at=None, freeze=False, **kw):
    """freeze: pidon ikkunat eivät päivitä kelloa, joten act_us − off_us on pelkkä pulssin myöhästyminen. Muuten siinä on
    myös kellon päivitys pulssin ajoituksen jälkeen (400–700 us ilman yhtään pysähdystä); D lasketaan act_us:sta."""
    bd = V.BrewData()
    pl = Plant(bd.pump, bd.solenoid, **kw)
    adc = bd.pressure_sensor.pressure_sensor
    adc.plant, adc.stall_every = pl, stall
    pl.last, pl.k = U.us, int(U.us // T) + 1
    t0, read, fired = U.us, adc.read_u16, []

    def read_u16():
        if abort_at and U.us - t0 > abort_at: bd.vsweep_abort = True
        if gain_at and U.us - t0 > gain_at: pl.p = 12.0
        return read()
    adc.read_u16 = read_u16
    val = bd.pump.value

    def value(x=None):
        if x == 1 and pl.p > 7.4 and not bd.pump.v: fired.append(pl.p)
        return val(x)
    bd.pump.value = value
    out = V.SlowOut(us_per_line)
    close = Verkkokello.iq_close

    def frozen(self, t, learn=True, **k):
        if not learn: return close(self, t, learn=False, **k)
        self.iq_n = 0
    if freeze: Verkkokello.iq_close = frozen
    try:
        with redirect_stdout(out): asyncio.run(H.pressure_sparse_sweep_run(bd, U, V.Asyncio(), reps))
    finally: Verkkokello.iq_close = close
    return bd, out.getvalue(), max(fired or [0]), (U.us - t0) / 1e6


def main():
    failed = []

    def check(name, ok, info=''):
        print('%s %s %s' % ('PASS' if ok else 'FAIL', name, info))
        if not ok: failed.append(name)

    for shift in (0, 5000, -5000):
        bd, out, fire, dur = run(shift=shift)
        rows, end = HA.parse(out), V.field(out, 'HSWEEP_END', 'reason')
        a = HA.analyse(rows)
        n = 'siirto %+d ms' % (shift // 1000)
        check(n + ': 66 koetta, alle 1 min', end == 'ok' and len(rows) == 66 and dur < 60, '%s %d %.0f s' % (end, len(rows), dur))
        check(n + ': D', a['valid'] and abs(a['D'] + shift / 1000) <= (1.0 if shift == 0 else 1.5), a)
        check(n + ': paine alle 9,5 bar pulssin alkaessa', fire < 9.5, '%.2f' % fire)
        check(n + ': releet pois', bd.pump.v == 0 and bd.solenoid.v == 0)
        print('   ', next((l for l in out.splitlines() if l.startswith('HSWEEP_RISE')), ''), '|', out.splitlines()[-1], '|', HA.verdict(a))

    bd, out, _, _ = run(dead=True)
    check('pumppu ei iske: ei tulosta', V.field(out, 'HSWEEP_END', 'reason') in ('noreach', 'timeout') and not HA.parse(out)
          and bd.pump.v == 0, out.splitlines()[-1])
    noise = [dict(cond=c, act_us=c * 1000.0, dp=0.01 * (c % 3), T_us=20000.0) for c in range(22)] * 3
    check('iskut eivät erotu: ei ratkaise', not HA.analyse(noise)['valid'], HA.verdict(HA.analyse(noise)))

    bd, out, _, _ = run(reps=1, stall=211, freeze=True)
    rows = HA.parse(out)
    err = max((abs((r['act_us'] - r['off_us'] + 10000) % r['T_us'] - 10000) for r in rows), default=99999)
    check('pysähdykset: myöhästyneet uusitaan', int(V.field(out, 'HSWEEP_END', 'late') or 0) > 0 and len(rows) == 22
          and err <= F.VSWEEP_LATE_MAX_US, '%s err=%.0f us' % (out.splitlines()[-1], err))

    bd, out, _, _ = run(abort_at=8e6)
    check('stop sammuttaa', V.field(out, 'HSWEEP_END', 'reason') not in ('ok', 'error') and bd.pump.v == 0 and bd.solenoid.v == 0, out.splitlines()[-1])
    bd, out, _, _ = run(gain_at=8e6)
    check('ylipaine sammuttaa', V.field(out, 'HSWEEP_END', 'reason') == 'overpressure' and bd.pump.v == 0, out.splitlines()[-1])
    # Ajo 1 (31.12.2026): tavoite 8,8 bar katkesi ylipaineeseen. Iskun koko 0,45 ja raakakohina 0,4 bar toistavat sen
    over, target = {}, H.HS_TARGET_BAR
    try:
        for tgt in (8.8, target):
            H.HS_TARGET_BAR = tgt
            ends = [V.field(run(delta=0.45, noise=0.4, seed=s)[1], 'HSWEEP_END', 'reason') for s in range(1, 7)]
            over[tgt] = ends.count('overpressure')
    finally: H.HS_TARGET_BAR = target
    check('raakakohina: tavoite 8,8 katkeaa, nykyinen ei', over[8.8] > 0 and over[target] == 0, over)
    print('RESULT: %d failed' % len(failed))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
