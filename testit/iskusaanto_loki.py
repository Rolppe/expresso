"""Iskut vs. saanto laitteen IS-riveista (T88, TILAUS-ISKU-RAJA): isku aina alle tavoitteen, ei koskaan ylla.

Tulostaa: mitattu paine (isku jaa valiin alla / tehdaan ylla), integraali pidossa, iskuvalit jaksoina ja mika tarve (need)
selittaa paatokset parhaiten decide_predin kaavalla (0,7 bar, 4 jaksoa). Yksi uutto per loki, rivit alkavat 'IS '.
Ajo: python3 iskusaanto_loki.py [--tavoite 9.0] loki...
"""
import re, sys
from iskuvaste_loki import lue
BAR, V = 0.7, 4


def main():
    a, sp = sys.argv[1:], 9.0
    if a and a[0] == '--tavoite': sp, a = float(a[1]), a[2:]
    for f in a:
        u, p = lue(f)
        i = sorted(float(m.group(1)) for r in open(f, errors='replace')
                   for m in [re.match(r'EU \d+ \S+ %.2f \S+ \S+ 4 .* i=(\S+)' % sp, r)] if m)
        ala = [x for x, y in zip(u, p) if y < sp]
        yla = [x for x, y in zip(u, p) if y >= sp]
        print('%s jaksoja=%d' % (f.split('/')[-1], len(u)))
        print('  mitattu: alla ilman iskua %.0f %%, ylla isku %.0f %%' % (100 - 100 * sum(ala) / len(ala), 100 * sum(yla) / len(yla)))
        if i: print('  integraali pidossa: min %.2f mediaani %.2f max %.2f' % (i[0], i[len(i) // 2], i[-1]))
        k = [n for n in range(len(u)) if u[n]]
        d = [y - x for x, y in zip(k, k[1:])]
        print('  iskuvali (jaksoa: kpl)', {x: d.count(x) for x in sorted(set(d))})
        t = []
        for lag in (0, 1, 2):
            for c in range(0, 31):
                N = range(8, len(u))
                ok = sum((p[n - lag] + BAR * (sum(u[n - V:n]) - V * c / 100) < sp) == (u[n] == 1) for n in N)
                t.append((ok / len(N), lag, c / 100))
        print('  paras selitys: osuma %.3f, viive %d, tarve %.2f' % max(t))


main()
