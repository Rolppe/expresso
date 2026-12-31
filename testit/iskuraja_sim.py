"""TILAUS-ISKU-RAJA (T88): iskun paatos suoraan paineesta vastaan delta-sigma, uuton nousu ja pito (vaiheet 3-4).

nyky  = delta-sigma (decide_ds)
suora = isku aina, kun jakson paine p < sp, ei koskaan, kun p >= sp
suora5 = sama 5 jakson keskiarvosta p5
enn   = sama ennustetusta paineesta: p + matkalla olevat iskut - vuoto viiveen aikana (iskun koko mallista x kerroin)
kiin  = enn, jossa isku on vakio k (bar) ja viive n jaksoa kuten laitteessa voisi olla (iskuvaste_loki.py: 0,70-0,76 bar,
        vaikutus 2-3 jaksoa iskukohdasta = 3-4 jaksoa paatoksesta)
koodi = laiteohjelmiston oma paatos (decide_pred), pitaa olla sama kuin kiin0.7/4; nyky = delta-sigma ennen T88:aa
obsM-x = decide_pred, tarve mitatusta vuodosta M jaksolta, kynnys x bar alempana; tosi0-x = sama mallin oikealla tarpeella
kokoK/R = decide_pred, EB_ISKU_BAR = K, mallin todellinen isku R bar 8 barissa (laite 0,84 ja 1,03: iskuvali_loki.py)
painoK/R wW vV = kuten koko, mutta vanhimman matkalla olevan iskun paino W ja vuoto V jaksolta (T98: W 0,5)
tarve = pidon mediaani, vali3 = % iskuvaleista enintaan 3 jaksoa
Ajo: python3 iskuraja_sim.py [siemenia] [kiin | tarve | koko | paino [vaste]]      kiin = nyky, suora ja kiin-saannot, tapauksina myos painekahvan tarpeet
"""
import math, multiprocessing, os, sys
import esiuutto_smoke as S
F, U = S.F, S.U
ISKU0 = F.EB_ISKU_BAR
VAR = (('nyky', 0), ('suora', 0), ('suora5', 0), ('enn', 1.0), ('enn', 0.6), ('enn', 1.5))
VAR_K = (('nyky', 0), ('suora', 0), ('kiin', (0.7, 3)), ('kiin', (0.7, 4)), ('kiin', (0.7, 5)), ('kiin', (0.5, 4)),
         ('kiin', (0.9, 4)), ('koodi', 0))
KAHVA = {'kahva16': 0.16, 'kahva36': 0.36}     # pidon tarve painekahvalla klo 23.33 ja 22.44 (T91)
VAR_T = (('nyky', 0), ('koodi', 0), ('obs', (8, 0.0)), ('obs', (12, 0.0)), ('obs', (8, 0.13)), ('obs', (12, 0.13)),
         ('tosi', (0, 0.0)), ('tosi', (0, 0.13)), ('tosi', (0, 0.2)))
VAR_I = tuple(('koko', (k, r)) for r in (0.7, 0.84, 1.03) for k in (0.7, 0.8, 0.9))
PAINOT = ((0.7, 1.0, 4), (0.9, 1.0, 4)) + tuple((k, 0.5, v) for v in (4, 3.5) for k in (0.7, 0.8, 0.9))
VAR_P = tuple(('paino', (k, r, w, v)) for r in (0.84, 1.03) for k, w, v in PAINOT)
N_VIIVE = 4            # jaksoja paatoksesta mittaukseen (arvio): kohta 1-2 + iskun viive 40 ms + jakson keskiarvo


def mitattu_tarve(h, m):
    """Tarve mitatusta vuodosta: iskut m jaksolta (viive EB_ISKU_N) - paineen muutos / iskun koko. h = [(p, isku)], None = liian lyhyt."""
    if len(h) < m + F.EB_ISKU_N: return None
    k = sum(b for _, b in h[-m - F.EB_ISKU_N:-F.EB_ISKU_N])
    return (k - (h[-1][0] - h[-m][0]) / F.EB_ISKU_BAR) / m


def paino_paatos(w, nv):
    """decide_pred, jossa vanhin matkalla oleva isku painaa w (koodissa 1) ja vuoto lasketaan nv jaksolta (koodissa EB_ISKU_N)."""
    def decide(self, p, sp, need):
        n = sum(self.sent >> i & 1 for i in range(F.EB_ISKU_N - 1)) + w * (self.sent >> (F.EB_ISKU_N - 1) & 1)
        self.pump_next = p + F.EB_ISKU_BAR * (n - nv * max(0.0, min(1.0, need))) < sp
        self.sent = ((self.sent << 1) | (1 if self.pump_next else 0)) & ((1 << F.EB_ISKU_N) - 1)
        self.acc = 0.0
    return decide


def aja(a):
    nimi, k, tapaus, seed, g = a
    F.EB_ISKU_BAR = k[0] if nimi in ('koko', 'paino') else ISKU0
    s25 = k[1] * S.kappa8(8.0) if nimi in ('koko', 'paino') else 0.27      # isku 2,5 barissa
    if tapaus == 'kasvu':
        S.STATES8['kasvu'] = (s25, S.tau_for_need8(s25, 0.25))
        turns = [(us, S.tau_for_need8(s25, n)) for us, n in ((600000, 0.47), (1200000, 0.6), (2500000, 0.83))]
    else:
        S.STATES8['kasvu'] = (s25, S.tau_for_need8(s25, 0.5))
        turns = None
    if tapaus in KAHVA: S.STATES8['kasvu'] = (s25, S.tau_for_need8(s25, KAHVA[tapaus]))
    bd = S.brew_bd('kasvu', seed, True, turns)
    bd.temperature_sensor, bd.eu_c1x = S.C1Exec(), 1
    bd.eb_g, bd.eb_tau, bd.eb_x = g, 0.9, 0.0
    pl, rec, hist, orig = bd.plant, [], [], F.Iskuajastin.decide_pred
    paatos = paino_paatos(*k[2:]) if nimi == 'paino' else orig
    ph, st = [], {'n': None}      # obs: (paine, isku) ja suodatettu tarve

    def decide(self, p_, sp_, need):
        L = sys._getframe(1).f_locals
        p, sp = L['p'], L['sp']
        if nimi == 'nyky': self.decide_ds(L['us'])
        elif nimi in ('koodi', 'koko', 'paino'): paatos(self, p_, sp_, need)
        elif nimi in ('obs', 'tosi'):     # k = (mittausikkuna, kynnyksen siirto alas bar); tosi = mallin oikea tarve
            if nimi == 'tosi': need = KAHVA.get(tapaus, 0.5)
            else:
                o = mitattu_tarve(ph + [(p, 0)], k[0])
                if o is not None:
                    st['n'] = need if st['n'] is None else st['n'] + 0.15 * (o - st['n'])
                    need = st['n']
            orig(self, p_, sp_ - k[1], need)
        else:
            x = p
            if nimi == 'suora5': x = L['p5']
            if nimi in ('enn', 'kiin'):
                isku, nv = k if nimi == 'kiin' else (k * pl.delta / pl.kappa(max(p, 0.5)), N_VIIVE)
                tarve = max(0.0, min(1.0, L['uff'] + F.EU_KI * L['integ']))
                x = p + isku * (sum(hist[-nv:]) - nv * tarve)
            self.pump_next, self.acc = x < sp, 0.0
        hist.append(1 if self.pump_next else 0)
        ph.append((p, hist[-1]))
        rec.append((U.us, sp, p, pl.p + pl.pf, self.pump_next, need))

    F.Iskuajastin.decide_pred = decide
    try: txt, stamps = S.run_brew(bd, 14.0, bim=1, seed=seed)
    finally: F.Iskuajastin.decide_pred = orig
    tc = [t for t, x in stamps if x.startswith('EB_CURVE')][0]
    th = [t for t, x in stamps if x.startswith('EB_HOLD')]
    base, rad = S.num(txt, 'EB_CURVE', 'base'), S.num(txt, 'EB_START', 'rad')
    pr = [(t, v) for t, v in S.p100(pl.probe) if t >= tc]
    e = [v - F._eb_ramp(base, F.EB_RAMP_BAR_PER_S, 8.0, (t - tc) / 1e6, rad, F.EB_FOOT_S)[0]
         for t, v in pr if t <= tc + 3500000]
    loppu = [v for t, v in pr if t > tc + 5000000]
    ka = sum(loppu) / len(loppu)
    r = [x for x in rec if x[0] >= tc]

    pito = [x for x in rec if x[0] >= tc + 5000000]
    ki = [i for i, x in enumerate(pito) if x[4]]
    vali = [b - a for a, b in zip(ki, ki[1:])]

    def osuus(i, alle, isku):
        n = [x for x in r if (x[i] < x[1]) == alle]
        return 100.0 * sum(1 for x in n if x[4] == isku) / max(1, len(n))

    return (min(e), max(e), math.sqrt(sum(x * x for x in e) / len(e)), max(v for _, v in pr), ka,
            math.sqrt(sum((v - ka) ** 2 for v in loppu) / len(loppu)),
            osuus(2, True, False), osuus(2, False, True), osuus(3, True, False), osuus(3, False, True), 0 if th else 1,
            sorted(x[5] for x in pito)[len(pito) // 2], 100.0 * sum(d <= 3 for d in vali) / max(1, len(vali)),
            ([0.0, 0.0] + [float(x[4]) for x in r], [x[2] for x in r]))


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 12
    tarve = 'tarve' in sys.argv
    koko = 'koko' in sys.argv
    paino = 'paino' in sys.argv
    kiin = tarve or koko or paino or 'kiin' in sys.argv
    var = VAR_P if paino else VAR_I if koko else VAR_T if tarve else VAR_K if kiin else VAR
    js = [(v, k, tap, 260 + s, g) for tap in ('kasvu', 'tasainen') + (tuple(KAHVA) if kiin else ())
          for g in ((15.0,) if kiin else (15.0, 30.0)) for v, k in var for s in range(n)]
    with multiprocessing.get_context('fork').Pool(os.cpu_count() or 1) as pool: res = pool.map(aja, js, chunksize=1)
    if 'vaste' in sys.argv:       # mallin oma iskuvaste samalla sovituksella kuin laitteen loki (vain koodin kaava)
        from pulssi_ennuste import is_h
        for r in (0.84, 1.03):
            is_h([('%s %.2f #%d' % (j[2], r, j[3]), z[-1][0][:len(z[-1][1])], z[-1][1]) for j, z in zip(js, res)
                  if j[1] == (0.7, r, 1.0, 4) and j[2] in KAHVA], 4, 50)
        return
    print('alitus, yli = pahin (nousu 3,5 s), rms = ka, max = pahin, pito ka/sd = 5 s kayran alusta loppuun')
    print('vali/lisa = % jaksoista: alla ilman iskua / ylla isku; M = mitattu p, T = mallin tosi paine paatoshetkella')
    print('%-9s %3s %-22s %6s %6s %5s %6s %6s %5s | %5s %5s | %5s %5s | eipitoa tarve vali3' % (
        'tapaus', 'G', 'saanto', 'alitus', 'yli', 'rms', 'max', 'pito', 'sd', 'valiM', 'lisaM', 'valiT', 'lisaT'))
    for i in range(0, len(js), n):
        v, k, tap, _, g = js[i]
        z = list(zip(*res[i:i + n]))
        m = [sum(x) / len(x) for x in z[:-1]]
        print('%-9s %3.0f %-22s %6.2f %6.2f %5.2f %6.2f %6.2f %5.2f | %5.1f %5.1f | %5.1f %5.1f | %d %5.2f %4.0f' % (
            tap, g, v + ('%.1f/%d' % k if v == 'kiin' else '%d-%.2f' % k if v in ('obs', 'tosi') else '%.1f/%.2f' % k if v == 'koko' else '%.1f/%.2f w%.1f v%.1f' % k if v == 'paino' else 'x%.1f' % k if k else ''), min(z[0]), max(z[1]), m[2], max(z[3]), m[4], m[5],
            m[6], m[7], m[8], m[9], sum(z[10]), m[11], m[12]))


if __name__ == '__main__': main()
