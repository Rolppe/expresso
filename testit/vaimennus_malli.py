#!/usr/bin/env python3
"""vaimennus_malli.py - pidon vaimennus uuttoasennossa (V-3601, TILAUS-C), ilman laitetta.

Laite 5b5bd14, 30.12.2026: lasku ohjauksella 0 on 7-10 bar/s ja pidon tarve ~0,17, eli isku ~1 bar 9 barissa; pidossa
piikkeja 11,6-11,9 bar. Malli (esiuutto_smoke-Plant) asetetaan samaan laskuun, ja saatovaihtoehdot ajetaan samoilla
siemenilla. Kaanto: tarve 0,17 -> 0,35 (6 s) -> 0,17 (11 s) kuten kuristimen kaanto.

    python3 testit/vaimennus_malli.py [siemenia] [lasku bar/s] [ensimmainen siemen] [vaihtoehto,...]
"""
import multiprocessing
import statistics as st
import sys

import esiuutto_smoke as S

ARG = sys.argv[1:] + ['8', '8.5', '0', ''][len(sys.argv) - 1:]
F, TARGET, NEED, FALL = S.F, 9.0, 0.17, float(ARG[1])
VAR = {                       # muut kuin koodissa: vakio-P ja -I ilman G-riippuvuutta (EB_PI_G0)
    'koodissa':   {},
    'vanha':      dict(EB_KP=0.2, EB_KI_X=3.0),
    'I/2':        dict(EB_KP=0.2, EB_KI_X=1.5),
    'I/3':        dict(EB_KP=0.2, EB_KI_X=1.0),
    'D x3':       dict(EB_KP=0.2, EB_KI_X=3.0, EU_KD_G_HOLD=0.3),
    'I/2 D x3':   dict(EB_KP=0.2, EB_KI_X=1.5, EU_KD_G_HOLD=0.3),
    'P/2':        dict(EB_KP=0.1, EB_KI_X=3.0),
    'P/2 I/2':    dict(EB_KP=0.1, EB_KI_X=1.5),
    'P/2 I/3':    dict(EB_KP=0.1, EB_KI_X=1.0),
    'P/2 I/3 D3': dict(EB_KP=0.1, EB_KI_X=1.0, EU_KD_G_HOLD=0.3),
}


def tau_for(s25, need):       # hidas vuoto: tarve TARGETissa = (p/2,5)^n * 2,5 / (50 s25 tau)
    return (TARGET / 2.5) ** S.M8['leak_n'] * 2.5 / (50.0 * s25 * need)


def case(a):
    name, lag, turn, seed = a
    if VAR[name]: F.EB_PI_G0, F.EB_PI_G1 = 1e6, 2e6
    for k, v in VAR[name].items(): setattr(F, k, v)
    s25 = FALL / (50.0 * NEED) * (S.M8['c0'] + 1 / (1 + TARGET) ** 2) / (S.M8['c0'] + 1 / 3.5 ** 2)
    tau = tau_for(s25, NEED)
    kw = dict(S.M8, lag_us=lag)
    turns = [(6000000, tau_for(s25, 0.35)), (11000000, tau)] if turn else None
    bd = S.BrewData(hold_s=3.0, phi_us=(3100.0 * seed) % 20000, delta=s25, tau=tau, noise=0.02, cyc_sd=0.25,
                    turns=turns, **kw)
    bd.learned_ff_pre, bd.eu_g_pre, bd.eu_coast_s, bd.eu_tau_pre = 2.5 / (50 * s25 * tau), 9.0, 0.1, 1.5
    bd.brew_p, bd.temperature_sensor, bd.eu_c1x = TARGET, S.C1Exec(), 1
    txt, stamps = S.run_brew(bd, 26.0, seed=seed)
    th = next((t for t, l in stamps if l.startswith('EB_HOLD')), None)
    if th is None: return name, lag, turn, None
    pr = S.p100(bd.plant.probe)
    if turn:                  # aika (s), jonka jalkeen 0,5 s:n keskiarvo pysyy +-0,4 barissa, ja suurin poikkeama
        r = []
        for t0, _ in bd.plant.turn_at:
            w = [(t, p) for t, p in pr if t0 <= t < t0 + 4500000]
            m = [(w[i][0], st.fmean(p for _, p in w[i - 50:i])) for i in range(50, len(w))]
            bad = [t for t, p in m if abs(p - TARGET) > 0.4]
            r += [(bad[-1] - t0) / 1e6 if bad else 0.0, max((abs(p - TARGET) for _, p in w), default=9.0)]
        return name, lag, turn, r
    h = [p for t, p in pr if th + 1000000 <= t <= th + 15000000]
    return name, lag, turn, [st.pstdev(h), max(h) - TARGET, min(h) - TARGET, st.fmean(h) - TARGET,
                             (min((p, t) for t, p in pr if th + 1000000 <= t <= th + 15000000)[1] - th) / 1e6]


if __name__ == '__main__':
    n, s0 = int(ARG[0]), int(ARG[2])
    VAR = {k: v for k, v in VAR.items() if not ARG[3] or k in ARG[3].split(',')}
    jobs = [(v, lag, k, s) for v in VAR for lag in (10000, 40000, 70000) for k in (0, 1) for s in range(s0, s0 + n)]
    with multiprocessing.Pool(maxtasksperchild=1) as pool: res = pool.map(case, jobs, chunksize=1)
    print('PITO: sd ka | max ka/pahin | min pahin | ka    KAANTO: toipuminen 1 ka/pahin, poikkeama | 2 samoin    (ei pitoa)')
    for lag in (10000, 40000, 70000):
        print('viive %d ms' % (lag // 1000))
        for v in VAR:
            a, b = ([r for x, l, k, r in res if (x, l, k) == (v, lag, q) and r] for q in (0, 1))
            if not a or not b: print('  %-11s ei pitoa' % v); continue
            c, d = list(zip(*a)), list(zip(*[r for r in b if len(r) == 4])) or [[9]] * 4
            f = st.fmean
            print('  %-11s %.2f | %+.2f %+.2f | %+.2f (%.1f s) | %+.2f    %.1f %.1f, %.1f | %.1f %.1f, %.1f   (%d)' % (
                v, f(c[0]), f(c[1]), max(c[1]), min(c[2]), c[4][c[2].index(min(c[2]))], f(c[3]), f(d[0]), max(d[0]), f(d[1]), f(d[2]), max(d[2]),
                f(d[3]), 2 * n - len(a) - len(b)))
