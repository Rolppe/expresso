"""Miksi paine ylittaa rajan 9,5 bar pidossa (T88): jokainen ylitys jaetaan sita edeltaneiden iskujen mukaan.

Lukee IS-rivit pidosta (EB_HOLD-EB_END, iskuvali_loki.pidot). Ylitys = paikallinen huippu yli RAJA. Huipun isku on viimeisin isku
kohdissa n-4...n-2 (iskuvaste: paine nousee 2-3 jaksoa iskun jalkeen), ja sen paatospaine on p[n-2] iskuun nahden.
pari = edellinen isku enintaan 4 jaksoa ennen huipun iskua, eli sen paine ei viela nakynyt paatoksessa; muut = yksi isku.
Ajo: python3 huippu_loki.py loki...
"""
import sys
from iskuvali_loki import pidot
RAJA, SP = 9.5, 9.0


def main():
    for f in sys.argv[1:]:
        for i, (u, p) in enumerate(pidot(f)):
            k = [n for n in range(2, len(u)) if u[n]]
            print('%s uutto %d: jaksoja %d iskuja %d huippu %.2f' % (f.split('/')[-1], i + 1, len(p), len(k), max(p) if p else 0))
            L = {'pari': [], 'yksi': []}
            for x, n in enumerate(k):
                if n + 4 >= len(p): continue
                v = n - k[x - 1] if x else 99
                h = max(p[n + 2:n + 5])
                L['pari' if v <= 4 else 'yksi'].append((h, p[n - 2], v, n))
            for t, q in L.items():
                if not q: continue
                y = [z for z in q if z[0] > RAJA]
                print('  %s: iskuja %d, huippu ka %.2f suurin %.2f, yli %.1f: %d, paatospaine ka %.2f' % (
                    t, len(q), sum(z[0] for z in q) / len(q), max(z[0] for z in q), RAJA, len(y), sum(z[1] for z in q) / len(q)))
                for h, d, v, n in sorted(y, reverse=True)[:5]: print('     huippu %.2f paatos %.2f vali %d kohta %d' % (h, d, v, n))


if __name__ == '__main__': main()
