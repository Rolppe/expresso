#!/usr/bin/env python3
"""kuri_c1x_smoke.py — kuristin ytimen 1 jonolla (V-3601, C1X-KURI-BRIEF.md).

VAATIMUS: TILAUS-O, TILAUS-L, TILAUS-I, TILAUS-RELEET-ALAS, TILAUS-AUTONOMIA

throttle_set_run c1x:1: kuvion paatokset kirjoitetaan ytimen 1 jonoon etukateen, joten simulaattorin automaattinen keruu
ja toisen tehtavan varaukset eivat myohasta iskuja (ytimen 0 keruuikkuna hylattiin, V3601-GC-TULOS.md).
Tarkistaa syklein 25, 24, 16 ja 3 (isku joka 2., 2., 3. ja 17. jakso): err 0, ytimen 1 myohastymat 0, iskumaara = kuvion mukainen, hallittu keruu
tapahtuu vain etumatkalla >= EU_C1X_GC_LEAD_US; kswp-askeleet, vahti, ei ydinta 1 -> vanha polku, purku.

    python3 testit/kuri_c1x_smoke.py        RESULT: <n> failed, epanolla paluuarvo jos punaisia
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kuri_smoke as K   # noqa: E402
import kswp_smoke as KS  # noqa: E402
E, F, U, GC, CL = K.E, K.F, K.U, K.GC, K.E.CL
CYC = K.CYC
# Enintaan 25/s iskuvali on aina sama (V-3601: 16/50 jaettuna kuulosti valista jaavilta iskuilta). Kasin laskettu 50/rate.
VALI = {25: 2, 24: 2, 16: 3, 3: 17}


def c1x_bd(rate, **kw):
    bd = K.Bd(rate=rate, **kw)
    bd.temperature_sensor, bd.eu_c1x = E.C1Exec(), 1
    return bd


def lead_probe(bd, leads):
    """Hallitun keruun etumatka: aikaisimman kirjoittamattoman kohdan hetki (viimeinen kirjoitettu + EU_MIN_SLOT_US) - nyt."""
    ts = bd.temperature_sensor
    orig = GC.collect

    def collect():
        x = ts.cx
        if x[CL.CX_EW]:
            last = ts.cx_ev[((x[CL.CX_EW] - 1) % CL.CX_NE) * 2]
            leads.append(last + F.EU_MIN_SLOT_US - U.us)
        orig()
    GC.collect = collect
    return orig

C1_MAX = ((CL.CX_GMAX, 1311), (CL.CX_TS, 211), (CL.CX_TC, 222), (CL.CX_TR, 433))   # us, KURI_END gmax/ts/tc/tr


def main():
    fails = []

    def check(name, cond, detail=''):
        print('%s %s %s' % ('ok  ' if cond else 'FAIL', name, detail))
        if not cond:
            fails.append(name)

    all_leads = []
    for rate, seed, phi in ((25, 1, 7300.0), (24, 2, 3100.0), (3, 3, 11000.0), (25, 4, 2100.0), (16, 5, 7300.0)):
        bd = c1x_bd(rate, phi_us=phi)
        leads = []
        orig, start = lead_probe(bd, leads), F._c1x_start

        async def start_max(*a):
            c1 = await start(*a)
            for k, v in C1_MAX:
                c1.cx[k] = v
            return c1
        F._c1x_start = start_max
        try:
            txt, t_call = K.run(bd, 20.0, seed=seed, stall_hz=10.0, stall_ms=(13, 28))
        finally:
            GC.collect, F._c1x_start = orig, start
        all_leads += leads
        tag = '%d/50 s%d' % (rate, seed)
        ts = bd.temperature_sensor
        check('%s c1x=1 KURI_START ja KURI_END' % tag, K.E.field(txt, 'KURI_START', 'c1x') == '1' and
              K.E.field(txt, 'KURI_END', 'c1x') == '1', K.E.field(txt, 'KURI_END', 'reason'))
        lock_ms, st = K.locked_strokes(bd, txt, t_call, settle_s=0.3)
        check('%s lukittui' % tag, 0 <= lock_ms < 3000, lock_ms)
        err = int(K.E.field(txt, 'KURI_END', 'err') or -1)
        lmax = int(K.E.field(txt, 'KURI_END', 'lmax') or -1)
        check('%s err = 0, ytimen 1 myohastymat 0, nalka 0' % tag,
              err == 0 and ts.cx[CL.CX_LATE] == 0 and ts.cx[CL.CX_STARVE] == 0, 'err=%d lmax=%d' % (err, lmax))
        # V-3601: lmax-kohdan indeksi ja ytimen 0 kirjoitusviive KURI_ENDissa (samat kuin EB_C1X:n lidx/lwr_us)
        lidx, lwr = K.E.field(txt, 'KURI_END', 'lidx'), K.E.field(txt, 'KURI_END', 'lwr')
        check('%s KURI_END lidx/lwr = ydin 1:n cx' % tag,
              lidx == str(ts.cx[CL.CX_LIDX]) and lwr == str(ts.cx[CL.CX_LWR]), 'lidx=%s lwr=%s' % (lidx, lwr))
        # V-3601: ytimen 1 askelmaksimit (us) oikeissa kentissa; simulaattori ei mallinna kestoja, arvot annetaan (C1_MAX)
        c1 = [K.E.field(txt, 'KURI_END', k) for k in ('gmax', 'ts', 'tc', 'tr')]
        check('%s KURI_END gmax/ts/tc/tr = ydin 1:n cx' % tag,
              c1 == [str(v) for _, v in C1_MAX], c1)
        # Lukituksen purku (6eabd81, K7): purun ajan taysi sykli (vali 1 jakso), sitten lukitus palaa. Kuvio
        # tarkistetaan purkujen valisissa lukituissa jaksoissa, joita on enintaan unl + 1 (V-3667).
        unl = int(K.E.field(txt, 'KURI_END', 'unl') or 0)
        gaps = [round((b - a) / CYC) for a, b in zip(st, st[1:])]
        full = [unl and ((i and gaps[i - 1] == 1) or (i < len(gaps) and gaps[i] == 1)) for i in range(len(st))]
        segs, cur = [], []
        for t, f in zip(st, full):
            if f:
                if len(cur) > 1: segs.append(cur)
                cur = []
            else:
                cur.append(t)
        if len(cur) > 1: segs.append(cur)
        # Iskumaara kuvion mukaan lukituksen jalkeen: N jaksoa / iskuvali (+-1.5 per lukittu jakso)
        miss = [(len(x), (((x[-1] - x[0]) / CYC) + 1) / VALI[rate]) for x in segs]
        check('%s iskumaara = kuvion mukainen' % tag, sum(n for n, _ in miss) > 10 and len(segs) <= unl + 1 and
              all(abs(n - w) <= 1.5 for n, w in miss), 'unl=%d jaksot %s' % (unl, ['%d/%.1f' % m for m in miss]))
        gaps = [g for x in segs for g in (round((b - a) / CYC) for a, b in zip(x, x[1:]))]
        check('%s kaikki iskuvalit %d jaksoa' % (tag, VALI[rate]), set(gaps) == {VALI[rate]}, sorted(set(gaps)))
        check('%s hallittu keruu tapahtui, jokainen etumatkalla >= %d ms' % (tag, F.EU_C1X_GC_LEAD_US // 1000),
              len(leads) > 10 and min(leads) >= F.EU_C1X_GC_LEAD_US, 'n=%d min=%.1f ms' % (len(leads), min(leads or [0]) / 1000))
        check('%s releet ja ydin 1 pois, jono ei jaa paalle' % tag,
              bd.pump.v == 0 and bd.solenoid.v == 0 and bd.mode == 'IDLE' and ts.cx_ok[0] == 0 and
              ts.cx[CL.CX_ARMED] == 0 and E.C1X[0] is None and ts.cx_pin is None,
              (bd.pump.v, bd.mode, ts.cx_ok[0], ts.cx[CL.CX_ARMED]))
    print('CX_NE-etumatka ms (keruuhetkella): min %.1f max %.1f, n=%d, CX_NE=%d' % (
        min(all_leads) / 1000, max(all_leads) / 1000, len(all_leads), CL.CX_NE))

    # V-3601: KURI_LATE nimeaa myohastymista edeltavan tyon, sen keston ja etumatkan. Ilman pitkaa keruuta rivi on tyhja;
    # yksi 45 ms pidennetty keruu (simulaattorissa ~62 ms) lukituksen jalkeen myohastyttaa jonon, ja rivi osoittaa sen
    # keruuksi. Pidennys >= 60 ms tyhjentaa jonon yli CX_STARVE_US: ajo paattyy reason=starve eika myohastymaa kirjata.
    for gc_long in (0, 45000):
        bd = c1x_bd(3, phi_us=11000.0)
        orig, n_gc = GC.collect, [0]

        def collect():
            orig()
            n_gc[0] += 1
            if gc_long and n_gc[0] == 12:
                U.us += gc_long
        GC.collect = collect
        try:
            txt, _ = K.run(bd, 12.0, seed=3)
        finally:
            GC.collect = orig
        line = next((l for l in txt.splitlines() if l.startswith('KURI_LATE')), '')
        err = int(K.E.field(txt, 'KURI_END', 'err') or -1)
        recs = [x.split(':') for x in line.split()[2:]]
        if gc_long:
            ok = err > 0 and 0 < len(recs) <= err and recs[0][1] == 'gc' and int(recs[0][2]) >= gc_long and \
                int(recs[0][3]) >= F.EU_C1X_GC_LEAD_US and int(recs[0][4]) >= 0 and int(recs[0][5]) < 0
        else:
            ok = err == 0 and line.strip() == 'KURI_LATE n=0'
        check('KURI_LATE, keruu +%d ms' % (gc_long // 1000), ok and n_gc[0] >= 12, 'err=%d %s' % (err, line))

    # kswp-askeleet c1x:lla: KSWP_STEP-rivit, rate vaihtuu, reason=kswp_done
    bd = c1x_bd(0, phi_us=7300.0, delta=0.3)
    txt, _ = KS.run_steps(bd, [(10, 3000), (25, 3000), (40, 3000)], seed=2)
    sl = KS.step_lines(txt)
    check('kswp c1x: KSWP_STEP 10,25,40 ja kswp_done', [n for n, _ in sl] == [10, 25, 40] and
          'KURI_END reason=kswp_done' in txt and K.E.field(txt, 'KURI_END', 'c1x') == '1',
          (sl, K.E.field(txt, 'KURI_END', 'reason')))
    gaps = [b - a for (_, a), (_, b) in zip(sl, sl[1:])]
    check('kswp c1x: askeleet ~3 s valein', len(gaps) == 2 and all(2800 <= g <= 3400 for g in gaps), gaps)
    check('kswp c1x: err 0 ja ydin 1 pois', K.E.field(txt, 'KURI_END', 'err') == '0' and E.C1X[0] is None and bd.pump.v == 0)

    # Rajat c1x:lla: devsafe, ylipaine, kaukalo
    bd = c1x_bd(25)
    txt, _ = K.run(bd, 6.0, seed=3, devsafe_at=3.0)
    check('c1x devsafe: reason ja purku', 'KURI_END reason=devsafe' in txt and bd.pump.v == 0 and E.C1X[0] is None)
    bd = c1x_bd(25, delta=0.4, tau=3.0)
    txt, _ = K.run(bd, 8.0, seed=3)
    check('c1x raja: iskuja valiin, reason=switch', 'KURI_END reason=switch' in txt and
          int(K.E.field(txt, 'KURI_END', 'ceil')) > 0 and float(K.E.field(txt, 'KURI_END', 'raw_max')) <= 12.0 and bd.pump.v == 0 and
          E.C1X[0] is None and bd.temperature_sensor.cx_ok[0] == 0)
    bd = c1x_bd(25, weight=730.0)
    txt, _ = K.run(bd, 1.0, seed=3)
    check('c1x kaukalo: ei KURI_STARTia, ydinta 1 ei kaynnistetty', 'KURI_END reason=tray' in txt and 'KURI_START' not in txt
          and E.C1X[0] is None)

    # Vahti kieltaa pumpun: reason=guard, fallback ei kaynnista
    bd = c1x_bd(25, phi_us=7300.0)
    bd.pump.guard = type('G', (), {'block': {'all'}, 'allow': lambda self, n: False, 'relays': {}})()
    txt, _ = K.run(bd, 3.0, seed=3)
    check('c1x vahti kieltaa: EU_C1X fail reason=guard, c1x=0, vanha polku, ydin 1 pois',
          'EU_C1X fail reason=guard' in txt and K.E.field(txt, 'KURI_END', 'c1x') == '0' and E.C1X[0] is None and bd.pump.v == 0,
          K.E.field(txt, 'KURI_END', 'reason'))

    # Ei ydinta 1: EU_C1X fail, vanha polku loppuun
    bd = K.Bd(rate=25, phi_us=7300.0)
    bd.eu_c1x = 1
    txt, _ = K.run(bd, 4.0, seed=3)
    check('c1x ilman ydinta 1: EU_C1X fail reason=noc1, c1x=0, vanha polku', 'EU_C1X fail reason=noc1' in txt and
          K.E.field(txt, 'KURI_START', 'c1x') == '0' and 'KURI_END reason=switch' in txt and bd.plant.strokes > 20)

    print('RESULT: %d failed' % len(fails))
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
