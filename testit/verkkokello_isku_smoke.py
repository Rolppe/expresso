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


def aja(d, iq_s, s=40, bar=8.5, seed=1):
    """d = todellinen viive (us), iq_s = IQ-ikkunoiden loppuhetki. IQ kulkee oikeaa reittia iq_start/add/close.
    Palauttaa kellon ja vaihevirheet (s, us) verkon reunaan nahden."""
    rnd = random.Random(seed); c = vk.Verkkokello(0); err, g = [], []
    c.iq_start(0); seur = 500000
    for t in range(0, int(s * 1e6), 1000):
        a = 0.2 if t < iq_s * 1e6 else 0.02
        c.iq_add(t, bar + a * math.cos(2 * math.pi * (t - vk.LAG_US) / T) + rnd.gauss(0, 0.01))
        if c.iq_ready(t):
            c.iq_close(t); c.iq_start(t)
        if t >= seur:
            on = c.edge(t); seur += 58800
            g.append(c.isku(on, int(round(on / T) * T + d + rnd.gauss(0, 1700)), bar)[1])
            e = c.edge(t); err.append((t / 1e6, e - round(e / T) * T))
    return c, err, g


def ka(err, a, b):
    x = [e for t, e in err if a <= t < b]
    return sum(x) / len(x)


for d in (13200, 18826):
    c, err, g = aja(d, 15)
    siirto = ka(err, 25, 40) - ka(err, 8, 15)
    ok('viive %d: siirtyma IQ:n loputtua alle 1 ms' % d, abs(siirto) < 1000, '%.0f us' % siirto)
    ok('viive %d: opittu viive' % d, abs(getattr(c, 'lag', vk.RISE_LAG_US) - d) < 800, '%.0f' % getattr(c, 'lag', 0))
    ok('viive %d: opettaa IQ:n aikana, paivittaa sen jalkeen' % d, g[100] == 4 and g[-50:].count(0) > 45)

# IQ loppuu ennen kuin iskuja on LAG_N_MIN: vakio kaytossa, kuten ennen
c, err, g = aja(18826, 0.6)
ok('IQ loppuu heti: vakioviive', getattr(c, 'lag_n', 0) < getattr(vk, 'LAG_N_MIN', 1) and abs(ka(err, 25, 40)) < 1500, 'lag_n=%d %.0f us' % (getattr(c, 'lag_n', 0), ka(err, 25, 40)))
# Kalibrointiportti: alle P_ISKU_MIN_BAR ja gap-isku eivat opeta eivatka paivita
c, err, g = aja(13200, 15, s=5, bar=5.0)
ok('5 bar: ei oppia', set(g) == {3} and getattr(c, 'lag_n', 0) == 0)
c, err, g = aja(13200, 15, s=5)
n = getattr(c, 'lag_n', 0)
ok('gap-isku: ei oppia', c.isku(5000000, 5013200, 8.5, True)[1] == 3 and getattr(c, 'lag_n', 0) == n)
print('%d failed' % fails); sys.exit(1 if fails else 0)
