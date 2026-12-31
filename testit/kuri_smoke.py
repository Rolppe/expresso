#!/usr/bin/env python3
"""kuri_smoke.py — kuristimen saatotila kuri:<n> (kayttaja 28.9.2026, KAYTTAJAN-TIEDOT TILAUS-M).

Ajaa firmwaren `throttle_set_run`-korutiinin esiuutto_smoke.py:n virtuaaliajalla ja iskumallilla: nollaylitys-SSR
(tila vaihtuu vain nollakohdissa), pumppu iskee vain aktiivisella puolijaksolla, vareily kalibroitu vsweep-a:han.
Pysahdykset kuten laitteella: automaattinen keruu 15-28 ms, hallittu keruu 15-28 ms ja toisen tehtavan varaukset.

Paatarkistus (kuri6, kayttajan havainto "ylimaaraisia iskuja ja jatti valista"): lukituksen jalkeen mallin
toteutuneet iskut ovat tasan kuvion mukaiset (25/s ja 24/s: jokainen vali 2 jaksoa, V-3601).
Ohjauskoe: sama ajo paatoksilla nollakohdassa Z (kuri2-5:n pahin vaihe) tuottaa virheita, eli testi erottaa vian.

KSWP-UUTTOAJASTUS (15.12.2026): kuristin kayttaa uuton ajastusta (functions.Iskuajastin): paatos kellon reuna + EU_OFF_US ja
10 ms tauko (pend_on), myohastyneen poiston velka (skip_late). Vanha polku (c1x:0) kestaa pysahdykset huonommin kuin
aiempi koko jakson tauko: tarkka kuvio vaaditaan ilman pysahdyksia (1, 3) ja ytimen 1 polulla pysahdyksilla
(kuri_c1x_smoke.py); pysahdyksilla vanhalla polulla vaaditaan iskuvauhti ja virheiden osuus (1b, 2). Testi 10 todentaa,
etta kuristin kutsuu samaa Iskuajastinta kuin uutto ja tekee 10 ms tauon EU_OFF_US-kohdassa.

    python3 testit/kuri_smoke.py        RESULT: <n> failed, epanolla paluuarvo jos punaisia
"""

import asyncio
import io
import os
import random
import sys
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import esiuutto_smoke as E   # noqa: E402  (vale-utime, functions + vale-gc, verkkokello)
F, U, GC = E.F, E.U, E.GC
E.IQ_CLOSE_US[0] = 11000     # kellon ikkunan sulku laitteella 10-11 ms (ao/ap)
CYC = 2 * E.HALF_US          # verkkojakso mallissa (50,01 Hz)


class Bd(E.BrewData):
    def __init__(self, rate=25, weight=300.0, **kw):
        kw.setdefault('delta', 0.4)
        kw.setdefault('tau', 0.8)     # tasapaino 25/s: 25 x 0,4 x 0,8 = 8 bar
        super().__init__(**kw)
        self.throttle_set, self.dev_safe, self.weight = rate, False, weight

    def get_weight(self): return self.weight
    def get_weight_ms(self): return U.us // 1000
    def get_weight_limit(self): return 720.0
    def get_weight_rise_limit(self): return 250.0


def run(bd, press_s, seed=1, gc=True, stall_hz=5.0, stall_ms=(5, 15), devsafe_at=None):
    random.seed(seed)
    if gc: GC.enable()
    else: GC.disable()
    GC.start()
    t_call = U.us

    def sw():
        if devsafe_at is not None and U.us - t_call >= devsafe_at * 1e6:
            bd.dev_safe = True
        return U.us - t_call < press_s * 1e6

    out = io.StringIO()
    with redirect_stdout(out):
        asyncio.run(F.throttle_set_run(bd, U, E.Asyncio(stall_ms=stall_ms, stall_hz=stall_hz), E.Ratio(), sw))
    GC.disable()
    return out.getvalue(), t_call


def locked_strokes(bd, txt, t_call, settle_s=0.2):
    lock_ms = int(E.field(txt, 'KURI_END', 'lock_ms') or -1)
    if lock_ms < 0: return lock_ms, []
    t_lock = t_call + lock_ms * 1000 + settle_s * 1e6
    return lock_ms, [t for t in bd.plant.stroke_times if t >= t_lock]


def pattern_errors_25(st):
    """Iskujen valit jaksoina: kuviossa 25/s jokainen vali 2. Palauttaa poikkeavien valien maaran."""
    gaps = [round((b - a) / CYC) for a, b in zip(st, st[1:])]
    return sum(1 for g in gaps if g != 2), gaps


def main():
    fails = []

    def check(name, cond, detail=''):
        print('%s %s %s' % ('ok  ' if cond else 'FAIL', name, detail))
        if not cond:
            fails.append(name)

    # 1. 25/s ilman pysahdyksia (ei keruuta, ei varauksia), 4 siementa x 20 s: ei yhtaan vaaraa iskua lukituksen jalkeen
    for seed in (1, 2, 3, 4):
        bd = Bd(rate=25, phi_us=random.Random(seed).uniform(0, CYC))
        txt, t_call = run(bd, 20.0, seed=seed, gc=False, stall_hz=0.0)
        lock_ms, st = locked_strokes(bd, txt, t_call)
        n_err, gaps = pattern_errors_25(st)
        check('1.%d lukittui (lock_ms=%d)' % (seed, lock_ms), 0 <= lock_ms < 3000, 'win=%s' % E.field(txt, 'KURI_END', 'win'))
        check('1.%d 25/s: kaikki iskuvalit 2 jaksoa' % seed, n_err == 0 and len(gaps) > 400,
              'virheet=%d valeja=%d muut=%s' % (n_err, len(gaps), sorted(set(gaps))))
        fw_err = int(E.field(txt, 'KURI_END', 'err') or -1)
        check('1.%d firmwaren err=0' % seed, fw_err == 0, 'err=%d lmax=%s' % (fw_err, E.field(txt, 'KURI_END', 'lmax')))
        filt = float(E.field(txt, 'KURI_END', 'filt') or 0)
        check('1.%d paine ~8 bar (25 x 0,4 x 0,8)' % seed, 7.0 < filt < 9.0, filt)

    # 1b/2. Pysahdykset paalla (keruu 15-28 ms + varaukset 5-15 ms 5 Hz / 13-28 ms 10 Hz): uuton ajastus (10 ms tauko,
    # velka) pitaa iskuvauhdin, mutta yksittaisia valeja siirtyy; ytimen 1 polku pitaa kuvion tarkasti (kuri_c1x_smoke.py)
    # Pisin vali: 2:n rajut pysahdykset siirtavat 20 ms taukoa kokonaisen jakson, joten vali kasvaa 5 -> 7 jaksoon
    # (mitattu 31.12.2026, vauhti 25,1 -> 24,4 /s); 10 ms tauolla raja oli 5
    for tag, kw, max_share, max_gap in (('1b', dict(seed=1), 0.25, 5),
                                        ('2', dict(seed=7, stall_hz=10.0, stall_ms=(13, 28)), 0.6, 7)):
        bd = Bd(rate=25, phi_us=7300.0)
        txt, t_call = run(bd, 20.0, **kw)
        lock_ms, st = locked_strokes(bd, txt, t_call)
        n_err, gaps = pattern_errors_25(st)
        rate = (len(st) - 1) / ((st[-1] - st[0]) / 1e6) if len(st) > 2 else 0.0
        check('%s pysahdykset: iskuvauhti 25 +-1 /s, lukittu' % tag, 0 <= lock_ms < 3000 and 24.0 <= rate <= 26.0, 'lock=%d rate=%.2f' % (lock_ms, rate))
        check('%s pysahdykset: vaarien valien osuus < %d %%, ei yli %d jakson valeja' % (tag, max_share * 100, max_gap),
              len(gaps) > 400 and n_err < max_share * len(gaps) and max(gaps) <= max_gap,
              'virheet=%d valeja=%d err=%s lmax=%s' % (n_err, len(gaps), E.field(txt, 'KURI_END', 'err'), E.field(txt, 'KURI_END', 'lmax')))

    # 3. Ohjauskoe: paatokset nollakohdassa Z (kuri2-5:n pahin vaihe) -> virheita ilman pysahdyksia, kun oikealla vaiheella 0
    # 10 ms tauoilla (EU_GAP10): 20 ms tauko poistaa iskun vaiheesta riippumatta, joten vaara vaihe ei nakyisi
    saved, saved_gap, F.EU_GAP10 = F.EU_OFF_US, F.EU_GAP10, True
    bd = Bd(rate=25, phi_us=7300.0)
    txt, t_call = run(bd, 20.0, seed=7, gc=False, stall_hz=0.0)
    lock_ms, st = locked_strokes(bd, txt, t_call)
    n_err_ok, _ = pattern_errors_25(st)
    F.EU_OFF_US = saved + 7000          # paatos ja tauon alku aktiivisen puolijakson puolella: isku ei poistu
    try:
        bd = Bd(rate=25, phi_us=7300.0)
        txt, t_call = run(bd, 20.0, seed=7, gc=False, stall_hz=0.0)
    finally:
        F.EU_OFF_US, F.EU_GAP10 = saved, saved_gap
    lock_ms, st = locked_strokes(bd, txt, t_call)
    n_err_bad, _ = pattern_errors_25(st)
    check('3 ohjauskoe: vaara vaihe (Z) tuottaa vaaria iskuja, oikea ei', n_err_ok == 0 and n_err_bad > 5,
          'oikea=%d vaara=%d' % (n_err_ok, n_err_bad))

    # 4. 24/s pyoristyy tasavaliin: joka 2. jakso, 25 iskua jokaisessa 50 jakson ikkunassa (V-3601)
    bd = Bd(rate=24, phi_us=3100.0)
    txt, t_call = run(bd, 12.0, seed=11, gc=False, stall_hz=0.0)
    lock_ms, st = locked_strokes(bd, txt, t_call)
    gaps = [round((b - a) / CYC) for a, b in zip(st, st[1:])]
    k = [0]
    for g in gaps: k.append(k[-1] + g)
    wins = [sum(1 for x in k if a <= x < a + 50) for a in range(0, k[-1] - 50, 7)] if k[-1] > 60 else []
    check('4 24/s: jokainen vali 2 jaksoa', set(gaps) == {2}, sorted(set(gaps)))
    check('4 24/s: 25 iskua / 50 jaksoa', bool(wins) and min(wins) == max(wins) == 25,
          (min(wins or [0]), max(wins or [0])))

    # 5. Ennen lukitusta taysi sykli: ensimmaiset iskut 1 jakson valein, ei kytkentoja
    bd = Bd(rate=25, phi_us=11000.0)
    txt, t_call = run(bd, 3.0, seed=5)
    lock_ms = int(E.field(txt, 'KURI_END', 'lock_ms') or -1)
    pre = [t for t in bd.plant.stroke_times if t < t_call + lock_ms * 1000]
    pg = [round((b - a) / CYC) for a, b in zip(pre, pre[1:])]
    check('5 ennen lukitusta taysi sykli (valit 1 jakso)', lock_ms > 0 and bool(pg) and set(pg) == {1},
          (lock_ms, sorted(set(pg))))
    check('5 ei purkusyklia saadossa', 'KURI_START' in txt and 'MAINSCAL_VENT' not in txt, '')
    check('5 releet pois ja IDLE lopussa', bd.pump.v == 0 and bd.solenoid.v == 0 and bd.mode == 'IDLE',
          (bd.pump.v, bd.solenoid.v, bd.mode))
    n_fw = int(E.field(txt, 'KURI_END', 'n') or -1)
    check('5 firmwaren n = mallin iskut (+-2)', abs(n_fw - bd.plant.strokes) <= 2, (n_fw, bd.plant.strokes))
    # V-3601: jmax-kentta KURI_END- ja KURI-riveilla (iq, gc, pr, yld; us, kokonaislukuja >= 0)
    import re as _re
    jm_pat = r'jmax=iq:(\d+),gc:(\d+),pr:(\d+),yld:(\d+)'
    end_line = next((l for l in txt.splitlines() if l.startswith('KURI_END')), '')
    kuri_lines = [l for l in txt.splitlines() if l.startswith('KURI ')]
    m_end = _re.search(jm_pat, end_line)
    check('5 KURI_END sisaltaa jmax=iq:,gc:,pr:,yld:', m_end is not None, end_line[-80:])
    check('5 KURI-rivit sisaltavat jmax-kentan', bool(kuri_lines) and all(_re.search(jm_pat, l) for l in kuri_lines),
          (len(kuri_lines), kuri_lines[:1]))
    check('5 jmax: yld mitattu (>0) ja ms-kentta yha jasentyy', m_end is not None and int(m_end.group(4)) > 0
          and E.field(txt, 'KURI_END', 'ms') is not None, end_line[-60:])

    # 6. Raja jattaa iskut valiin, vain kayttaja lopettaa (kayttaja 29.12.2026); myos loukkuun jaaneella paineella
    bd = Bd(rate=25, delta=0.4, tau=3.0)     # tasapaino 25 x 0,4 x 3 = 30 bar -> ylittaa 11 bar
    txt, _ = run(bd, 8.0, seed=3)
    check('6 reason=switch, iskuja valiin', 'KURI_END reason=switch' in txt and int(E.field(txt, 'KURI_END', 'ceil')) > 0,
          (E.field(txt, 'KURI_END', 'reason'), E.field(txt, 'KURI_END', 'ceil')))
    raw6 = float(E.field(txt, 'KURI_END', 'raw_max'))
    check('6 huippu enintaan 12 bar', raw6 <= 12.0, raw6)
    check('6 releet pois', bd.pump.v == 0 and bd.solenoid.v == 0)

    # 7. Kaukalo tayna: pumppu ei kaynnisty
    bd = Bd(rate=25, weight=730.0)
    txt, _ = run(bd, 1.0, seed=3)
    check('7 reason=tray, ei KURI_STARTia', 'KURI_END reason=tray' in txt and 'KURI_START' not in txt, txt.strip()[:80])
    check('7 pumppu ei kaynnistynyt', bd.plant.strokes == 0 and bd.pump.v == 0, bd.plant.strokes)

    # 8. dev_safe kesken ajon
    bd = Bd(rate=25)
    txt, _ = run(bd, 6.0, seed=3, devsafe_at=3.0)
    check('8 reason=devsafe', 'KURI_END reason=devsafe' in txt, E.field(txt, 'KURI_END', 'reason'))
    check('8 releet pois', bd.pump.v == 0 and bd.solenoid.v == 0)

    # 9. kuri:-komento
    import commands as C

    class Cb:
        command_known = True
        throttle_set = 0

        def set_setting_changed(self):
            pass

        def note_activity(self, now_ms, reason):    # handle_command wakes the standby (VALMIUSTILA)
            pass

    b = Cb()
    got = []
    for cmd in ('kuri:24', 'kuri:99', 'kuri:0'):
        C.handle_command(b, cmd)
        got.append(b.throttle_set)
    check('9 kuri:24 -> 24, kuri:99 -> 50, kuri:0 -> 0', got == [24, 50, 0] and b.command_known, got)

    # 10. Sama ajastus kuin uutossa: kuri kutsuu Iskuajastinta, kurin omia vakioita ei ole, tauko 20 ms EU_OFF_US-kohdasta
    import inspect
    src_kuri = inspect.getsource(F.throttle_set_run)
    src_uutto = inspect.getsource(F.pre_infusion_phased)
    check('10 kuri ja uutto luovat saman luokan Iskuajastin', 'Iskuajastin(' in src_kuri and 'Iskuajastin(' in src_uutto
          and 'ia.fire(' in src_kuri and 'ia.book(' in src_kuri and 'ia.fire(' in src_uutto and 'ia.book(' in src_uutto, '')
    check('10 kurin omia ajoitusvakioita ei ole', not any(hasattr(F, n) for n in ('KURI_OFF_US', 'KURI_PHASE_OK_US', 'KURI_C1X_AHEAD')), '')
    calls = {'book': 0, 'fire': 0}
    ob, of = F.Iskuajastin.book, F.Iskuajastin.fire

    def cb(self, t, p):
        calls['book'] += 1
        return ob(self, t, p)

    def cf(self, now):
        calls['fire'] += 1
        return of(self, now)
    F.Iskuajastin.book, F.Iskuajastin.fire = cb, cf
    try:
        bd = Bd(rate=25, phi_us=7300.0)
        txt, t_call = run(bd, 8.0, seed=2, gc=False, stall_hz=0.0)
    finally:
        F.Iskuajastin.book, F.Iskuajastin.fire = ob, of
    check('10 kuri ajaa Iskuajastin.fire/book joka kohdassa', calls['book'] > 300 and abs(calls['fire'] - calls['book']) <= 2, calls)
    lock_ms = int(E.field(txt, 'KURI_END', 'lock_ms') or -1)
    t_lock = t_call + lock_ms * 1000 + 200000
    pl = [(o, n) for o, t, n in zip(bd.plant.pause_offs, bd.plant.pause_t, bd.plant.pause_lens) if t >= t_lock and n]
    good = [1 for o, n in pl if 19500 <= n <= 21500 and 2000 <= o <= 8000]
    check('10 lukituksen jalkeen tauot 20 ms, alku passiivisella puolijaksolla (EU_OFF_US-kohta)',
          lock_ms > 0 and len(pl) > 150 and len(good) >= 0.95 * len(pl), (lock_ms, len(pl), len(good)))

    # 11: kello lukittuu jakson alarajalla (M3b4: T0_us=19950, Tavg_n 8 liikaa) -> Tavg on silti todellinen jakso
    import verkkokello as VK
    ok = VK.Verkkokello

    class Rajalla(ok):
        def sd_us(self, t):
            if not getattr(self, 'pakotettu', False) and 2.5 * ok.sd_us(self, t) < F.EU_PHASE_OK_US:
                self.pakotettu, self.T, self.d = True, 19950.0, 0.0
                self.P[1][1] = 45.0 ** 2
                self.P[0][1] = self.P[1][0] = self.P[1][2] = self.P[2][1] = 0.0
            return ok.sd_us(self, t)
    VK.Verkkokello = Rajalla
    try:
        bd = Bd(rate=25, phi_us=7300.0)
        txt, t_call = run(bd, 60.0, seed=2)
    finally:
        VK.Verkkokello = ok
    t0, tavg, tn = (float(E.field(txt, 'KURI_RLAG', k) or 0) for k in ('T0_us', 'Tavg_us', 'Tavg_n'))
    check('11 Tavg_us = todellinen jakso, vaikka T0 on alarajalla', t0 < 19960 and tn > 2000 and abs(tavg - CYC) < 2.0,
          (t0, tavg, tn, CYC))
    # 12: KURI_RLAG iqz/iqg/iqn: yksi arvo jokaista IQ-ikkunaa kohden, iskumaara ei vahene eika ylita kirjattuja (logn)
    iqz, iqg, iqn, z, zg = ([int(x) for x in (E.field(txt, 'KURI_RLAG', k) or '').split(',') if x]
                            for k in ('iqz', 'iqg', 'iqn', 'z', 'zg'))
    logn = int(E.field(txt, 'KURI_RLAG', 'logn') or 0)
    check('12 iqz/iqg/iqn tulostuvat ikkunoittain', len(iqz) > 50 and len(iqz) == len(iqg) == len(iqn)
          and iqn == sorted(iqn) and 0 < iqn[-1] <= logn,
          (len(iqz), len(iqg), len(iqn), iqn[-1:], len(z), len(zg), iqz[:5], iqg[:5]))
    # 13: viiveloki on rengas (V-3601): sama ajo ilman kattoa -> talteen jaivat uusimmat RL_MAX iskua ja niiden paineet
    logs, om = [], F.RL_MAX
    try:
        for F.RL_MAX in (om, 100000):
            txt, t_call = run(Bd(rate=25, phi_us=7300.0), 60.0, seed=2)
            logs.append([[int(x) for x in (E.field(txt, 'KURI_RLAG', k) or '').split(',') if x]
                         for k in ('z', 'zp', 'zg', 'zgp', 'logn')])
    finally:
        F.RL_MAX = om
    r, a = logs
    check('13 viiveloki pitaa ajon viimeiset iskut', max(len(a[0]), len(a[2])) > om and r[4] == a[4]
          and a[4][0] == len(a[0]) + len(a[2]) and all(x == y[-om:] for x, y in zip(r[:4], a[:4])),
          (om, [len(x) for x in r], [len(x) for x in a], r[4], a[4]))
    # 14: KURI-rivin iqz/rz/rg (V-3601): rz on kirjattu viive (rg = lista z/zg), -1 = ei uutta iskua; iqz myos, kun g=-2
    import re
    import verkkokello as VK
    oa = VK.AMP_MIN
    rows = []
    try:
        for VK.AMP_MIN in (oa, 1e9):     # 1e9: jokainen ikkuna alle rajan -> vain g=-2; 12 s: iskut mahtuvat RL_MAX:iin
            txt, t_call = run(Bd(rate=25, phi_us=7300.0), 12.0, seed=2)
            ls = [[int(x) for x in m] for m in re.findall(r'^KURI t=.* g=(-?\d+) .* iqz=(-?\d+) rz=(-?\d+) rg=(-?\d+)$', txt, re.M)]
            rows.append((len(re.findall(r'^KURI t=', txt, re.M)), ls,
                         [set((E.field(txt, 'KURI_RLAG', k) or '').split(',')) for k in ('z', 'zg')]))
    finally:
        VK.AMP_MIN = oa
    n, ls, zs = rows[0]
    got = [x for x in ls if x[3] >= 0]
    check('14a KURI-rivin rz on viivelokissa', n == len(ls) and len(got) > 20 and all(str(x[2]) in zs[x[3]] for x in got),
          (n, len(ls), len(got)))
    n, ls, zs = rows[1]
    low = [x for x in ls if x[0] == -2]
    check('14b iqz myos alle AMP_MIN:n', n == len(ls) and len(low) > 20 and len(set(x[1] for x in low)) > 5
          and all(abs(x[1]) <= 10100 for x in low), (n, len(ls), len(low)))
    print('RESULT: %d failed' % len(fails))
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
