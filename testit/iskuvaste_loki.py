"""Iskun koko ja viive laitteen IS-riveista (T88, TILAUS-ISKU-RAJA): uuton pito, jaksoittain isku ja paine.

Sovitus (pienin neliosumma, harjanne pieni): p[n] - p[n-1] = summa_j b_j u[n-j] - a. u[n] = 1, jos kohta n iski.
b_j = paineen muutos (bar) j jaksoa (20 ms) iskukohdan jalkeen, a = vuoto bar/jakso, tarve = a / summa b (iskuosuus).
Hajonta (se) lohkoittain poistamalla (jackknife, 10 lohkoa). R2 kertoo, paljonko iskut selittavat paineen muutoksesta.
Ajo: python3 iskuvaste_loki.py [--alku N jaksoa ohi] loki...
"""
import sys
N = 9


def lue(f):
    u, p = [], []
    for r in open(f, errors='replace'):
        if not r.startswith('IS '): continue
        for k in r.split()[2:]:
            v = k.split(',')
            if len(v) == 5: u.append(1.0 if v[0] == '1' else 0.0); p.append(int(v[4]) / 1000.0)
    return u, p


def ratkaise(A, y):
    n = len(y)
    M = [A[i][:] + [y[i]] for i in range(n)]
    for i in range(n):
        k = max(range(i, n), key=lambda r: abs(M[r][i]))
        M[i], M[k] = M[k], M[i]
        for r in range(n):
            if r != i:
                f = M[r][i] / M[i][i]
                M[r] = [a - f * b for a, b in zip(M[r], M[i])]
    return [M[i][n] / M[i][i] for i in range(n)]


def sovita(X, y):
    m = len(X[0])
    A = [[sum(x[i] * x[j] for x in X) + (1e-3 if i == j else 0.0) for j in range(m)] for i in range(m)]
    return ratkaise(A, [sum(x[i] * z for x, z in zip(X, y)) for i in range(m)])


def main():
    a, alku = sys.argv[1:], 0
    if a and a[0] == '--alku': alku, a = int(a[1]), a[2:]
    for f in a:
        u, p = lue(f)
        i0 = max(N, alku + 1)
        X = [[u[n - j] for j in range(N)] + [-1.0] for n in range(i0, len(p))]
        y = [p[n] - p[n - 1] for n in range(i0, len(p))]
        b = sovita(X, y)
        L = len(X) // 10
        jk = [sovita(X[:i * L] + X[(i + 1) * L:], y[:i * L] + y[(i + 1) * L:]) for i in range(10)]
        se = [(0.9 * sum((q[i] - sum(r[i] for r in jk) / 10) ** 2 for q in jk)) ** 0.5 for i in range(N + 1)]
        e = [z - sum(c * v for c, v in zip(b, x)) for x, z in zip(X, y)]
        ka = sum(y) / len(y)
        r2 = 1.0 - sum(v * v for v in e) / sum((v - ka) ** 2 for v in y)
        s, k = sum(b[:N]), []
        for j in range(N): k.append(sum(b[:j + 1]))
        print('%s jaksoja=%d osuus=%.2f p_ka=%.2f R2=%.2f' % (f.split('/')[-1], len(X), sum(u[i0:]) / len(u[i0:]), sum(p[i0:]) / len(p[i0:]), r2))
        print('  j      ' + ' '.join('%6d' % j for j in range(N)) + '   vuoto a')
        print('  b_j    ' + ' '.join('%6.3f' % v for v in b))
        print('  se     ' + ' '.join('%6.3f' % v for v in se))
        print('  kertyma' + ' '.join('%6.3f' % v for v in k) + '   tarve a/summa=%.2f' % (b[N] / s if s else 0))


if __name__ == '__main__': main()
