#!/usr/bin/env python3
"""iskuraja_kaanto_sim.py — iskusaannon (decide_pred, T88) tarpeen arvio kuristimen kaannossa (TILAUS-C) ja tasaisessa pidossa.

int = uff + EU_KI*integ (hidas), p = + P-termi, u = koko saadin (P + D), kix = integraali x kerroin, ds = delta-sigma ennen T88:aa,
obsM = tarve mitattuna viimeisesta M jaksosta (iskuraja_sim.mitattu_tarve), suodatus 0,15; o = kynnys 0,13 bar alempana
K/R = koodin saanto (EB_KI_X 6), EB_ISKU_BAR = K, mallin todellinen isku R bar 8 barissa
K/R/W/V = sama, vanhimman matkalla olevan iskun paino W ja vuoto V jaksolta (iskuraja_sim.paino_paatos)
Ajo: python3 iskuraja_kaanto_sim.py [siemenia] [koko | paino]
"""
import multiprocessing, os, sys
import esiuutto_smoke as S
from iskuraja_sim import PAINOT, mitattu_tarve, paino_paatos
F = S.F
VAR = ('ds', 'int', 'p', 'u', 'kix2', 'kix3', 'kix2p', 'obs8', 'obs12', 'obs8o', 'obs12o')
VAR_I = tuple('%.1f/%.2f' % (k, r) for r in (0.7, 0.84, 1.03) for k in (0.7, 0.8, 0.9))
VAR_P = tuple('%.1f/%.2f/%.1f/%.1f' % (k, r, w, n) for r in (0.84, 1.03) for k, w, n in PAINOT)
ISKU0 = F.EB_ISKU_BAR
KI0, KT0 = 3.0, 3.0            # ennen T88:aa; koodissa EB_KI_X = 6 = kix2


def aja(a):
    v, seed = a
    x = 3.0 if 'kix3' in v else 2.0 if 'kix2' in v or '/' in v else 1.0
    k, r, *pv = map(float, v.split('/')) if '/' in v else (ISKU0, 0.0)
    F.EB_ISKU_BAR, s25 = k, r * S.kappa8(8.0) if r else 0.27       # s25 = isku 2,5 barissa
    tau = lambda n: S.tau_for_need8(s25, n)
    S.STATES8['kaanto'] = (s25, tau(0.3))
    F.EB_KI_X, F.EU_KI_TAIL_X = KI0 * x, KT0 * x
    orig, st = F.Iskuajastin.decide_pred, {'h': [], 'n': None}

    paatos = paino_paatos(*pv) if pv else orig

    def decide(self, p, sp, need):
        L = sys._getframe(1).f_locals
        if v == 'ds': return self.decide_ds(L['us'])
        if v == 'p' or v.endswith('2p'): need += L['kp'] * L['e']
        elif v == 'u': need = L['us']
        elif v.startswith('obs'):
            o = mitattu_tarve(st['h'] + [(p, 0)], int(v[3:].rstrip('o')))
            if o is not None:
                st['n'] = need if st['n'] is None else st['n'] + 0.15 * (o - st['n'])
                need = st['n']
            if v.endswith('o'): sp -= 0.13
        paatos(self, p, sp, need)
        st['h'].append((p, 1 if self.pump_next else 0))

    F.Iskuajastin.decide_pred = decide
    try:
        bd = S.brew_bd('kaanto', seed, True, turns=[(4000000, tau(0.6)), (7000000, tau(0.2))])
        bd.temperature_sensor, bd.eu_c1x = S.C1Exec(), 1
        S.run_brew(bd, 19.0, bim=1, seed=seed, stall_hz=5.0)
    finally: F.Iskuajastin.decide_pred = orig
    pr, tt = S.p100(bd.plant.probe), [t for t, _ in bd.plant.turn_at]
    seg = [p for t, p in pr if tt[0] - 2e6 <= t < tt[0]]
    m = sum(seg) / len(seg)
    sd = (sum((q - m) ** 2 for q in seg) / len(seg)) ** 0.5
    r = [S.turn_metrics(pr, t) for t in tt]
    return r[0][0], r[1][0], r[0][1], r[1][1], m - 8.0, sd, max(p for t, p in pr if t > tt[1])


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 8
    var = VAR_P if 'paino' in sys.argv else VAR_I if 'koko' in sys.argv else VAR
    js = [(v, s) for v in var for s in range(240, 240 + n)]
    with multiprocessing.Pool(max(1, (os.cpu_count() or 4) - 2)) as pool: res = pool.map(aja, js, 1)
    print('saanto  kaanto1 ka/max >1s  kaanto2 ka/max >1s  ero1   ero2 | pito-8   sd  | huippu')
    for i, v in enumerate(var):
        z = list(zip(*res[i * n:(i + 1) * n]))
        ka = [sum(c) / n for c in z]
        print('%-16s %.2f %.2f  %d/%d   %.2f %.2f  %d/%d  %+.3f %+.3f | %+.3f %.3f | %.2f' % (
            v, ka[0], max(z[0]), sum(c > 1 for c in z[0]), n, ka[1], max(z[1]), sum(c > 1 for c in z[1]), n, ka[2], ka[3],
            ka[4], ka[5], max(z[6])))


if __name__ == '__main__': main()
