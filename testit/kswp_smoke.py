#!/usr/bin/env python3
"""kswp_smoke.py — etakaynnistettava taajuuspyyhkaisy kswp:<s>:<n1>,<n2>,... (pumppukayran matriisi, KSWP-BRIEF).

Ajaa `throttle_set_run(..., steps=...)` kuri_smoke.py:n virtuaaliajalla: askelvaihto, KSWP_STEP-rivit, kswp_done,
kswp:stop, rajat. Komennon jasennys (kelvollinen, virheellinen, stop, dev_safe) oikealla BrewData-luokalla ja
commands.handle_command:lla. Nappipolku (steps=None) on ennallaan: kuri_smoke.py ajetaan erikseen.

    python3 testit/kswp_smoke.py        RESULT: <n> failed, epanolla paluuarvo jos punaisia
"""

import asyncio
import io
import os
import random
import re
import sys
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kuri_smoke as K   # noqa: E402
E, F, U, GC = K.E, K.F, K.U, K.GC


def run_steps(bd, steps, seed=1, stop_at=None, devsafe_at=None, stall_hz=5.0, gc=True, ceil=True, pcap=None):
    # ceil=False: kattosaato pois testeista, jotka mittaavat ajastusta tai taajuuden vaihtoa (malli nostaa
    # raakahuipun 25-40/s:lla yli KSWP_CEIL_BAR:n, jolloin katto poistaa iskuja; katto testataan 9 ja 10)
    # pcap: pcapmax-katto ajon ajaksi (oletus 10,0, 6d324e1); ceil=False-ajot nostavat sen 11,0:aan, koska
    # ne mittaavat ajastusta, eivat ylipainesuojaa (kayttaja 21.12.2026: testit pcapmaxin mukaisiksi)
    oc, op = F.KSWP_CEIL_BAR, F.PCAP_OVER_BAR
    if not ceil:
        F.KSWP_CEIL_BAR = 99.0
        if pcap is None: pcap = F.PCAP_OVER_MAX_BAR
    if pcap is not None: F.set_pcap_cap(pcap)
    try:
        return _run_steps(bd, steps, seed, stop_at, devsafe_at, stall_hz, gc)
    finally:
        F.KSWP_CEIL_BAR = oc
        F.set_pcap_cap(op)


def _run_steps(bd, steps, seed, stop_at, devsafe_at, stall_hz, gc):
    random.seed(seed)
    if gc: GC.enable()
    GC.start()
    t_call = U.us
    state = {'stop': False}

    def sw():
        el = U.us - t_call
        if stop_at is not None and el >= stop_at * 1e6:
            state['stop'] = True
        if devsafe_at is not None and el >= devsafe_at * 1e6:
            bd.dev_safe = True
        return not state['stop']

    out = io.StringIO()
    with redirect_stdout(out):
        asyncio.run(F.throttle_set_run(bd, U, E.Asyncio(stall_ms=(5, 15), stall_hz=stall_hz), E.Ratio(), sw,
                                       steps=steps))
    GC.disable()
    return out.getvalue(), t_call


def step_lines(txt):
    return [(int(a), int(b)) for a, b in re.findall(r'KSWP_STEP n=(\d+) t_ms=(\d+)', txt)]


def main():
    fails = []

    def check(name, cond, detail=''):
        print('%s %s %s' % ('ok  ' if cond else 'FAIL', name, detail))
        if not cond:
            fails.append(name)

    # 1. Kolme askelta 3 s: KSWP_STEP-rivit oikeassa jarjestyksessa, 3 s valein, kswp_done, releet pois.
    bd = K.Bd(rate=0, phi_us=7300.0, delta=0.3)
    txt, t_call = run_steps(bd, [(13, 3000), (25, 3000), (40, 3000)], ceil=False)
    sl = step_lines(txt)
    check('1 KSWP_STEP-rivit 13,25,40', [n for n, _ in sl] == [13, 25, 40], sl)
    gaps = [b - a for (_, a), (_, b) in zip(sl, sl[1:])]
    check('1 askeleet ~3 s valein', len(gaps) == 2 and all(2900 <= g <= 3300 for g in gaps), gaps)
    check('1 reason=kswp_done', 'KURI_END reason=kswp_done' in txt, E.field(txt, 'KURI_END', 'reason'))
    check('1 releet pois ja IDLE', bd.pump.v == 0 and bd.solenoid.v == 0 and bd.mode == 'IDLE',
          (bd.pump.v, bd.solenoid.v, bd.mode))
    check('1 purku ennen pumppua', 0 <= txt.find('MAINSCAL_VENT') < txt.find('KURI_START'), '')
    # taajuus todella vaihtuu: iskuvalit eri askeleilla
    st = bd.plant.stroke_times
    t_ms = lambda t: (t - t_call) / 1000.0
    def rate_in(a_ms, b_ms):
        xs = [t for t in st if a_ms + 300 <= t_ms(t) < b_ms - 100]
        return len(xs) / ((b_ms - 100 - a_ms - 300) / 1000.0) if len(sl) == 3 else 0
    r1, r2, r3 = (rate_in(sl[i][1], sl[i][1] + 3000) for i in range(3))
    check('1 iskuja/s ~12,5, ~25, ~40', abs(r1 - 12.5) < 1 and abs(r2 - 25) < 2 and abs(r3 - 40) < 3, (r1, r2, r3))

    # 2. kswp:stop kesken ajon
    bd = K.Bd(rate=0, phi_us=3100.0)
    txt, _ = run_steps(bd, [(25, 5000), (30, 5000)], stop_at=6.0)
    check('2 reason=kswp_stop', 'KURI_END reason=kswp_stop' in txt, E.field(txt, 'KURI_END', 'reason'))
    check('2 releet pois', bd.pump.v == 0 and bd.solenoid.v == 0)

    # 3. dev_safe kesken ajon
    bd = K.Bd(rate=0)
    txt, _ = run_steps(bd, [(25, 5000)], devsafe_at=3.0)
    check('3 reason=devsafe', 'KURI_END reason=devsafe' in txt, E.field(txt, 'KURI_END', 'reason'))
    check('3 releet pois', bd.pump.v == 0 and bd.solenoid.v == 0)

    # 4. Ylipaine ja kaukalo kuten nappipolulla (ei jaa odottamaan kytkinta)
    bd = K.Bd(rate=0, delta=2.0, tau=3.0)
    txt, _ = run_steps(bd, [(25, 8000)])
    check('4 reason=overpressure', 'KURI_END reason=overpressure' in txt, E.field(txt, 'KURI_END', 'reason'))
    bd = K.Bd(rate=0, weight=730.0)
    txt, _ = run_steps(bd, [(25, 3000)])
    check('4 reason=tray, ei KSWP_STEP', 'KURI_END reason=tray' in txt and 'KSWP_STEP' not in txt, txt.strip()[:80])

    # 5. Nappipolku ennallaan: steps=None -> reason=switch, ei KSWP_STEP-rivia
    bd = K.Bd(rate=25, phi_us=7300.0)
    txt, _ = K.run(bd, 4.0, seed=2)
    check('5 steps=None: reason=switch, ei KSWP_STEP', 'KURI_END reason=switch' in txt and 'KSWP_STEP' not in txt,
          E.field(txt, 'KURI_END', 'reason'))

    # 6. Komentojasennys oikealla BrewData-luokalla
    import commands as C
    from classes import BrewData

    class Cb(BrewData):
        def __init__(self):    # vain kswp-kentat; muu BrewData-tila ei kuulu testiin
            self.kswp_request, self.kswp_abort = None, False
            self.test_shot_request, self.test_shot_abort = None, False
            self.dev_safe = False
            self.pcal_request, self.pcal_cancel = None, False
            self.command_known = True

        def set_setting_changed(self): pass
        def note_activity(self, now_ms, reason): pass

    def cmd(b, c):
        C.handle_command(b, c)
        return b.take_kswp_request()

    b = Cb()
    check('6 kelvollinen kswp:3:25', cmd(b, 'kswp:3:25') == (3.0, [25]))
    check('6 kelvollinen kswp:10:10,25,50', cmd(b, 'kswp:10:10,25,50') == (10.0, [10, 25, 50]))
    check('6 8 taajuutta ok', cmd(b, 'kswp:30:1,2,3,4,5,6,7,8') == (30.0, [1, 2, 3, 4, 5, 6, 7, 8]))
    bad = ['kswp:2:25', 'kswp:31:25', 'kswp:5:0', 'kswp:5:51', 'kswp:5:1,2,3,4,5,6,7,8,9', 'kswp:5:', 'kswp:5',
           'kswp:abc:25', 'kswp:5:x,y', 'kswp:', 'kswp:5:25,,30']
    res = [(c, cmd(b, c)) for c in bad]
    check('6 virheellinen syote ei kaynnista', all(r is None for _, r in res), [x for x in res if x[1] is not None])
    C.handle_command(b, 'kswp:5:25')
    C.handle_command(b, 'kswp:stop')
    check('6 kswp:stop tyhjentaa pyynnon ja asettaa abortin', b.kswp_request is None and b.kswp_abort is True)
    C.handle_command(b, 'kswp:5:25')
    check('6 uusi pyynto nollaa abortin', b.kswp_request == (5.0, [25]) and b.kswp_abort is False)
    b.take_kswp_request()
    b.dev_safe = True
    check('6 dev_safe hylkaa', cmd(b, 'kswp:5:25') is None)
    b.dev_safe = False
    C.handle_command(b, 'kswp:5:25')
    b.set_dev_safe(True)
    check('6 dev:safe peruu jonossa olevan', b.kswp_request is None and b.kswp_abort is True)
    # V-3815: jokainen kswp-pyynto kuitataan (KSWP_OK / KSWP_REJ <syy>), hylkays ei ole hiljainen
    import io, contextlib
    def ack(c):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            C.handle_command(b, c)
        b.take_kswp_request()
        return out.getvalue().strip()
    b.dev_safe = False
    acks = [ack('kswp:3:25'), ack('kswp:2:25'), ack('kswp:5:x')]
    b.dev_safe = True
    acks.append(ack('kswp:5:25'))
    b.dev_safe = False
    check('6 kuittaus OK/range/parse/devsafe', acks == ['KSWP_OK', 'KSWP_REJ range', 'KSWP_REJ parse', 'KSWP_REJ devsafe'], acks)

    # 7. KSWP-UUTTOAJASTUS: kswp-polku kutsuu samaa ajastusta (Iskuajastin.fire/book) kuin uutto ja tekee 10 ms tauon
    # EU_OFF_US-kohdassa (passiivisella puolijaksolla, poistaa iskun); kurin omaa ajastusta ei ole
    import inspect
    check('7 kswp (throttle_set_run) ja uutto (pre_infusion_phased) luovat saman Iskuajastin-luokan',
          'Iskuajastin(' in inspect.getsource(F.throttle_set_run) and 'Iskuajastin(' in inspect.getsource(F.pre_infusion_phased), '')
    calls = {'kswp': 0, 'uutto': 0}
    who = ['kswp']
    ob = F.Iskuajastin.book

    def cb(self, t, p):
        calls[who[0]] += 1
        return ob(self, t, p)
    F.Iskuajastin.book = cb
    try:
        bd = K.Bd(rate=0, phi_us=7300.0)
        txt, t_call = run_steps(bd, [(25, 6000)], stall_hz=0.0, gc=False, ceil=False)
        who[0] = 'uutto'
        E.run(E.BrewData(phi_us=7300.0), until_s=3.0, seed=4)
    finally:
        F.Iskuajastin.book = ob
    check('7 sama Iskuajastin.book kutsutaan kswp:ssa ja uutossa', calls['kswp'] > 200 and calls['uutto'] > 50, calls)
    lock_ms = int(E.field(txt, 'KURI_END', 'lock_ms') or -1)
    t_lock = t_call + lock_ms * 1000 + 200000
    pl = [(o, n) for o, t, n in zip(bd.plant.pause_offs, bd.plant.pause_t, bd.plant.pause_lens) if t >= t_lock and n]
    short = [(o, n) for o, n in pl if n < 15000]
    good = [1 for o, n in short if 9500 <= n <= 11500 and 2000 <= o <= 8000]
    check('7 kswp lukituksen jalkeen: tauot 10 ms passiivisella puolijaksolla (EU_OFF_US-kohta)',
          lock_ms > 0 and len(short) > 100 and len(good) >= 0.95 * len(short), (lock_ms, len(short), len(good)))
    st = [t for t in bd.plant.stroke_times if t >= t_lock]
    gaps = [round((b - a) / K.CYC) for a, b in zip(st, st[1:])]
    check('7 kswp 25/s: iskuvalit 2 jaksoa (tauko poistaa tasan yhden iskun)', len(gaps) > 100 and set(gaps) == {2}, sorted(set(gaps)))

    # 8. Avoin jaksotus (kayttaja 17.12.2026, MATRIISI.md aukko 1): lukituksen purku kswp-askeleessa ei palauta taytta
    # syklia. Pakotettu purku (EU_PHASE_LOSS_US = 1 -> purku heti lukituksen jalkeen): iskutaajuus pysyy askeleen arvossa.
    ol = F.EU_PHASE_LOSS_US
    F.EU_PHASE_LOSS_US = 1
    try:
        bd = K.Bd(rate=0, phi_us=7300.0)
        txt, t_call = run_steps(bd, [(13, 4000)], stall_hz=0.0, gc=False)
    finally:
        F.EU_PHASE_LOSS_US = ol
    sl = step_lines(txt)
    unl = int(E.field(txt, 'KURI_END', 'unl') or 0)
    r = len([t for t in bd.plant.stroke_times if sl and sl[0][1] + 300 <= (t - t_call) / 1000.0 < sl[0][1] + 3900]) / 3.6
    check('8 purku kswp:ssa: kuvio jatkuu (unl > 0, iskuja/s ~12,5, ei 50)', unl > 0 and abs(r - 12.5) < 1, (unl, r))

    # 9. Kattosaato (kayttaja 17.12.2026, MATRIISI.md M3b2): kuristin, jota vasten 25/s nostaisi paineen yli 11 barin
    # (tasapaino 25 x 0,5 x 3,0 = 37,5 bar). Ilman kattoa ylipainesuoja katkaisee; katolla ajo paattyy kswp_done.
    oc = F.KSWP_CEIL_BAR
    F.KSWP_CEIL_BAR = 99.0
    try:
        bd = K.Bd(rate=0, delta=0.5, tau=3.0)
        txt, _ = run_steps(bd, [(25, 6000)], stall_hz=0.0, gc=False)
    finally:
        F.KSWP_CEIL_BAR = oc
    check('9 ilman kattoa: reason=overpressure (testi kuormittaa)', 'KURI_END reason=overpressure' in txt,
          E.field(txt, 'KURI_END', 'reason'))
    bd = K.Bd(rate=0, delta=0.5, tau=3.0)
    txt, _ = run_steps(bd, [(25, 6000)], stall_hz=0.0, gc=False)
    raw = float(E.field(txt, 'KURI_END', 'raw_max') or 99)
    ceil = int(E.field(txt, 'KURI_END', 'ceil') or 0)
    check('9 katolla: reason=kswp_done, raw_max < 11, ceil > 0', 'KURI_END reason=kswp_done' in txt and raw < 11.0 and ceil > 0,
          (E.field(txt, 'KURI_END', 'reason'), raw, ceil))
    bd = K.Bd(rate=0, phi_us=7300.0, delta=0.3)
    txt, _ = run_steps(bd, [(13, 3000)], stall_hz=0.0, gc=False)
    check('9 matala paine: ceil=0', E.field(txt, 'KURI_END', 'ceil') == '0', E.field(txt, 'KURI_END', 'ceil'))

    # 10. Iskupiikki (MATRIISI.md M1a: 50/s @ 9 bar, raw 11,04 kun jakson keskiarvo oli katon alla): malli sovitettu
    # laitteeseen (c1x=1, delta 0,25, delta_f 1,6 bar, tau_f 15 ms) nostaa raakahuipun yli 11 barin ennen kuin keskiarvo ylittaa katon. Keskiarvokatolla
    # ylipainesuoja katkaisee; raakahuippukatolla ajo paattyy kswp_done.
    # pcapmax-oletus 10,0 (6d324e1) katkaisee raakahuipun 10,26 ennen raakahuippukattoa; katto testataan pcapmax:11:lla.
    def spike_run(pcap=None):
        bd = K.Bd(rate=0, delta=0.25, tau=3.0, delta_f=1.6, tau_f=0.015)
        bd.temperature_sensor, bd.eu_c1x = E.C1Exec(), 1   # laitteen M1a-ajo: c1x=1 (MATRIISI.md M1a mallisovitus)
        return run_steps(bd, [(50, 6000)], stall_hz=0.0, gc=False, pcap=pcap)[0]
    txt = spike_run()
    check('10 iskupiikki 50/s, pcapmax 10,0: reason=overpressure', 'KURI_END reason=overpressure' in txt,
          E.field(txt, 'KURI_END', 'reason'))
    txt = spike_run(F.PCAP_OVER_MAX_BAR)
    raw = float(E.field(txt, 'KURI_END', 'raw_max') or 99)
    ceil = int(E.field(txt, 'KURI_END', 'ceil') or 0)
    check('10 iskupiikki 50/s, pcapmax 11: reason=kswp_done, raw_max < 11, ceil > 0', 'KURI_END reason=kswp_done' in txt and raw < 11.0 and ceil > 0,
          (E.field(txt, 'KURI_END', 'reason'), raw, ceil))

    # 11. Oppi ensin, sitten harva (V-3601, laiteajo kswp:20:4 30.12.2026): askel alle KSWP_OPPI_N alkaa vasta, kun
    # iskuviive on opittu; siihen asti tasavali 12,5/s. Molemmat polut (c1x = laitteen oletus).
    def oppi_run(c1x, tau, steps, iq_max=None, pcap=None):
        # isku nostaa paineen 16,85 ms kellon reunasta (suotimen alkuarvo, laite 13-20 ms); reuna = nollakohta - 10 ms
        bd = K.Bd(rate=0, phi_us=7300.0, delta=0.3, tau=tau, lag_us=6850)
        bd.plant.pulse = True
        if c1x: bd.temperature_sensor, bd.eu_c1x = E.C1Exec(), 1
        if iq_max is not None:    # vareily loppuu paineessa iq_max (laite: 5,8 bar)
            pl = type(bd.plant)
            bd.plant.__class__ = type('PlantIq', (pl,), {'ripple': property(
                lambda s: 0.0 if s.p > iq_max else E.RIPPLE_AMP, lambda s, v: None)})
        txt, t0 = run_steps(bd, steps, stall_hz=0.0, gc=False, pcap=pcap)
        st = [(t - t0) / 1000.0 for t in bd.plant.stroke_times]
        return txt, st, int(re.search(r' lagn=(\d+)', txt).group(1)), E.field(txt, 'KURI_END', 'reason'), bd

    def tahti(st, a, b):
        return len([t for t in st if a <= t < b]) / ((b - a) / 1000.0)
    for c1x in (0, 1):
        txt, st, lagn, why, bd = oppi_run(c1x, 2.4, [(4, 10000)])
        sl = step_lines(txt)
        t1 = sl[0][1] if sl else 0
        check('11 c1x=%d: harva askel alkaa opin jalkeen, kswp_done' % c1x, len(sl) == 1 and lagn > 0 and why == 'kswp_done',
              (sl, lagn, why))
        r4 = tahti(st, t1 + 1000, t1 + 9000)
        check('11 c1x=%d: harva askel ~4/s' % c1x, abs(r4 - 4) < 0.5, r4)
        # 7 bar ei tayty 12,5/s:lla: oppia ei tule, ajo paattyy nimetylla syylla eika aja harvaa vapaalla kellolla
        txt, st, lagn, why, bd = oppi_run(c1x, 1.5, [(4, 10000)])
        check('11 c1x=%d: alle 7 bar -> kswp_nolag, ei askelta' % c1x, why == 'kswp_nolag' and lagn == 0 and not step_lines(txt),
              (why, lagn, step_lines(txt)))
        r12 = tahti(st, 5000, 14000)
        check('11 c1x=%d: ennen oppia ~12,5/s' % c1x, abs(r12 - 12.5) < 1, r12)
        check('11 c1x=%d: releet pois' % c1x, bd.pump.v == 0 and bd.solenoid.v == 0)
        # Vareily loppuu 5,8 barissa ennen oppia (laiteajo 30.12.2026)
        txt, st, lagn, why, bd = oppi_run(c1x, 1.5, [(4, 10000)], iq_max=4.5)
        check('11 c1x=%d: vareily loppuu ennen oppia -> kswp_nolag tai kswp_nolock, ei askelta' % c1x,
              why in ('kswp_nolag', 'kswp_nolock') and lagn == 0 and not step_lines(txt), (why, lagn, step_lines(txt)))

    # 12. Heikko ikkuna ei paivita kelloa harvassa kuviossa (V-3601): iq_close saa heikko=False vain askeleessa alle KSWP_OPPI_N
    # pcap 11: pulssin huippu on 1,27 bar (sini 1,05, sama perusaalto), joten 25/s kattosaadolla kay raakana 10,0-10,1 barissa;
    # kohta mittaa kellon portin, ylipainesuoja testataan kohdissa 9 ja 10
    VK = E.verkkokello.Verkkokello
    orig = VK.iq_close
    for c1x in (0, 1):
        for rate, odotus in ((4, False), (25, True)):
            saadut = []
            def vakoilu(self, t, learn=True, heikko=False):
                saadut.append(heikko)
                return orig(self, t, learn, heikko)
            VK.iq_close = vakoilu
            try:
                txt, st, lagn, why, bd = oppi_run(c1x, 2.4, [(rate, 6000)], pcap=F.PCAP_OVER_MAX_BAR)
            finally:
                VK.iq_close = orig
            check('12 c1x=%d: %d/s -> heikko=%s askeleen aikana' % (c1x, rate, odotus),
                  why == 'kswp_done' and len(saadut) > 10 and set(saadut[-8:]) == {odotus}, (why, saadut[-8:]))

    print('RESULT: %d failed' % len(fails))
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
