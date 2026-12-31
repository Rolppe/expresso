"""Opin alaraja (V-5137, T92): uuton nousun G pakotettuna, pidon hajonta ja suurin paine. Mista G:sta alkaen pito heiluu?

g = nousun alussa kaytetty eb_g ja pidon alussa _eb_ramp_g:n tulos (molemmat pakotettu); 0 = oppi vapaana (alku 30,32),
jolloin opittu G tulostuu: alaraja ei saa hylata mallin oikeita arvoja. Negatiivinen = tallennettu alku -g, oppi vapaana
(EB_G_MIN mukana). Pakotettu G ohittaa pidossa alarajan.
Ajo: python3 opin_alaraja_sim.py [siemenia]
"""
import math, multiprocessing, os, sys
import esiuutto_smoke as S
F = S.F
GT = (0.0, -4.71, 4.71, 6.0, 8.0, 10.0, 12.0, 17.0, 30.0)
TAP = ('26b', '25b', 'kahva', 'kasvu')


def aja(a):
    tap, g, seed = a
    turns, st = None, tap
    if tap == 'kahva': S.STATES8[tap] = (0.27, S.tau_for_need8(0.27, 0.36))     # tarve 0,36 kuten painekahvalla (T91)
    if tap == 'kasvu':
        S.STATES8[tap] = (0.27, S.tau_for_need8(0.27, 0.25))
        turns = [(us, S.tau_for_need8(0.27, n)) for us, n in ((600000, 0.47), (1200000, 0.6), (2500000, 0.83))]
    bd = S.brew_bd(st, seed, True, turns)
    bd.temperature_sensor, bd.eu_c1x = S.C1Exec(), 1
    bd.eb_g, bd.eb_tau, bd.eb_x = abs(g) or 30.32, 0.88, 0.0
    orig, opittu = F._eb_ramp_g, []

    def ramp_g(*k):
        opittu.append(orig(*k)[0])
        return (g, 1.0) if g > 0.0 else orig(*k)
    F._eb_ramp_g = ramp_g
    try: txt, stamps = S.run_brew(bd, 14.0, bim=1, seed=seed)
    finally: F._eb_ramp_g = orig
    tc = [t for t, x in stamps if x.startswith('EB_CURVE')][0]
    pr = [(t, v) for t, v in S.p100(bd.plant.probe) if t >= tc]
    base, rad = S.num(txt, 'EB_CURVE', 'base'), S.num(txt, 'EB_START', 'rad')
    e = [v - F._eb_ramp(base, F.EB_RAMP_BAR_PER_S, 8.0, (t - tc) / 1e6, rad, F.EB_FOOT_S)[0]
         for t, v in pr if t <= tc + 3500000]
    pito = [v for t, v in pr if t > tc + 3500000]
    ka = sum(pito) / len(pito)
    return (min(e), max(v for _, v in pr), ka, math.sqrt(sum((v - ka) ** 2 for v in pito) / len(pito)),
            min(pito), opittu[-1] if opittu else 0.0, 0 if 'EB_HOLD ' in txt else 1)


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 16
    js = [(tap, g, 300 + s) for tap in TAP for g in GT for s in range(n)]
    with multiprocessing.get_context('fork').Pool(os.cpu_count() or 1) as pool: res = pool.map(aja, js, chunksize=1)
    print('%-6s %5s | %6s %6s %6s | %6s %6s %6s | opittu G min..max | eipitoa' % (
        'tapaus', 'G', 'alitus', 'max', 'pitomin', 'pito', 'sd ka', 'sd max'))
    for i in range(0, len(js), n):
        z = list(zip(*res[i:i + n]))
        print('%-6s %5.2f | %6.2f %6.2f %6.2f | %6.2f %6.3f %6.3f | %5.1f..%5.1f | %d' % (
            js[i][0], js[i][1], min(z[0]), max(z[1]), min(z[4]), sum(z[2]) / n, sum(z[3]) / n, max(z[3]),
            min(z[5]), max(z[5]), sum(z[6])))


if __name__ == '__main__': main()
