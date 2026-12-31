"""Parantaako pumpun pulssin muoto (paine jakson sisalla) ennustetta paineesta iskun jalkeen (T98)?

pcap: 1 kHz:n ajot, isku joka 2. verkkojakso. Ennustetaan 20 ms:n jaksokeskiarvo h jaksoa eteenpain.
  perus = 4 viime jakson keskiarvot, muoto = perus + 2 viime jakson 5 ms:n lokerot, huippu = perus + jakson huippu, pohja ja loppu.
is: laitteen IS-rivit (paine kohdassa ja iskut). Ennustetaan paine 3 ja 4 jaksoa eteenpain: laitteen kaava (matkalla olevat
  4 iskua), sama painotettuna, opittu iskuvaste viiveittain seka opittu + viimeiset paineen muutokset.
Harjanneregressio, jatetaan yksi ajo tai uutto kerrallaan pois. Virhe = rms (bar).
Ajo: python3 pulssi_ennuste.py pcap <lokit> | is <lokit>
"""
import re, sys
from iskuvaste_loki import ratkaise
A, B, OFF = 0.000314936, -3.522929, -0.990
J = 19.96


def ka(x): return sum(x) / len(x)


def rms(e): return ka([v * v for v in e]) ** 0.5


def sovita(X, y, l):
    n, m = len(y), len(X[0])
    mu = [ka([r[i] for r in X]) for i in range(m)]
    sd = [ka([(r[i] - mu[i]) ** 2 for r in X]) ** 0.5 + 1e-9 for i in range(m)]
    Z = [[(r[i] - mu[i]) / sd[i] for i in range(m)] for r in X]
    y0 = ka(y)
    M = [[sum(r[i] * r[j] for r in Z) + (l * n if i == j else 0.0) for j in range(m)] for i in range(m)]
    w = ratkaise(M, [sum(r[i] * (v - y0) for r, v in zip(Z, y)) for i in range(m)])
    return lambda r: y0 + sum(c * (q - a) / s for c, q, a, s in zip(w, r, mu, sd))


def loo(S, l):
    """Virheet ajoittain, kun ajon oma data ei ole sovituksessa."""
    e = []
    for i, (X, y) in enumerate(S):
        f = sovita([r for j, s in enumerate(S) if j != i for r in s[0]], [v for j, s in enumerate(S) if j != i for v in s[1]], l)
        e.append([v - f(r) for r, v in zip(X, y)])
    return e


def kaikki(e): return [v for x in e for v in x]


def tasatta(e): return [v - ka(x) for x in e for v in x]


def lue_pcap(f):
    P = []
    for r in open(f, errors='replace'):
        w = r.split()
        if len(w) == 23 and w[0] == 'PCAP':
            for k, x in enumerate(w[3:]): P.append((int(w[2]) / 1000.0 + k, int(x) * A + B + OFF))
    return P


def muoto(P):
    """Pulssin muoto 40 ms:n jaksossa 1 ms:n lokeroina, poikkeama liukuvasta 41 ms:n keskiarvosta."""
    v, L = [x[1] for x in P], [[] for _ in range(40)]
    for i in range(20, len(v) - 20): L[int(P[i][0] % (2 * J) / (2 * J) * 40)].append(v[i] - ka(v[i - 20:i + 21]))
    return [ka(q) if q else 0.0 for q in L]


def kohdista(D):
    """Siirtaa ajojen ajan samaan pulssin vaiheeseen (paras korrelaatio 1. ajon muotoon)."""
    m0, ulos = muoto(D[0][1]), []
    for n, P in D:
        m = muoto(P)
        c, s = max((sum(m0[i] * m[(i + s) % 40] for i in range(40)), s) for s in range(40))
        r = c / (sum(x * x for x in m0) * sum(x * x for x in m)) ** 0.5
        P = [(t - s * J / 20.0, x) for t, x in P]
        ulos.append((n, [q for q in P if q[0] >= 0.0], s, r))
    return ulos


def pcap(fs):
    D = [(f.split('/')[-1], lue_pcap(f)) for f in fs]
    D = kohdista([d for d in D if len(d[1]) > 1500])
    print('Kohdistus (siirto ms, korrelaatio): ' + ', '.join('%s %d %.2f' % (n, s, r) for n, _, s, r in D))
    D = [(n, P) for n, P, s, r in D]
    print('Pulssin muoto: 40 ms:n jakso 5 ms:n lokeroina, poikkeama liukuvasta 41 ms:n keskiarvosta (bar)')
    for n, P in D:
        v = [x[1] for x in P]
        L = [[] for _ in range(8)]
        for i in range(20, len(v) - 20): L[int(P[i][0] % (2 * J) // 4.9901)].append(v[i] - ka(v[i - 20:i + 21]))
        print('  %-28s ' % n + ' '.join('%6.2f' % ka(q) for q in L) + '   sd %.2f' % rms(kaikki(L)))
    print('Ennuste, rms bar\n  h alku  perus  muoto  huippu     n  muoto parani ajoista')
    for h in (1, 2, 3, 4):
        for al in (0, 1):
            S = [[], [], []]
            for n, P in D:
                N = int(P[-1][0] // J)
                M = [[[] for _ in range(4)] for _ in range(N)]
                for t, x in P:
                    if t < N * J: M[int(t // J)][min(3, int(t % J // 4.9901))].append(x)
                V = [[x for q in j for x in q] for j in M]
                m = [ka(x) if x else 0.0 for x in V]
                X, y = [[], [], []], []
                for k in range(3, N - h):
                    if k % 2 != al or not all(q for j in (k - 1, k) for q in M[j]) or not all(V[j] for j in (k - 3, k - 2, k + h)): continue
                    b = [m[j] - m[k] for j in (k - 3, k - 2, k - 1)]
                    X[0].append(b)
                    X[1].append(b + [ka(M[j][z]) - m[j] for j in (k - 1, k) for z in range(3)])
                    X[2].append(b + [max(V[k]) - m[k], min(V[k]) - m[k], ka(V[k][-3:]) - m[k]])
                    y.append(m[k + h] - m[k])
                for a in range(3): S[a].append((X[a], y))
            r = [loo(s, 1e-2) for s in S]
            print('  %d %4d  %.3f  %.3f  %.3f  %4d  %d/%d' % ((h, al) + tuple(rms(kaikki(q)) for q in r) + (
                len(kaikki(r[0])), sum(rms(b) < rms(a) for a, b in zip(r[0], r[1])), len(D))))


def lue_is(f):
    """Yhtenaiset jaksojonot: IS-rivien vali on noin 100 ms (5 jaksoa), muuten jono katkeaa."""
    S, u, p, ed = [], [], [], None
    for r in open(f, errors='replace'):
        m = re.search(r'\bIS (\d+) (.*?) z=', r)
        if not m: continue
        t = int(m.group(1))
        if ed is not None and not 80 <= t - ed <= 125:
            S.append((u, p)); u, p = [], []
        ed = t
        for k in m.group(2).split():
            q = k.split(','); u.append(float(q[0])); p.append(int(q[4]) / 1000.0)
    S.append((u, p))
    return [s for s in S if len(s[0]) > 100]


def is_(fs):
    L = 50
    D = [('%s#%d' % (f.split('/')[-1][:20], i + 1), u, p) for f in fs for i, (u, p) in enumerate(lue_is(f))]
    print('Jonot: ' + ', '.join('%s %d jaksoa' % (n, len(u)) for n, u, p in D))
    for h in (3, 4): is_h(D, h, L)


def is_h(D, h, L):
    """Paatos kohdassa n iskee kohdassa n+2 (book: jono), joten paatoshetkella matkalla ovat u[n+1], u[n], u[n-1] ja u[n-2]
    (decide_predin sent-bitit 0-3). u[n+2]... ovat paatettavia iskuja: niiden vaikutus sovitetaan muista ajoista."""
    def rivit(mk):
        return [([mk(u, p, n) for n in range(L, len(p) - h)], [p[n + h] - p[n] for n in range(L, len(p) - h)]) for _, u, p in D]

    def uudet(u, n): return [u[n + j] for j in range(2, h + 1)]

    def vanhat(u, n): return [u[n + 1 - j] for j in range(7)]

    def dp(p, n, k): return [p[n - j] - p[n - j - 1] for j in range(k)]
    T = [('ei ennustetta', [[v - ka(y) for v in y] for _, y in rivit(lambda u, p, n: [0.0])])]

    def kaava(nimi, w):
        S = rivit(lambda u, p, n: uudet(u, n) + [sum(a * u[n + 1 - j] for j, a in enumerate(w))])
        for b in (0.7, 0.8, 0.9):
            T.append(('%s %.1f' % (nimi, b), loo([([r[:-1] for r in X], [v - b * r[-1] for r, v in zip(X, y)]) for X, y in S], 1e-4)))
    kaava('laite 1 1 1 1', (1, 1, 1, 1))
    kaava('paino 1 1 1 0,6', (1, 1, 1, 0.6))
    kaava('paino 1 1 1 0,5', (1, 1, 1, 0.5))
    if h == 3: kaava('paino 0,3 1 1 0,6', (0.3, 1, 1, 0.6))
    T.append(('opittu', loo(rivit(lambda u, p, n: uudet(u, n) + vanhat(u, n)), 1e-4)))
    T.append(('opittu + 2 muutosta', loo(rivit(lambda u, p, n: uudet(u, n) + vanhat(u, n) + dp(p, n, 2)), 1e-4)))
    T.append(('opittu + taso + 4 muut.', loo(rivit(lambda u, p, n: uudet(u, n) + vanhat(u, n) + [p[n]] + dp(p, n, 4)), 1e-4)))
    print('Paine %d jaksoa eteenpain: rms bar, (ilman jonon tasoeroa), jonoittain' % h)
    m = h - 1 + 7
    for (n, _, _), (X, y) in zip(D, rivit(lambda u, p, n: uudet(u, n) + vanhat(u, n))):
        f = sovita(X, y, 1e-4)
        z = f([0.0] * m)
        print('  painot %-22s u[n+%d]..u[n-5]: ' % (n, h) + ' '.join('%5.2f' % (f([1.0 if i == j else 0.0 for i in range(m)]) - z)
              for j in list(range(h - 2, -1, -1)) + list(range(h - 1, m))) + '  vuoto %.2f' % z)
    for n, e in T: print('  %-24s %.3f (%.3f)  ' % (n, rms(kaikki(e)), rms(tasatta(e))) + ' '.join('%.2f' % rms(x) for x in e))


if __name__ == '__main__': (pcap if sys.argv[1] == 'pcap' else is_)(sys.argv[2:])
