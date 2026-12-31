"""T97: uuton nousun nopeus: 4 bar/s kayra (keittimessa) vastaan nopeampi suora ja taysi teho kaareen asti.

nopeus = EB_RAMP_BAR_PER_S; 'taysi' = 40 bar/s ilman alkujalkaa (EB_FOOT_S 0): pumppu iskee lahes joka jaksossa kaaren alkuun asti.
Kaari (brt:) ja pito ovat laiteohjelmiston omat. isku K/R = EB_ISKU_BAR K, mallin todellinen isku R bar 8 barissa.
suora % = iskuosuus kayran alusta kaaren alkuun (asetusarvo), kaari % = kaaren alusta tavoitteeseen
s = aika kayran alusta paineeseen tavoite - 0,3 bar (ka); max = ka / pahin huippu 5 s:ssa; pohja = pahin paine 3 s huipun jalkeen
sd = pidon hajonta (5 s kayran alusta loppuun); G opittu = ajot, joissa uutto oppi G:n (eb_g muuttui alkuarvosta 15); G ka/sd = opitut
Ajo: python3 nousu_nopeus_sim.py [siemenia]
"""
import math, multiprocessing, os, sys
import esiuutto_smoke as S
F, U = S.F, S.U
NOPEUS = {'4': (4.0, 0.5), '8': (8.0, 0.5), '16': (16.0, 0.5), 'taysi': (40.0, 0.0)}
KAHVA = {'kahva16': 0.16, 'kuristin50': 0.5}
ISKUT = ((0.7, 0.84), (0.9, 0.84), (0.7, 1.03), (0.9, 1.03))
TAVOITE = 8.0


def pct(z):
    return 100.0 * sum(1 for x in z if x[3]) / max(1, len(z))


def aja(a):
    nimi, (k, r_isku), tapaus, seed = a
    F.EB_RAMP_BAR_PER_S, F.EB_FOOT_S = NOPEUS[nimi]
    F.EB_ISKU_BAR = k
    s25 = r_isku * S.kappa8(8.0)
    S.STATES8['kasvu'] = (s25, S.tau_for_need8(s25, KAHVA[tapaus]))
    bd = S.brew_bd('kasvu', seed, True, None)
    bd.temperature_sensor, bd.eu_c1x = S.C1Exec(), 1
    bd.eb_g, bd.eb_tau, bd.eb_x = 15.0, 0.9, 0.0
    rec, orig = [], F.Iskuajastin.decide_pred

    def decide(self, p, sp, need):
        orig(self, p, sp, need)
        rec.append((U.us, sp, p, self.pump_next))

    F.Iskuajastin.decide_pred = decide
    try: txt, stamps = S.run_brew(bd, 14.0, bim=1, seed=seed)
    finally: F.Iskuajastin.decide_pred = orig
    tc = [t for t, x in stamps if x.startswith('EB_CURVE')][0]
    rad = S.num(txt, 'EB_START', 'rad')
    kaari = TAVOITE - rad * (1.0 - F.EB_BARS_PER_S / math.hypot(F.EB_BARS_PER_S, F.EB_RAMP_BAR_PER_S))   # sivuamispiste
    pr = [(t, v) for t, v in S.p100(bd.plant.probe) if t >= tc]
    rr = [x for x in rec if x[0] >= tc]
    su = [x for x in rr if x[1] < kaari]
    ka = [x for x in rr if kaari <= x[1] < TAVOITE]
    ts = [t for t, v in pr if v >= TAVOITE - 0.3]
    huippu, th = max((v, t) for t, v in pr if t <= tc + 5000000)
    pohja = min([v for t, v in pr if th < t <= th + 3000000] or [huippu])
    loppu = [v for t, v in pr if t > tc + 5000000]
    m = sum(loppu) / len(loppu)
    return (pct(su), len(su), pct(ka), (ts[0] - tc) / 1e6 if ts else 14.0, huippu, pohja,
            math.sqrt(sum((v - m) ** 2 for v in loppu) / len(loppu)), int(bd.eb_g != 15.0),
            int(not any(x.startswith('EB_HOLD') for _, x in stamps)), bd.eb_g if bd.eb_g != 15.0 else None)


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 12
    js = [(v, i, t, 260 + s) for t in KAHVA for i in ISKUT for v in NOPEUS for s in range(n)]
    with multiprocessing.get_context('fork').Pool(os.cpu_count() or 1) as pool: res = pool.map(aja, js, chunksize=1)
    print('%-10s %-9s %-6s %7s %6s %7s %5s %11s %6s %5s %8s %7s %10s' % (
        'tapaus', 'isku K/R', 'nopeus', 'suora %', 'jaks.', 'kaari %', 's', 'max ka/pah', 'pohja', 'sd', 'G opittu', 'eipitoa', 'G ka/sd'))
    for i in range(0, len(js), n):
        v, k, t, _ = js[i]
        z = list(zip(*res[i:i + n]))
        c = [sum(x) / n for x in z[:-1]]
        g = [x for x in z[-1] if x is not None]
        gm = sum(g) / max(1, len(g))
        print('%-10s %.1f/%.2f  %-6s %7.0f %6.0f %7.0f %5.2f %5.2f/%5.2f %6.2f %5.2f %5d/%d %7d %5.1f/%4.1f' % (
            t, k[0], k[1], v, c[0], c[1], c[2], c[3], c[4], max(z[4]), min(z[5]), c[6], sum(z[7]), n, sum(z[8]),
            gm, math.sqrt(sum((x - gm) ** 2 for x in g) / max(1, len(g)))))


if __name__ == '__main__': main()
