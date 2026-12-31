"""Miksi keitin iskee 3 jakson valein pidossa (T88, TILAUS-ISKU-RAJA): paine paatoshetkella ja kaavan iskun koko.

Lukee aikaleimallisen lokin, jakaa uutot (EB_CURVE) ja kayttaa pidon (EB_HOLD-EB_END) IS-rivit. Paatos kohdalle n tehtiin
paineesta p[n-2] (iskusaanto_loki.py: viive 2).
1. osa: paatospaineet ennen 3 jakson valia ja muita valeja, seka 2. iskun raja sp - BAR * (1 - 4 * tarve).
2. osa (lokista, ei silmukkaa): kuinka moni 3 jakson valin 2. isku jaisi pois, jos kaavan iskun koko olisi BAR.
3. osa: loki sovitettuna lineaarimalliin (iskuvaste_loki.py) suljetussa silmukassa, jaannoskohina arvottuna.
Ajo: python3 iskuvali_loki.py [--tarve 0.09] loki
"""
import random, re, sys
from iskuvaste_loki import sovita, N
SP, V = 9.0, 4


def pidot(f):
    o, c = [], None
    for r in open(f, errors='replace'):
        m = re.search(r'\b((?:IS|EB_\w+) .*)', r)
        if not m: continue
        s = m.group(1)
        if s.startswith('EB_HOLD'): c = ([], []); o.append(c)
        elif s.startswith('EB_END '): c = None
        elif c and s.startswith('IS '):
            for k in s.split()[2:]:
                v = k.split(',')
                if len(v) == 5: c[0].append(1.0 if v[0] == '1' else 0.0); c[1].append(int(v[4]) / 1000.0)
    return o


def ms(x):
    k = sum(x) / len(x)
    return k, (sum((v - k) ** 2 for v in x) / len(x)) ** 0.5


def silmukka(b, e, bar, need, n=6000):
    r, U, P = random.Random(1), [0.0] * 20, [SP] * 20
    for _ in range(n):
        un = 1.0 if P[-2] + bar * (sum(U[-V:]) - V * need) < SP else 0.0
        P.append(P[-1] + sum(b[j] * U[-j] for j in range(1, N)) + b[0] * un - b[N] + r.choice(e))
        U.append(un)
    k = [i for i in range(100, len(U)) if U[i]]
    d = [y - x for x, y in zip(k, k[1:])]
    return ms(P[100:]) + (max(P[100:]), 100.0 * sum(x <= 3 for x in d) / len(d))


def main():
    a, need = sys.argv[1:], 0.09
    if a[0] == '--tarve': need, a = float(a[1]), a[2:]
    for i, (u, p) in enumerate(pidot(a[0])):
        k = [n for n in range(2, len(u)) if u[n]]
        q = [(p[x - 2], p[y - 2]) for x, y in zip(k, k[1:]) if y - x <= 3]
        m = [p[x - 2] for x, y in zip(k, k[1:]) if y - x > 3]
        print('uutto %d: jaksoja %d, iskuvaleja %d, enintaan 3 jaksoa %d' % (i + 1, len(u), len(k) - 1, len(q)))
        print('  3 jakson vali: 1. isku paineesta %.2f (sd %.2f), 2. isku %.2f (sd %.2f), pudotus valissa %.2f' % (
            ms([x for x, _ in q]) + ms([y for _, y in q]) + (ms([x - y for x, y in q])[0],)))
        t = [p[n - 1] - p[n] for n in range(9, len(u)) if not sum(u[n - 4:n + 1])]
        print('  lasku ilman iskua 4 jaksoon: %.3f bar/jakso (sd %.3f)' % ms(t))
        X = [[u[n - j] for j in range(N)] + [-1.0] for n in range(N, len(u))]
        y = [p[n] - p[n - 1] for n in range(N, len(u))]
        b = sovita(X, y)
        e = [z - sum(c * v for c, v in zip(b, x)) for x, z in zip(X, y)]
        for bar in (0.6, 0.7, 0.8, 0.9, 1.0):
            r2 = SP - bar * (1 - V * need)
            print('  BAR %.1f: rajat %.2f / %.2f, 2. isku jaisi pois %d/%d | silmukka ka %.2f sd %.2f max %.2f vali3 %.0f %%' % (
                (bar, SP + bar * V * need, r2, sum(z >= r2 for _, z in q), len(q)) + silmukka(b, e, bar, need)))


if __name__ == '__main__': main()
