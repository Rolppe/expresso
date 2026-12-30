"""Iskuviiveen oppi (V-3601): kello ei saa siirtya, kun IQ-ikkunat loppuvat ja iskuoppi jaa yksin.
Ajo: python3 -I testit/verkkokello_isku_smoke.py   (FW=<hakemisto> vaihtaa testattavan firmwaren)"""
import os, sys, types, math, random
u = types.ModuleType('utime'); u.ticks_diff = lambda a, b: a - b; u.ticks_add = lambda a, b: a + b
sys.modules['utime'] = u
sys.path.insert(0, os.environ.get('FW') or os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'pico'))
import verkkokello as vk

T, fails = 20010.0, 0


def ok(nimi, ehto, lisa=''):
    global fails
    fails += not ehto
    print('%s %s %s' % ('OK  ' if ehto else 'FAIL', nimi, lisa))


def aja(d, iq_s, s=40, bar=8.5, seed=1, bar_s=0, heikko=None):
    """d = todellinen viive (us) tai viive(t s), iq_s = vahvan vareilyn loppuhetki. heikko = (amplitudi, kohina bar) sen
    jalkeen; None = IQ-ikkunoita ei enaa suljeta. IQ kulkee oikeaa reittia iq_start/add/close.
    bar_s = hetki, jolloin iskujen paine nousee yli P_ISKU_MIN_BAR:n. Palauttaa kellon ja vaihevirheet (s, us) verkon reunaan nahden."""
    viive = d if callable(d) else lambda t: d
    rnd = random.Random(seed); c = vk.Verkkokello(0); err, g = [], []
    c.iq_start(0); seur = 500000
    for t in range(0, int(s * 1e6), 1000):
        a, koh = (0.2, 0.01) if t < iq_s * 1e6 else heikko or (0, 0)
        c.iq_add(t, bar + a * math.cos(2 * math.pi * (t - vk.LAG_US) / T) + rnd.gauss(0, koh))
        if a == 0 and heikko is None: c.iq_abort()
        elif c.iq_ready(t):
            c.iq_close(t, heikko=c.lag_ok()); c.iq_start(t)   # kuten kswp
        if t >= seur:
            on = c.edge(t); seur += 58800
            g.append(c.isku(on, int(round(on / T) * T + viive(t / 1e6) + rnd.gauss(0, 1700)), bar if t >= bar_s * 1e6 else 6.0)[1])
            e = c.edge(t); err.append((t / 1e6, e - round(e / T) * T))
    return c, err, g


def ka(err, a, b):
    x = [e for t, e in err if a <= t < b]
    return sum(x) / len(x)


# Hidas paineennousu (kswp 30.12.2026 klo 17.53): 7 bar vasta 2,4 s IQ:n loppumisen jalkeen; ennen lag_n = 0 ja siirtyma -4 ms.
for d in (13200, 15300, 18826):
    c, err, g = aja(d, 6.2, s=20, bar_s=8.6, heikko=(0.005, 0.01))
    siirto = ka(err, 12, 20) - ka(err, 4, 6)
    ok('hidas nousu, viive %d: oppi tuli ja siirtyma alle 2 ms' % d, c.lag_n >= 4 and abs(siirto) < 2000, 'lagn=%d %.0f us' % (c.lag_n, siirto))
# IQ loppunut 7,8 s ennen ensimmaista iskua: kello on epavarma, ja suotimen ilmoittama viiveen sd kattaa viiveen virheen
# (harvan askeleen ehto lukee sita, lag_ok).
for d in (13200, 15300, 18826):
    p = []
    for seed in range(1, 9):
        c, err, g = aja(d, 6.2, s=20, bar_s=14, seed=seed)
        p.append(abs(c.lag - d) / c.lag_sd())
    ok('epavarma kello, viive %d: viiveen virhe alle 3 sd' % d, max(p) < 3, 'suurin %.1f sd, sd %.0f us' % (max(p), c.lag_sd()))

for d in (13200, 18826):
    c, err, g = aja(d, 15)
    siirto = ka(err, 25, 40) - ka(err, 8, 15)
    ok('viive %d: siirtyma IQ:n loputtua alle 1 ms' % d, abs(siirto) < 1000, '%.0f us' % siirto)
    ok('viive %d: opittu viive' % d, abs(c.lag - d) < 800, '%.0f' % c.lag)
    ok('viive %d: iskut paivittavat IQ:n aikana ja sen jalkeen' % d, g[80:130].count(0) > 45 and g[-50:].count(0) > 45,
       '%d/50, %d/50' % (g[80:130].count(0), g[-50:].count(0)))

# IQ ei ala lainkaan: isku mittaa vain vaiheen ja viiveen summan, joten viive jaa epavarmaksi eika harva askel ala
c, err, g = aja(18826, 0)
ok('ei IQ:ta: viive jaa epavarmaksi (lag_ok epatosi)', not c.lag_ok(), 'lag=%.0f sd=%.0f n=%d' % (c.lag, c.lag_sd(), c.lag_n))

# Laiteajo 30.12.2026 klo 11.30: IQ loppui 9,9 s, 7 bar ylittyi juuri ennen, 15 iskua opittiin. Myos lyhyempi oppi.
for bar_s in (9.6, 9.9, 10.2):
    p = []
    for seed in range(1, 9):
        c, err, g = aja(13200, 9.9, seed=seed, bar_s=bar_s)
        p.append(abs(ka(err, 25, 40) - ka(err, 5, 9)))
    ok('vahan oppia (viimeisin lag_n=%d): siirtyma alle 2,5 ms' % c.lag_n, c.lag_n > 0 and max(p) < 2500, 'suurin %.0f us' % max(p))
# Heikko vareily (V-3601, 30.12.2026): viive opitaan 15,3 ms:ksi nousevassa paineessa ja lyhenee 12,3 ms:iin vahvan
# vareilyn loputtua. Heikko ikkuna ohjaa kelloa, joten opittu viive ei siirra sita. Kohina 0,12 bar = laitteen z-hajonta.
lasku = lambda t: 15300 if t < 5 else 12300 if t > 8 else 15300 - 1000 * (t - 5)
p = []
for seed in range(1, 9):
    c, err, g = aja(lasku, 4.9, s=25, seed=seed, bar_s=4.2, heikko=(0.03, 0.12))
    p.append(ka(err, 12, 25) - ka(err, 2, 4.9))
ok('heikko vareily, viive lyhenee 3 ms: siirtyma alle 1 ms', max(map(abs, p)) < 1000, 'ka %.0f, suurin %.0f us' % (sum(p) / 8, max(map(abs, p))))
# Laiteajo 30.12.2026 klo 12.36: vareily heikkenee 0,026 bariin ja iskuviive lyhenee 13,9 -> 10,4 ms. Kohinaikkunat
# eivat saa lukita porttia kiinni (z^2-portilla suurin siirtyma yli 3 ms).
hyppy = lambda t: 13900 if t < 16.5 else 10400
p = []
for seed in range(16):
    c, err, g = aja(hyppy, 9, s=30, seed=seed, bar_s=4.2, heikko=(0.026, 0.16))
    p.append(ka(err, 21.5, 30) - ka(err, 2, 8.5))
ok('heikko vareily 0,026 bar, viive hyppaa 3,5 ms: siirtyma alle 1,5 ms', max(map(abs, p)) < 1500, 'ka %.0f, suurin %.0f us' % (sum(p) / 16, max(map(abs, p))))
# Pelkka kohina ilman vareilya: heikko ikkuna ei saa vieda kelloa
p = []
for seed in range(1, 9):
    c, err, g = aja(13200, 9.9, seed=seed, heikko=(0.0, 0.12))
    p.append(ka(err, 25, 40) - ka(err, 5, 9))
ok('pelkka kohina: siirtyma alle 2,5 ms', max(map(abs, p)) < 2500, 'suurin %.0f us' % max(map(abs, p)))
# Heikko vareily ilman opittua viivetta ei ohjaa kelloa
c, err, g = aja(13200, 0, s=5, heikko=(0.03, 0.01))
ok('heikko vareily ilman oppia: ei paivitysta', not c.lag_ok() and c.last_g == -2, 'g=%d' % c.last_g)
# Portti ei lukkiudu: kello 3,5 ms sivussa, yhtenainen heikko vareily -> ikkunat paivittavat; satunnainen suunta -> eivat
def heikot(vaihe, heikko=True):
    c = vk.Verkkokello(0); c.C[3] = 500.0 ** 2; c.hk_c = c.hk_s = 0.0; g = []; t = 0
    for k in range(40):
        c.iq_start(t); f = vaihe(k)
        while not c.iq_ready(t):
            c.iq_add(t, 8.5 + 0.03 * math.cos(2 * math.pi * (t - vk.LAG_US - f) / vk.T_START)); t += 1000
        c.iq_close(t, heikko=heikko); g.append(c.last_g)
    return g
g = heikot(lambda k: 3500)
ok('kello 3,5 ms sivussa: heikko portti aukeaa', set(g[10:]) == {5}, '%d/40' % g.count(5))
rnd = random.Random(1); g = heikot(lambda k: rnd.uniform(0, vk.T_START))
ok('satunnainen vaihe: heikko portti kiinni', g.count(5) <= 4, '%d/40' % g.count(5))
# Harva kuvio (V-3601): heikko=False -> sama yhtenainen vareily ei paivita kelloa
g = heikot(lambda k: 3500, heikko=False)
ok('heikko=False: heikko ikkuna ei paivita', set(g) == {-2}, '%d/40' % g.count(5))
# Kalibrointiportti: alle P_ISKU_MIN_BAR ja gap-isku eivat opeta eivatka paivita
c, err, g = aja(13200, 15, s=5, bar=5.0)
ok('5 bar: ei oppia', set(g) == {3} and getattr(c, 'lag_n', 0) == 0)
c, err, g = aja(13200, 15, s=5)
n = getattr(c, 'lag_n', 0)
ok('gap-isku: ei oppia', c.isku(5000000, 5013200, 8.5, True)[1] == 3 and getattr(c, 'lag_n', 0) == n)
print('%d failed' % fails); sys.exit(1 if fails else 0)
