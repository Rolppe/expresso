#!/usr/bin/env python3
"""esiuutto_smoke.py — vaiheseurattu esiuutto pim:1 (TILAUS-K vaiheet 1-2, EXPRESSO-ESIUUTTO-25BAR).

Ajaa `functions.pre_infusion_phased`:n CPythonilla virtuaalikellolla ja iskumallilla:
nollaylitys-SSR (releen tila vaihtuu vain verkon nollakohdissa), pumppu iskee vain toisella
puolijaksolla, iskun vaikutus paineeseen 40 ms viiveella, vuoto kuristimen lapi (tau), vareily
johtavalla puolijaksolla. Verkon vaihe on satunnainen suhteessa ajon alkuun, joten tauon kohta
riippuu kellosta eika sattumasta.

Tarkistaa: vaiheet oikeassa jarjestyksessa, yliampuma ja pidon hajonta, tauot 20 ms
(EU_GAP10 = False), laitteen kirjaamat iskut = mallin toteutuneet iskut (tauko osui poistettavaan
iskuun), myohastymisvahti pysahdyksilla, jalkinousun oppiminen, pysaytys ja huuhtelu (paine ei
nouse -> pumppu ei katko).

    python3 testit/esiuutto_smoke.py       kaikki osat rinnakkain, RESULT: <n> failed
    python3 testit/esiuutto_smoke.py 4     vain osa 4 (OSAT: 1 = tapaukset 1-15, 2 = 16-22, 3 = 23, 4 = 24-25)
"""
import asyncio
import io
import math
import multiprocessing
import os
import random
import re
import subprocess
import sys
import types
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'pico'))


class Utime:
    def __init__(self):
        self.us = 0

    def ticks_us(self):
        self.us += 20
        if GC.period is not None: GC.tick()
        if C1X[0] is not None: C1X[0].catch_up(self.us)
        return self.us

    def ticks_ms(self):
        return self.ticks_us() // 1000

    def ticks_diff(self, a, b):
        return a - b

    def ticks_add(self, a, b):
        return a + b


class Gc:
    """MicroPythonin roskienkeruu virtuaalikellolla (EXPRESSO-ESIUUTTO-VUORONVARAUS). Oletuksena pois: tapaukset 1-13 eivat
    kuluta kekoa. enable(): keko kuluu tasaisesti, ja kun se loppuu, automaattinen keruu pysayttaa silmukan 15-28 ms missa
    kohdassa tahansa (laite an 26.9.2026, euv:0: keko 307 kt taynna 0,5-0,8 s:ssa, keruu 15-28 ms). collect() pysayttaa yhta
    kauan, mutta firmwaren valitsemassa kohdassa. Jakso arvotaan run():ssa siemenen jalkeen."""
    HEAP = 200 * 1024

    def __init__(self):
        self.enabled, self.period, self.last, self.auto, self.auto_t = False, None, 0, 0, []

    def enable(self, period_s=(0.5, 0.8), stall_ms=(15, 28)):
        self.enabled, self.period_s, self.stall_ms = True, period_s, stall_ms

    def disable(self):
        self.enabled, self.period = False, None

    def start(self):
        if self.enabled:
            self.auto, self.last, self.auto_t = 0, U.us, []
            self.period = random.uniform(*self.period_s) * 1e6

    def _stall(self):
        U.us += random.randint(*self.stall_ms) * 1000
        self.last = U.us
        self.period = random.uniform(*self.period_s) * 1e6

    def mem_free(self):
        if self.period is None: return self.HEAP
        return max(0, int(self.HEAP * (1 - (U.us - self.last) / self.period)))

    def collect(self):
        if self.period is not None: self._stall()

    def tick(self):
        if U.us - self.last >= self.period:
            self.auto += 1
            self.auto_t.append(U.us)
            self._stall()


U = Utime()
GC = Gc()
C1X = [None]         # kaynnissa oleva ytimen 1 toteuttaja (C1Exec), jota kello kuroo kiinni
sys.modules['utime'] = U
sys.modules.setdefault('devsafe', types.SimpleNamespace(feed=lambda: None))
import functions as F   # noqa: E402
import classes as CL    # noqa: E402
F.gc = GC

IQ_CLOSE_US = [0]    # kellon ikkunan sulun hinta virtuaaliaikana; tapaus 14: laite ao/ap 10-11 ms naytteenotossa


def _iq_close_cost(close):
    def wrapped(self, t, learn=True, heikko=False, **kw):
        U.us += IQ_CLOSE_US[0]
        return close(self, t, learn, heikko, **kw)
    return wrapped


import verkkokello   # noqa: E402
verkkokello.Verkkokello.iq_close = _iq_close_cost(verkkokello.Verkkokello.iq_close)

F_MAINS = 50.01
HALF_US = 1e6 / F_MAINS / 2
# Mallin vareilyn vaihe: valittu niin, etta verkkokellon reuna + 8,5-18,7 ms on poistava lohko kuten
# laitteella (vsweep-20260924-a). Kalibroitu tassa mallissa ajolla, joka tulosti taukojen kohdan
# suhteessa passiiviseen puolijaksoon (keskikohta = paras).
RIPPLE_SHIFT_US = 5460.0
# Johtavan puolijakson vareily: perusaallon amplitudi = 0,5 x tama x iskutiheys; 1,0 antaa pidossa
# (iskutiheys ~0,3) ~0,15 bar, AMP_MIN 0,1:n ylapuolelle. Laitteen arvo 2,5 barissa on mittaamatta.
RIPPLE_AMP = 1.0


class Pin:
    def __init__(self):
        self.v, self.hook = 0, None

    def value(self, x=None):
        if x is None:
            return self.v
        if self.hook: self.hook(x)
        self.v = 1 if x else 0


class Plant:
    """Iskumalli. Puolijakso k: [phi + k*HALF, phi + (k+1)*HALF); pariton = aktiivinen (isku).

    delta_f > 0: isku nostaa myos nopeaa osaa, joka purkautuu tau_f:lla (kahden osan malli, EXPRESSO-ESIUUTTO-UUTTOASENTO).
    Laite af/ag (kuristin lahella uuttoa): pudotus iskuryopyn jalkeen ~9 bar/s ja 300 ms rajasykli, vaikka pidon tarve
    0,19 vastaa hidasta vuotoa; yksiosainen malli ei toistanut jaksoa eika hajontaa."""

    def __init__(self, pump, delta=0.2, tau=0.8, lag_us=40000, phi_us=0.0, noise=0.02, fill_us=0, cyc_sd=0.0,
                 delta_f=0.0, tau_f=0.08, gas_bar=None, c0=None, tau_sched=None, leak_n=None, turns=None, arm_bar=5.0, ripple=None):
        self.pump, self.delta, self.tau, self.lag = pump, delta, tau, lag_us
        # ripple: anturin iskuaaltoilun amplitudi (None = RIPPLE_AMP, 0 = ei aaltoilua; K7-tuplaus-mittari)
        self.ripple = RIPPLE_AMP if ripple is None else ripple
        # pulse: vareily on iskun paineaalto, joka alkaa iskun paineaskeleesta (_pulse); False = sini johtavalla puolijaksolla
        self.pulse = False
        self.air_until = 0                       # siihen asti iskut tyontavat ilmaa eivatka nosta painetta (tapaus 25)
        # c0: 8 barin malli (EXPRESSO-UUTTO-8BAR, testit/uutto8_sovitus.py). Jousto C(p) = c0 + 1/(1 + p)^2 (vakio + kaasu/
        # p_abs^2), kappa = C(p) / C(2,5): isku = delta / kappa ja vuodon aikavakio = tau x kappa, eli delta ja tau ovat
        # 2,5 barin arvot ja pidon tarve p / (50 delta tau) (jousto supistuu pois). c0 = None: vanha malli ennallaan.
        # tau_sched: [(aika us, tau), ...] kuristimen kaanto kesken ajon (TILAUS-C). leak_n: vuoto ~ p^n (None = 1, laminaari);
        # tau on silloin 2,5 barin aikavakio ja pidon tarve p^n:n mukainen.
        self.c0, self.tau_sched, self.leak_n = c0, list(tau_sched or []), leak_n
        # turns: [(us, tau), ...] suhteessa hetkeen, jolloin paine ylittaa ensimmaisen kerran arm_bar (uuton nousu): sama
        # kaannon hetki vanhalle ja uudelle uuttopolulle ilman erillista ajoa uuton alun selvittamiseksi
        self.turns, self.arm_bar, self.turn_at = list(turns or []), arm_bar, []
        self.probe, self.probe_t = [], 0     # todellinen paine (hidas + nopea osa) 1 ms valein: (us, bar)
        # gas_bar: iskun painevaikutus kaasujoustosta (ilma jarjestelmassa): delta on iskukoko tassa paineessa, ja se skaalautuu
        # absoluuttisen paineen nelioon (isoterminen kaasu: dp = p_abs^2 / (p0 V0) dV). Laite ao-as 27.9.2026: G katkaisussa
        # (~1,4 bar) 9-10 bar/s = isku ~0,2 bar, pidossa 2,5 barissa isku +0,35-0,45 bar; suhde (3,5 / 2,4)^2 = 2,1
        self.gas_bar = gas_bar
        self.delta_f, self.tau_f, self.pf = delta_f, tau_f, 0.0
        # Tayttovaihe (iskut eivat nosta painetta) ja puolijaksoittainen kohina: laitteella yksittaisen
        # jakson keskiarvo heilui taytossa +-0,5 bar (esiuutto-20260924-b/c)
        self.fill_us, self.cyc_sd, self.cn, self.t_first = fill_us, cyc_sd, 0.0, None
        self.phi, self.noise = phi_us, noise
        self.p, self.last, self.eff, self.k = 0.0, 0, 0, 0
        self.pending = []           # (aika, delta)
        self.strokes = 0
        self.stroke_times = []
        self.pause_offs = []        # releen pois-kaskyjen kohta passiivisen puolijakson alusta (us)
        self.pause_t = []           # tauon alku (us)
        self.pause_lens = []        # tauon pituus (us); None = rele ei palannut paalle (ajon loppu)
        pump.hook = self.on_pin

    def on_pin(self, x):
        self.advance(U.us)
        if self.pump.v == 0 and x and self.pause_lens and self.pause_lens[-1] is None:
            self.pause_lens[-1] = U.us - self.t_off
        if self.pump.v == 1 and not x:     # kutsutaan ennen muutosta: 1 -> 0 on tauon alku
            self.t_off = U.us
            self.pause_t.append(U.us)
            self.pause_lens.append(None)
            k = math.floor((U.us - self.phi) / HALF_US)
            start_passive = self.phi + (k if k % 2 == 0 else k + 1) * HALF_US
            if k % 2 == 1:          # aktiivisella puolijaksolla: seuraava passiivinen
                self.pause_offs.append(U.us - (start_passive - 2 * HALF_US))
            else:
                self.pause_offs.append(U.us - start_passive)

    def kappa(self, p):
        return (self.c0 + 1.0 / (1.0 + max(-0.99, p)) ** 2) / (self.c0 + 1.0 / 3.5 ** 2)

    def _leak(self, dt_us):
        if self.c0 is None:
            self.p *= math.exp(-dt_us / 1e6 / self.tau)
        else:
            left = dt_us
            while left > 0:           # tau riippuu paineesta: 2 ms askelin
                h = min(left, 2000)
                if self.leak_n is None:
                    self.p *= math.exp(-h / 1e6 / (self.tau * self.kappa(self.p)))
                elif self.p > 0.0:
                    self.p = max(0.0, self.p - h / 1e6 * (2.5 / self.tau) * (self.p / 2.5) ** self.leak_n / self.kappa(self.p))
                left -= h
        if self.delta_f: self.pf *= math.exp(-dt_us / 1e6 / self.tau_f)

    def advance(self, now):
        if self.turns and self.p >= self.arm_bar:
            self.turn_at = [(now + dt, tau) for dt, tau in self.turns]
            self.tau_sched += self.turn_at
            self.turns = []
        while self.tau_sched and self.tau_sched[0][0] <= now:
            self._apply(self.tau_sched[0][0])
            self.tau = self.tau_sched.pop(0)[1]
        if self.c0 is not None and now - self.probe_t >= 1000:
            self._apply(now)
            self.probe_t = now - now % 1000
            self.probe.append((now, self.p + self.pf))
        while self.phi + (self.k + 1) * HALF_US <= now:
            t_zc = self.phi + (self.k + 1) * HALF_US
            self._apply(t_zc)
            if self.k % 2 == 1 and self.eff:        # aktiivinen puolijakso paattyi johtavana
                if self.t_first is None: self.t_first = t_zc
                if t_zc - self.t_first >= self.fill_us and t_zc >= self.air_until:
                    self.pending.append((t_zc + self.lag, self.delta))
                self.strokes += 1
                self.stroke_times.append(t_zc)
            self.k += 1
            self.eff = self.pump.v                   # tila vaihtuu nollakohdassa
            if self.cyc_sd: self.cn = random.gauss(0.0, self.cyc_sd)
        self._apply(now)

    def _apply(self, t):
        while self.pending and self.pending[0][0] <= t:
            ta, dp = self.pending.pop(0)
            self._leak(ta - self.last); self.last = ta
            if self.gas_bar is not None: dp *= ((1.0 + max(-0.99, self.p)) / (1.0 + self.gas_bar)) ** 2
            if self.c0 is not None: dp /= self.kappa(self.p)
            self.p += dp
            self.pf += self.delta_f
        self._leak(t - self.last); self.last = t

    def _pulse(self, now):
        """Puolisinipulssi iskun paineaskeleesta alkaen (V-3601). Perusaallon huippu ja amplitudi ovat samat kuin sinimallissa,
        joten kellon LAG_US patee. Sinimallissa aalto hyppaa puolijakson reunoilla, ja nousun tunnistus loysi hypyn 0 tai
        10 ms:ssa eika iskua, joten iskuviivetta ei voinut oppia oikein."""
        T = 2 * HALF_US
        w = 2 * (RIPPLE_SHIFT_US + T / 4 - self.lag) / T
        a = self.ripple * 0.5 / (4 * w / math.pi * math.cos(math.pi * w) / (1 - 4 * w * w))
        xs = [(now - tz - self.lag) / (w * T) for tz in self.stroke_times[-2:]]
        return sum(a * math.sin(math.pi * x) for x in xs if 0 <= x < 1)

    def bar(self, now):
        self.advance(now)
        ph = (now - self.phi) / (2 * HALF_US)
        if self.pulse: rip = self._pulse(now)
        else: rip = self.ripple * math.sin(2 * math.pi * (ph - RIPPLE_SHIFT_US / (2 * HALF_US))) if (self.eff and self.k % 2 == 1) else 0.0
        return self.p + self.pf + rip + self.cn + random.gauss(0.0, self.noise)


class Adc:
    def __init__(self, plant):
        self.plant = plant

    def read_u16(self):
        return int((self.plant.bar(U.us) + 0.99 - F.PCAP_RAW_B) / F.PCAP_RAW_A)


class C1Model:
    """Toinen ydin (EXPRESSO-TEMPSTALE-JA-OLETUS, classes.TemperatureSensor.c1_*): lukema valmis 80 ms c1_on:n jalkeen ja
    sitten TEMP_C1_EVERY_MS valein virtuaaliajassa. Ei vie paasilmukan aikaa eika kutsu kelloa (U.us luetaan suoraan)."""
    EVERY_MS, FIRST_MS = 250, 80

    def __init__(self):
        self.t_on, self.n_on = None, 0

    def c1_active(self): return self.t_on is not None
    def c1_on(self): self.t_on, self.n_on = U.us // 1000, self.n_on + 1; return True
    def c1_off(self): self.t_on = None

    def c1_ms(self):
        if self.t_on is None: return None
        d = U.us // 1000 - self.t_on - self.FIRST_MS
        return None if d < 0 else self.t_on + self.FIRST_MS + d - d % self.EVERY_MS

    def c1_temperature(self): return None if self.c1_ms() is None else 93.0
    def c1_log(self): return 'c1_n=%d' % (-1 if self.t_on is None else 0)
    def read_temperature(self): return 93.0


class C1Exec(C1Model):
    """Ytimen 1 toteuttaja virtuaaliajassa (EXPRESSO-C1-JAKSOT vaihe 3, classes.TemperatureSensor._c1_exec): c1_on(3):sta
    nayte 1 kHz renkaaseen (sama Adc kuin ytimella 0) ja jonon tapahtumat pumpun pinniin niiden ajassa, tai kirjoitushetkella
    (cx_wt), jos ydin 0 kirjoitti myohassa. CX_OK ennen jokaista paallekytkentaa; tyhja jono yli CX_STARVE_US ARMEDina ->
    pinni 0 ja nalka lukitsee. Utime.ticks_us kuroo kiinni kaiken edellisesta kutsusta aikajarjestyksessa, myos keruun ja
    toisen tehtavan varauksen ajan, jolloin ydin 0 seisoo mutta ydin 1 ei. dead_at: ydin 1 lakkaa (ei naytteita, pinni jaa)."""
    def __init__(self):
        C1Model.__init__(self)
        from array import array
        self.c1 = array('i', [0] * 14)
        self.c1[CL.C1_IDLE] = self.c1[CL.C1_RUN] = 1
        self.cx = array('i', [0] * 21)
        self.cx_ok = array('i', [0])
        self.cx_wt = array('i', [0] * CL.CX_NE)
        self.cx_xt = array('i', [0] * CL.CX_NE)
        self.cx_samp = array('i', [0] * (2 * CL.CX_NS))
        self.cx_ev = array('i', [0] * (2 * CL.CX_NE))
        self.cx_pin, self.c1_adc = None, None
        self.run, self.busy, self.ts, self.dead_at = False, False, 0, None
        self.pin_log = []           # (us, tila) jokaisesta pinnin kaannosta

    def c1_on(self, want=1):
        if want != 3: return C1Model.c1_on(self)
        self.run, self.ts = True, U.us + 1000
        self.cx[CL.CX_LAST] = U.us
        C1X[0] = self
        return True

    def c1_off(self):
        if not self.run: return C1Model.c1_off(self)
        self.catch_up(U.us)
        if self.dead_at is None: self._pin(0)
        self.run = False
        C1X[0] = None

    def _pin(self, on):
        if self.cx_pin is not None and not self.cx[CL.CX_DRY]:
            if not self.pin_log or self.pin_log[-1][1] != on: self.pin_log.append((U.us, on))
            self.cx_pin.value(on)
        self.cx[CL.CX_PIN] = on

    def catch_up(self, now):
        if not self.run or self.busy: return
        self.busy, save = True, U.us
        x, ev, wt, ne, ns = self.cx, self.cx_ev, self.cx_wt, CL.CX_NE, CL.CX_NS
        while True:
            te = tst = None
            if x[CL.CX_ER] != x[CL.CX_EW]:
                r = x[CL.CX_ER]
                te = max(ev[(r % ne) * 2], wt[r % ne])
            elif x[CL.CX_ARMED]:
                tst = x[CL.CX_LAST] + CL.CX_STARVE_US + 1
            tn = min(v for v in (self.ts, te, tst) if v is not None)
            if self.dead_at is not None and tn >= self.dead_at: break
            if tn > now: break
            U.us = tn
            if te == tn:
                r = x[CL.CX_ER]
                i = (r % ne) * 2
                on = ev[i + 1]
                if on and (self.cx_ok[0] == 0 or x[CL.CX_STARVE]): on = 0
                self._pin(on)
                self.cx_xt[r % ne] = tn
                d = tn - ev[i]
                if d > x[CL.CX_LMAX]:
                    x[CL.CX_LMAX], x[CL.CX_LIDX], x[CL.CX_LWR] = d, r, wt[r % ne] - ev[i]
                if d > CL.CX_LATE_US: x[CL.CX_LATE] += 1
                x[CL.CX_ER] = r + 1
                x[CL.CX_NEV] += 1
                x[CL.CX_LAST] = tn
            elif tst == tn:
                self._pin(0)
                x[CL.CX_STARVE] += 1
                x[CL.CX_LAST] = tn
            else:
                w = x[CL.CX_SW]
                if w - x[CL.CX_SR] >= ns: x[CL.CX_OVF] += 1
                i = (w % ns) * 2
                self.cx_samp[i], self.cx_samp[i + 1] = tn, self.c1_adc.read_u16()
                x[CL.CX_SW] = w + 1
                x[CL.CX_N] += 1
                self.ts = tn + 1000
        U.us = save
        self.busy = False


def temp_sensor():
    return C1Model()


class Ratio:
    def set_pump_on(self): pass
    def set_pump_off(self): pass
    def get_ratio(self): return 0.0


class BrewData:
    def __init__(self, target=2.5, hold_s=5.0, **plant_kw):
        # Uusi laite = kello nollasta: verkon vaihe ajon alussa riippuu vain phi_us:sta, ei aiempien tapausten
        # kestosta (EXPRESSO-SMOKE-TILASTO: yhden tapauksen muutos vaihtoi muiden kohinatoteuman)
        U.us = 0
        self.pump, self.solenoid, self.heater, self.brew = Pin(), Pin(), Pin(), Pin()
        self.plant = Plant(self.pump, **plant_kw)
        self.pressure_sensor = types.SimpleNamespace(pressure_sensor=Adc(self.plant), gain=1.0, offset=-0.99)
        self.target, self.hold_s = target, hold_s
        self.learned_ff_pre, self.eu_coast_s, self.eu_g_pre, self.eu_tau_pre = 0.3, F.EU_COAST_S0, 0.0, 0.0
        self.saved = 0
        self.mode, self.pressure, self.pressure_filtered = None, 0.0, 0.0
        # Kattilan lampotila (EXPRESSO-TEMPSTALE-JA-OLETUS): toisen ytimen malli; lammittimen jokaisen paallekytkennan
        # hetkella lukeman ika (ms) heat_age:en kuten rele-vahti sen nakee (classes.BrewData.boiler_temperature_ms)
        self.temperature_sensor = temp_sensor()
        self.relay_guard = types.SimpleNamespace(utime=U)
        self.boiler_temperature, self.boiler_temperature_ms, self.heat_age = 93.0, None, []

        def heat_age(x):
            if not x: return
            ms = self.temperature_sensor.c1_ms()
            if ms is None: ms = self.boiler_temperature_ms
            self.heat_age.append(None if ms is None else U.us // 1000 - ms)
        self.heater.hook = heat_age

    def get_relays(self): return self.pump, self.solenoid, self.heater
    def get_switch_brew(self): return self.brew
    def get_pre_infusion_pressure(self): return self.target
    def get_pre_infusion_time(self): return self.hold_s
    def set_mode(self, m): self.mode = m
    def set_setting_changed(self): self.saved += 1
    def get_pressure(self): return self.plant.bar(U.us)
    def get_weight(self): return None
    def get_flow(self): return None
    # run_shot (EXPRESSO-UUTTO-8BAR): uutto 8 bar, vanha polku lukee paineen PressureSensor.sample_average:lla
    brew_p, brew_method, pre_infusion_method, learned_ff_brew, weight_a, weight_b = 8.0, 0, 1, 0.5, 0.0, 0.0
    def get_brew_pressure(self): return self.brew_p
    brew_round_time = 2.0
    def get_brew_round_time(self): return self.brew_round_time
    def get_pre_infusion_mode(self): return True
    def get_flow_mode(self): return False
    def set_pump_ratio(self, r): self.pump_ratio = r
    def get_boiler_temperature(self):
        self.boiler_temperature_ms = U.us // 1000
        return 93.0
    def step_boiler_temperature(self, now_ms):
        import classes
        return classes.BrewData.step_boiler_temperature(self, now_ms)
    def get_soft_pressure_release_arming_pressure(self): return 99.0
    def get_pressure_soft_release_mode(self): return False
    def get_pressure_average(self, utime):
        self.pressure = self.pressure_sensor.sample_average(utime)
        return self.pressure


class Asyncio:
    def __init__(self, stall_p=0.0, stall_ms=(5, 15), stall_hz=0.0):
        self.stall_p, self.stall_ms = stall_p, stall_ms
        # stall_hz (uudet tapaukset 16-): varaus aikaan eika vuoroon sidottuna, jotta vanha uuttosilmukka (vuoro ~0,3 ms
        # valein) ja pre_infusion_phased (vuoro vain tauoissa) saavat saman maaran varauksia sekunnissa
        self.stall_hz, self.last = stall_hz, None

    async def sleep_ms(self, ms):
        if self.stall_hz:
            if self.last is None: self.last = U.us
            if random.random() < 1.0 - math.exp(-self.stall_hz * (U.us - self.last) / 1e6):
                U.us += random.randint(*self.stall_ms) * 1000
            U.us += ms * 1000 if ms > 0 else 150
            self.last = U.us
            return
        U.us += ms * 1000 if ms > 0 else 150
        if self.stall_p and random.random() < self.stall_p:
            U.us += random.randint(*self.stall_ms) * 1000   # toinen tehtava (BLE, vaaka) varaa vuoron


def run(bd, until_s=None, stall_p=0.0, seed=1, stall_ms=(5, 15), aio=None):
    random.seed(seed)
    GC.start()
    start = U.us
    # Aikaraja aina: ajo, jonka pito ei ala, ei paaty koskaan (26.9.2026: kaksi testiajoa pyori ~80 min).
    # 30 s virtuaaliaikaa ylittaa jokaisen tapauksen pidon; raja -> reason=stop -> tapaus kaatuu.
    lim = 30.0 if until_s is None else until_s
    keep = lambda: U.us - start < lim * 1e6
    out = io.StringIO()
    with redirect_stdout(out):
        asyncio.run(F.pre_infusion_phased(bd, U, aio or Asyncio(stall_p, stall_ms), Ratio(), keep))
    return out.getvalue()


class HookAsyncio(Asyncio):
    """Asyncio, joka kutsuu fn():aa kerran ensimmaisessa vuorossa virtuaaliajan at_s jalkeen (tapaus 23)."""
    def __init__(self, at_s, fn, **kw):
        Asyncio.__init__(self, **kw)
        self.at, self.fn, self.t_fn = at_s * 1e6, fn, None

    async def sleep_ms(self, ms):
        if self.t_fn is None and U.us >= self.at:
            self.t_fn = U.us
            self.fn()
        await Asyncio.sleep_ms(self, ms)


class Stamp(io.StringIO):
    """stdout, joka kirjaa jokaisen rivin virtuaaliajan (us) kirjoitushetkella: vanhan ja uuden uuttopolun rivit samalle
    aika-akselille kuin Plant.probe."""
    def __init__(self):
        super().__init__()
        self.at, self.buf = [], ''

    def write(self, x):
        if not self.buf: self.at.append(U.us)
        self.buf += x
        if self.buf.endswith('\n'): self.buf = ''
        return super().write(x)


def run_brew(bd, until_s, bim=1, seed=1, stall_hz=0.0, stall_ms=(5, 15), gc=False, iq_cost=0):
    """run_shot (tshot-polku) virtuaalikellolla: pim:1-esiuutto ja bim:<bim>-uutto, kunnes aikaraja. Palauttaa (teksti,
    [(us, rivi)])."""
    import classes
    random.seed(seed)
    ps = classes.PressureSensor.__new__(classes.PressureSensor)
    ps.pressure_sensor, ps.gain, ps.offset, ps.window_peak = bd.pressure_sensor.pressure_sensor, 1.0, -0.99, 0.0
    bd.pressure_sensor = ps
    bd.brew_method = bim
    if gc: GC.enable()
    GC.start()
    IQ_CLOSE_US[0] = iq_cost
    start = U.us
    keep = lambda: U.us - start < until_s * 1e6
    out = Stamp()
    try:
        with redirect_stdout(out):
            asyncio.run(F.run_shot(bd, U, Asyncio(stall_ms=stall_ms, stall_hz=stall_hz), Ratio(), keep, 'TS', False))
    finally:
        IQ_CLOSE_US[0] = 0
        bd.gc_auto, bd.gc_auto_t = GC.auto, list(GC.auto_t)
        GC.disable()
    text = out.getvalue()
    return text, list(zip(out.at, text.splitlines()))


def field(text, prefix, key):
    # Ensimmainen prefiksilla alkava rivi, jolla avain on: EU_END on jaettu riveihin EU_END ja EU_END2 (<= 255 merkkia)
    for line in text.splitlines():
        if line.startswith(prefix):
            m = re.search(r'\b%s=(\S+)' % key, line)
            if m: return m.group(1)
    return None


def num(text, prefix, key):
    v = field(text, prefix, key)
    return float(v) if v is not None else float('nan')


# Tilastolliset tarkistukset (EXPRESSO-SMOKE-TILASTO): kohinasta tai verkon vaiheesta riippuva tulos ajetaan
# N siemenella/vaiheella. Hyvaksynta: keskiarvo valilla [lo, hi] ja sen ulkopuolella enintaan osuus share.
# 1. ajo ilman edellisen tietoa lahtee alakanttiin (paatos 26.9.2026), joten sille omat rajat (kayttaja 26.9.2026:
# rampin viive <= 0,5, pidon ka -0,15...+0,1); kohinaisen parin hanta ~25 % -> osuus 1/3.
N_PHASE = 12            # kohinattomat: vain vaihe vaihtelee
N_NOISE = 24            # kohinaiset parit: 24:lla keskiarvon sd ~0,01 bar
STAT_SHARE = 0.25
NOISE_SHARE = 1 / 3


def stat(check, name, xs, hi, lo=None, share=STAT_SHARE, fmt='%+.3f'):
    mean = sum(xs) / len(xs)
    n_out = sum(1 for x in xs if x > hi or (lo is not None and x < lo))
    check('%s [N=%d: ka, ulkona ≤ %d %%]' % (name, len(xs), round(share * 100)),
          mean <= hi and (lo is None or mean >= lo) and n_out <= share * len(xs),
          ('ka ' + fmt + ', min ' + fmt + ', max ' + fmt + ', ulkona %d/%d') % (mean, min(xs), max(xs), n_out, len(xs)))


def run9_dev(seed, carry, delta=0.12, tau=9.0):
    """Laitteeseen sovitettu kiinni-tila kohinalla; palauttaa pidon 2 s keskiarvon poikkeaman ja opitut arvot."""
    bd = BrewData(hold_s=6.0, phi_us=(3100.0 * seed) % 20000, delta=delta, tau=tau, fill_us=1000000,
                  noise=0.02, cyc_sd=0.25)
    if carry: bd.learned_ff_pre, bd.eu_g_pre, bd.eu_coast_s, bd.eu_tau_pre = carry
    out = run(bd, stall_p=0.008, seed=seed)
    hold = num(out, 'EU_HOLD', 't_ms')
    ps = [float(l.split()[2]) for l in out.splitlines() if l.startswith('EU ') and hold <= int(l.split()[1]) < hold + 2000]
    return (sum(ps) / len(ps) - 2.5) if ps else 9.0, (bd.learned_ff_pre, bd.eu_g_pre, bd.eu_coast_s, bd.eu_tau_pre)


# ---- uutto 8 bar (tapaukset 16-21, EXPRESSO-UUTTO-8BAR) ----
# Malli testit/uutto8_sovitus.py: jousto c0 + 1/(1 + p)^2, vuoto ~ p^0,8, viive iskun puolijakson jalkeen 10 ms (= ~40 ms
# kaskysta, TILAUS-I; 8 barin viivetta ei sovitettu), taytto 0,3 s kuten tapaus 15.
M8 = dict(c0=0.03, leak_n=0.8, lag_us=10000, fill_us=300000)
N8_PHASE = 24           # kohinattomat vaiheet: 6:lla otoskohina (sd 0,015 bar) kaatoi 24:n, 24:lla HEAD ja V-3601 samat
N8_NOISE = 8            # kohinaiset siemenet
N24_NOISE = 64          # 24: vertailu vanhan polun keskiarvoon + hajontaan. 8:lla itse raja heilui 0,029-0,056 (sd 0,012-0,026),
                        # 64:lla HEAD 0,036 ja kaari 0,041, vanha polku molemmissa 0,029 +- 0,02 (31.12.2026)


def dev10(seed):
    """Tapaus 10: pidon poikkeama, kun edellisen ajon opitut arvot ovat kaytossa."""
    return run9_dev(seed + 50, run9_dev(seed, None)[1])[0]


def kappa8(p):
    return (M8['c0'] + 1.0 / (1.0 + p) ** 2) / (M8['c0'] + 1.0 / 3.5 ** 2)


def tau_for_need8(s25, need):
    """tau25, jolla pidon tarve 8 barissa on need (tarve8 = tarve25 x (8/2,5)^0,8, tarve25 = 2,5 / (50 s25 tau25))."""
    return (8.0 / 2.5) ** M8['leak_n'] * 2.5 / (50.0 * s25 * need)


TURN8 = {n: tau_for_need8(0.27, n) for n in (0.3, 0.6, 0.2)}
STATES8 = {'tiivis': (0.27, tau_for_need8(0.27, 0.1)), '25b': (0.238, 0.77), '26b': (0.129, 3.74), 'kaanto': (0.27, TURN8[0.3])}


def brew_bd(st, seed, noisy, turns=None):
    s25, tau25 = STATES8[st]
    bd = BrewData(hold_s=6.0, phi_us=(3100.0 * seed) % 20000, delta=s25, tau=tau25, noise=0.02 if noisy else 0.0,
                  cyc_sd=0.25 if noisy else 0.0, turns=turns, **M8)
    # Edellisen ajon esiuuton tiedot (kuten laitteella hyvaksynnan jalkeen): tarve = mallin tarve 2,5 barissa
    bd.learned_ff_pre, bd.eu_g_pre, bd.eu_coast_s, bd.eu_tau_pre = 2.5 / (50.0 * s25 * tau25), 9.0, 0.1, 1.5
    return bd


def brew24(a):
    """Tapauksen 24 yksi uutto omassa prosessissa: (loki, brew_metrics). c1x=0 = vanha polku 10 ms tauoilla (vertailutaso)."""
    st, seed, noisy, c1x = a
    bd, keep_gap = brew_bd(st, seed, noisy), F.EU_GAP10
    if c1x: bd.temperature_sensor, bd.eu_c1x = C1Exec(), 1
    else: F.EU_GAP10 = True
    try:
        txt, stamps = run_brew(bd, 16.0, bim=1, seed=seed, stall_hz=5.0 if noisy else 0.0)
    finally:
        F.EU_GAP10 = keep_gap
    return txt, brew_metrics(bd, txt, stamps, 1)


def brew25(a):
    """Tapauksen 25 uutto omassa prosessissa: sama siemen ilman ilmaa ja ilman kanssa (air_us). Ilma paastaa paineen 1 bariin
    40 ms ennen uuton alkua. Palauttaa (wait_ms, p, base, suurin ja pienin ero kayraan, rms, suurin paine kayran alusta)."""
    st, seed, noisy, air_us = a

    def brew(at):
        bd = brew_bd(st, seed, noisy)
        bd.temperature_sensor, bd.eu_c1x = C1Exec(), 1
        get, pl, t_brew = bd.get_brew_round_time, bd.plant, []
        adv = pl.advance

        def brew_start():
            t_brew.append(U.us)
            return get()

        def advance(now):
            adv(now)
            if at and now >= at and not pl.air_until: pl.p, pl.air_until = 1.0, at + air_us

        bd.get_brew_round_time, pl.advance = brew_start, advance
        return bd, run_brew(bd, 16.0, bim=1, seed=seed)[0], t_brew[0]

    bd, txt, tb = brew(0)
    if air_us: bd, txt, tb = brew(tb - 40000)
    wait, p, base = (num(txt, 'EB_CURVE', k) for k in ('wait_ms', 'p', 'base'))
    tc, rad, pr = tb + wait * 1000, num(txt, 'EB_START', 'rad'), p100(bd.plant.probe)
    err = [v - F._eb_ramp(base, F.EB_RAMP_BAR_PER_S, 8.0, (t - tc) / 1e6, rad, F.EB_FOOT_S)[0]
           for t, v in pr if tc <= t <= tc + 2500000]
    return wait, p, base, max(err), min(err), math.sqrt(sum(e * e for e in err) / len(err)), max(v for t, v in pr if t > tc)


def brew26(a):
    """Tapauksen 26 uutto omassa prosessissa: kahvan tarve kasvaa uuton nousussa (V-5134: laitteen oma uutto 0,25 -> 0,83).
    G annetaan, koska opittu G on laitteella 15-60. Palauttaa (suurin alitus, rms, suurin paine kayran alusta)."""
    seed, g = a
    STATES8['kasvu'] = (0.27, tau_for_need8(0.27, 0.25))
    bd = brew_bd('kasvu', seed, True, [(us, tau_for_need8(0.27, n)) for us, n in ((600000, 0.47), (1200000, 0.6), (2500000, 0.83))])
    bd.temperature_sensor, bd.eu_c1x = C1Exec(), 1
    bd.eb_g, bd.eb_tau, bd.eb_x = g, 0.9, 0.0
    txt, stamps = run_brew(bd, 14.0, bim=1, seed=seed)
    tc = [t for t, x in stamps if x.startswith('EB_CURVE')][0]
    base, rad = num(txt, 'EB_CURVE', 'base'), num(txt, 'EB_START', 'rad')
    pr = [(t, v) for t, v in p100(bd.plant.probe) if t >= tc]
    e = [v - F._eb_ramp(base, F.EB_RAMP_BAR_PER_S, 8.0, (t - tc) / 1e6, rad, F.EB_FOOT_S)[0] for t, v in pr if t <= tc + 3500000]
    return min(e), math.sqrt(sum([x * x for x in e]) / len(e)), max([v for _, v in pr])


def p100(probe):
    """Plant.probe (1 ms) -> 100 ms liukuva keskiarvo 10 ms valein: [(us, bar)]."""
    import bisect
    ts, ps = [t for t, _ in probe], [p for _, p in probe]
    cum = [0.0]
    for p in ps: cum.append(cum[-1] + p)
    out, t = [], ts[0] + 100000
    while t <= ts[-1]:
        a, b = bisect.bisect_left(ts, t - 100000), bisect.bisect_right(ts, t)
        if b > a: out.append((t, (cum[b] - cum[a]) / (b - a)))
        t += 10000
    return out


def brew_metrics(bd, txt, stamps, bim, target=8.0):
    """Siirtyman suureet todellisesta paineesta (100 ms): ylitys uuton alusta pidon 1. s:n loppuun, pienin paine pidon
    1. s:ssa, pidon 2-5 s keskiarvo (poikkeamina tavoitteesta), uuton alusta pitoon (s); uudelta polulta myos kello."""
    pr = p100(bd.plant.probe)
    tb = next(t for t, l in stamps if (l.startswith('EU_END ') if bim else l.startswith('TS ')))
    th = next((t for t, l in stamps if l.startswith('EB_HOLD')), None) if bim else \
        next((t for t, p in pr if t > tb and p >= target - 0.1), None)
    m = dict(maxline=max(len(l) for l in txt.splitlines()), sd_hold=9e9, sd_pre=9e9, sk10_4=0, sk20_4=0)
    if th is None:
        tail = [p for t, p in pr if t > pr[-1][0] - 3e6]
        m.update(over=max(p for t, p in pr if t >= tb) - target, drop=-9.0, m25=sum(tail) / len(tail) - target, t_hold=99.0)
        return m
    m.update(over=max(p for t, p in pr if tb <= t <= th + 1e6) - target,
             drop=min(p for t, p in pr if th <= t <= th + 1e6) - target,
             m25=sum(p for t, p in pr if th + 2e6 <= t < th + 5e6) / max(1, sum(1 for t, p in pr if th + 2e6 <= t < th + 5e6)) - target,
             t_hold=(th - tb) / 1e6)
    if bim:
        hold_ms = int(field(txt, 'EB_HOLD', 't_ms'))
        rows = [(int(l.split()[1]), float(re.search(r'sd_us=(\S+)', l).group(1)), int(re.search(r'sk10=(\d+)', l).group(1)),
                 int(re.search(r'sk20=(\d+)', l).group(1))) for l in txt.splitlines()
                if l.startswith('EU ') and l.split()[6] in ('3', '4')]
        h = [r for r in rows if r[0] >= hold_ms]
        m.update(sd_hold=h[0][1], sd_pre=num(txt, 'EU_END2', 'sd_us'), sk10_4=h[-1][2] - h[0][2], sk20_4=h[-1][3] - h[0][3])
    return m


def turn_metrics(pr, tt, target=8.0, band=0.3):
    """Kuristimen kaanto hetkella tt: aika kaistalle target +- band niin, etta paine pysyy siella 0,5 s (s; 9,9 = ei
    palannut), ja keskiarvo 1,5-3 s kaannosta - target."""
    ts = [t for t, _ in pr if t >= tt]
    back = next(((t - tt) / 1e6 for t in ts if all(abs(p - target) <= band for u, p in pr if t <= u <= t + 500000)), 9.9)
    seg = [p for t, p in pr if tt + 1.5e6 <= t < tt + 3e6]
    return back, (sum(seg) / len(seg) - target) if seg else 9.9


def stat_ok(xs, hi, lo, share):
    mean = sum(xs) / len(xs)
    n_out = sum(1 for x in xs if x > hi or (lo is not None and x < lo))
    return mean <= hi and (lo is None or mean >= lo) and n_out <= share * len(xs)


class _Settings:
    """save_settings/load_settings-testin brew_data: get_* palauttaa 1.0, set_* ei tee mitaan."""
    def __init__(self):
        self.learned_ff_pre, self.eu_g_pre, self.eu_tau_pre, self.eu_coast_s, self.eu_coast_fast_s = 0.3, 0.0, 0.0, 0.3, 0.2
        self.eb_ff, self.eb_x, self.eb_g, self.eb_tau, self.eb_coast_s = 0.0, 0.0, 0.0, 0.0, F.EB_COAST_S0

    def __getattr__(self, name):
        if name.startswith('get_'): return lambda *a: 1.0
        if name.startswith('set_'): return lambda *a: None
        raise AttributeError(name)


def settings_roundtrip():
    import json
    import tempfile
    cwd = os.getcwd()
    with tempfile.TemporaryDirectory() as d, redirect_stdout(io.StringIO()):
        os.chdir(d)
        try:
            a = _Settings()
            a.eb_ff, a.eb_x, a.eb_g, a.eb_tau, a.eb_coast_s = 0.61, 2.4, 23.5, 0.62, 0.137
            F.save_settings(a, json)
            b = _Settings()
            F.load_settings(json, b)
            ok = (b.eb_ff, b.eb_x, b.eb_g, b.eb_tau, b.eb_coast_s) == (0.61, 2.4, 23.5, 0.62, 0.137)
            data = json.load(open('settings.txt'))
            for k in ('eb_ff', 'eb_x', 'eb_g', 'eb_tau', 'eb_coast_s'): del data[k]
            json.dump(data, open('settings.txt', 'w'))
            c = _Settings()
            F.load_settings(json, c)
            ok = ok and (c.eb_ff, c.eb_x, c.eb_g, c.eb_tau, c.eb_coast_s) == (0.0, 0.0, 0.0, 0.0, F.EB_COAST_S0)
        finally:
            os.chdir(cwd)
    return ok


def c1x_vals(txt):
    ln = [l for l in txt.splitlines() if l.startswith('EU_C1X n=')]
    return dict(kv.split('=') for kv in ln[0].split()[1:]) if ln else {}


def osa1(check):
    """Tapaukset 1-15: esiuutto."""
    # 1 perusajo 2,5 bar, pito 5 s
    bd = BrewData(phi_us=7300.0)
    out = run(bd)
    open('/tmp/esiuutto_smoke_1.log', 'w').write(out)
    check('1 ajo loppuun pitoajan jälkeen', field(out, 'EU_END', 'reason') == 'done', field(out, 'EU_END', 'reason'))
    pos = [out.find(k) for k in ('EU_START', 'EU_CUT', 'EU_COAST', 'EU_HOLD', 'EU_END')]
    check('1 vaiheet järjestyksessä (start, cut, coast, hold, end)', all(0 <= a < b for a, b in zip(pos, pos[1:])), str(pos))
    check('1 pumppurele pois lopussa', bd.pump.v == 0)
    over = num(out, 'EU_END', 'over')
    # Yliampuman ikkuna kattaa pidon ensimmaisen sekunnin (EU_OVER_MS), jolloin mallin iskukoko 0,2 bar
    # nakyy jo pidon sahalaitana: raja on yksi isku, ei sen alle
    check('1 yliampuma ≤ yksi isku (0,2 bar)', over <= 0.2, '%+.2f bar' % over)
    hm, hs = num(out, 'EU_END', 'hold_mean'), num(out, 'EU_END', 'hold_sd')
    check('1 pidon keskiarvo 2,5 ± 0,05 bar', abs(hm - 2.5) <= 0.05, '%.3f' % hm)
    check('1 pidon hajonta < 0,1 bar', hs < 0.1, '%.3f' % hs)
    sk10, sk20 = int(num(out, 'EU_END', 'sk10')), int(num(out, 'EU_END', 'sk20'))
    check('1 tauot kaikki 20 ms (EU_GAP10 = False)', sk10 == 0 and sk20 > 0, 'sk10=%d sk20=%d' % (sk10, sk20))
    check('1 ei myöhästymisiä', field(out, 'EU_END', 'late') == '0', field(out, 'EU_END', 'late'))
    fw = int(num(out, 'EU_END', 'strokes'))
    check('1 laitteen iskut = mallin iskut (±2): tauot osuvat', abs(bd.plant.strokes - fw) <= 2,
          'laite %d, malli %d, poistettu %s' % (fw, bd.plant.strokes, field(out, 'EU_END', 'rm')))
    offs = bd.plant.pause_offs[5:]
    if offs:
        mean_off = sum(offs) / len(offs)
        check('1 tauon alku passiivisen puolijakson keskellä (±2 ms)', abs(mean_off - HALF_US / 2) < 2000,
              'keskim. %.0f us, min %.0f, max %.0f (puolijakso %.0f)' % (mean_off, min(offs), max(offs), HALF_US))
    check('1 kello seuraa verkkoa', abs(num(out, 'EU_END', 'hz') - F_MAINS) < 0.02, field(out, 'EU_END', 'hz'))
    check('1 nousun ikkunat eivät opeta kelloa (gate=-1 ennen EU_CUT)',
          all('gate=-1' in l for l in out[:out.find('EU_CUT')].splitlines() if l.startswith('VKELLO')))
    check('1 opittu ff päivittyi (pito ≥ 2 s)', abs(bd.learned_ff_pre - 0.3) > 1e-3, '%.2f' % bd.learned_ff_pre)

    # 2 jälkinousun oppiminen: toinen ajo samalla laitteella. Nopea ja hidas nousu opitaan erikseen
    # (EXPRESSO-ESIUUTTO-UUTTOASENTO): tarkistetaan katkaisun nousunopeuden luokka
    fast = num(out, 'EU_CUT', 'rate') >= F.EU_RATE_FAST
    attr, c0 = ('eu_coast_fast_s', F.EU_COAST_FAST_S0) if fast else ('eu_coast_s', F.EU_COAST_S0)
    c1 = getattr(bd, attr)
    bd.plant.p, bd.plant.pending = 0.0, []    # ajojen valissa paine purkautuu kuristimen lapi
    out2 = run(bd, seed=2)
    open('/tmp/esiuutto_smoke_2.log', 'w').write(out2)
    check('2 jälkinousu opittu ja rajoissa (%s)' % ('nopea' if fast else 'hidas'),
          F.EU_COAST_MIN <= getattr(bd, attr) <= F.EU_COAST_MAX and c1 != c0, '%.3f -> %.3f' % (c1, getattr(bd, attr)))
    check('2 toinen ajo: yliampuma ≤ yksi isku (0,2 bar)', num(out2, 'EU_END', 'over') <= 0.2, field(out2, 'EU_END', 'over'))

    # 3 pysähdykset (toinen tehtävä varaa vuoron 5-15 ms). vv=0 (euv:0, vanha vuorosaanto): myohastymisvahti jattaa tauon
    # tekematta. vv=1 (EXPRESSO-ESIUUTTO-VUORONVARAUS): vaiheessa 2 vuoro vain releen ollessa pois ja seuraavan jakson
    # ollessa tauko, joten vuoron varaus ei myohastyta yhtaan taukoa; vahti jaa varmistukseksi (keskeytykset).
    for vv in (0, 1):
        bd3 = BrewData(phi_us=2100.0)
        bd3.eu_vv = vv
        out3 = run(bd3, stall_p=0.005, seed=3)
        open('/tmp/esiuutto_smoke_3_vv%d.log' % vv, 'w').write(out3)
        c3 = '3 pysähdykset vv=%d' % vv
        check('%s: ajo loppuun' % c3, field(out3, 'EU_END', 'reason') == 'done', field(out3, 'EU_END', 'reason'))
        # Vain kellon lukituttua alkaneet tauot (2,5 sd < EU_PHASE_OK_US): sita ennen 20 ms
        # tauko poistaa iskun vaiheesta riippumatta, eika ajon lopun katkaisu (rele ei palaa) ole tauko. Kun kello jatkui
        # edellisesta tapauksesta, HEADin vaihe vaisti molemmat sattumalta (EXPRESSO-SMOKE-TILASTO).
        t_lock = next((int(l.split()[1]) * 1000 for l in out3.splitlines() if l.startswith('EU ')
                       and 2.5 * float(re.search(r'sd_us=(\S+)', l).group(1)) < F.EU_PHASE_OK_US), None)
        offs10 = [o for o, t, n in zip(bd3.plant.pause_offs, bd3.plant.pause_t, bd3.plant.pause_lens)
                  if n is not None and t_lock is not None and t >= t_lock]
        bad = [o for o in offs10 if o >= HALF_US]
        check('%s: jokainen tehty tauko alkaa passiivisella puolijaksolla' % c3, not bad and offs10,
              '%d/%d väärin, late=%s miss=%s' % (len(bad), len(offs10), field(out3, 'EU_END', 'late'),
                                               field(out3, 'EU_END', 'miss')))
        if vv:
            check('%s: ei myöhästyneitä taukoja (late = 0)' % c3, int(num(out3, 'EU_END', 'late')) == 0,
                  field(out3, 'EU_END', 'late'))
        else:
            check('%s: vahti toimi (late > 0)' % c3, int(num(out3, 'EU_END', 'late')) > 0, field(out3, 'EU_END', 'late'))
        check('%s: pito 2,5 ± 0,08 bar' % c3, abs(num(out3, 'EU_END', 'hold_mean') - 2.5) <= 0.08,
              field(out3, 'EU_END', 'hold_mean'))

    # 4 pysäytys kesken pidon
    bd4 = BrewData(phi_us=15000.0)
    out4 = run(bd4, until_s=3.0, seed=4)
    check('4 pysäytys: reason=stop ja rele pois', field(out4, 'EU_END', 'reason') == 'stop' and bd4.pump.v == 0,
          field(out4, 'EU_END', 'reason'))

    # 5 huuhtelu: vuoto niin suuri, ettei paine nouse puoleen tavoitteesta -> pumppua ei katkota
    bd5 = BrewData(tau=0.1, phi_us=500.0)
    out5 = run(bd5, until_s=3.0, seed=5)
    check('5 huuhtelu: ei katkaisua, ei taukoja', 'EU_CUT' not in out5 and field(out5, 'EU_END', 'rm') == '0',
          'max=%s rm=%s' % (field(out5, 'EU_END', 'max'), field(out5, 'EU_END', 'rm')))

    # 6 kohinainen taytto kuten laitteella (b/c-ajot): 2,4 s ilman painetta, jaksokohina sd 0,3 bar
    bd6 = BrewData(phi_us=4100.0, fill_us=2400000, cyc_sd=0.3)
    out6 = run(bd6, seed=6)
    open('/tmp/esiuutto_smoke_6.log', 'w').write(out6)
    cut_p, cut_ms = num(out6, 'EU_CUT', 'p'), num(out6, 'EU_CUT', 't_ms')
    # Taytto loppuu 2,4 s + viive 40 ms. Nopea nousu saa katkaista jo 1/4 tavoitteesta (EXPRESSO-ESIUUTTO-ALKU): raja
    # oli p5 >= 1,0 / t > 2,6 s vanhan 1/2 tavoitteen saannon mukaan; uusi katkaisee 2593 ms / 0,92 todellisessa nousussa.
    check('6 taytto: katkaisu vasta taytön jälkeen, ei piikistä (t > 2,44 s, p5 ≥ 1/4 tavoite)',
          cut_ms > 2440 and cut_p >= 0.625, 't=%s ms p=%s' % (field(out6, 'EU_CUT', 't_ms'), field(out6, 'EU_CUT', 'p')))
    hold_p = num(out6, 'EU_HOLD', 'p')
    check('6 taytto: pito alkaa vasta tavoitepaineessa (p5 ≥ 2,4)', hold_p >= 2.4, field(out6, 'EU_HOLD', 'p'))
    check('6 taytto: yliampuma (p5) ≤ 0,3 bar', num(out6, 'EU_END', 'over') <= 0.3, field(out6, 'EU_END', 'over'))
    check('6 taytto: pidon keskiarvo 2,5 ± 0,1', abs(num(out6, 'EU_END', 'hold_mean') - 2.5) <= 0.1,
          field(out6, 'EU_END', 'hold_mean'))

    # 7 laitteeseen sovitettu malli (esiuutto-20260924-d/e): jaksokohina sd 0,25 ja pysahdykset 0,8 %
    # asyncio-vuoroista toistavat laitteen pidon p5-hajonnan 0,16-0,17, iskuvaihtelun ~0,9 / 100 ms,
    # late 13-18 ja jaksohajonnan 0,25. Myohastynyt paatos (5-10 ms) ei saa jattaa jaksoa ilman paatosta:
    # vanha koodi paasti 14-24 laskematonta iskua ajossa.
    gaps = []
    for seed in (7, 8, 9):
        bd7 = BrewData(hold_s=6.0, phi_us=(7300.0 * seed) % 20000, cyc_sd=0.25)
        out7 = run(bd7, stall_p=0.008, seed=seed)
        gaps.append(int(num(out7, 'EU_END', 'strokes')) - bd7.plant.strokes)
    check('7 sovitettu malli: laitteen iskut = mallin iskut (±4) pysähdyksissä', all(abs(g) <= 4 for g in gaps),
          'laite - malli %s' % gaps)

    # 8 loppunosto sovitetulla iskumallilla (esiuutto-20260925-a/b: iskukoko ~0,1 bar, vuoto tau ~1,6 s,
    # tayttö ~1 s), ilman kohinaa: ramppi ei saa jaada nousemaan pelkan P-termin varassa. Vanha koodi:
    # katkaisusta pitoon 1,4-1,6 s ja paine ~0,6 bar rampin alla. Viimeiset 0,1-0,2 bar ennen pitoa
    # vievat hitaalla vuodolla ~0,4 s, eika sita kiirehdita (ylitys).
    # Kohinaton, joten tulos riippuu vain verkon vaiheesta: N_PHASE vaihetta, tilastollinen tarkistus (EXPRESSO-SMOKE-TILASTO).
    r8 = {1: [], 2: []}
    for seed in range(80, 80 + N_PHASE):
        bd8 = BrewData(hold_s=3.0, phi_us=(3100.0 * seed) % 20000, delta=0.1, tau=1.6, fill_us=1000000, noise=0.0)
        for r in (1, 2):
            bd8.plant.p, bd8.plant.pending, bd8.plant.t_first = 0.0, [], None
            out8 = run(bd8, seed=seed)
            cut8, hold8 = num(out8, 'EU_CUT', 't_ms'), num(out8, 'EU_HOLD', 't_ms')
            lag = max([float(l.split()[3]) - float(re.search(r'p5=(\S+)', l).group(1)) for l in out8.splitlines()
                       if l.startswith('EU ') and cut8 + 150 < int(l.split()[1]) < hold8
                       and float(l.split()[3]) < float(field(out8, 'EU_START', 'target'))] or [0.0])
            r8[r].append((lag, hold8 - cut8, num(out8, 'EU_END', 'over')))
    for r in (1, 2):
        lim8 = 0.5 if r == 1 else 0.3       # ajo 1 ilman edellisen tietoa: omat rajat
        stat(check, '8 sovitettu malli ajo %d: paine enintään %s bar rampin alla' % (r, ('%.1f' % lim8).replace('.', ',')),
             [x[0] for x in r8[r]], lim8)
        # Pyoristys (EU_ROUND_S, V-3601): viimeinen 1 bar kestaa 1 s, ja 1. ajo katkaisee matalalta (malli max 2,76 s)
        c2h8 = 3000 if r == 1 else 1500
        stat(check, '8 sovitettu malli ajo %d: katkaisusta pitoon ≤ %.1f s' % (r, c2h8 / 1000), [x[1] for x in r8[r]], c2h8, fmt='%.0f')
        stat(check, '8 sovitettu malli ajo %d: yliampuma ≤ 0,2 bar' % r, [x[2] for x in r8[r]], 0.2)

    # 9 pidon myotakytkenta (EXPRESSO-ESIUUTTO-FF): vuoto edellisen ajon pidosta, G taman ajon noususta, ja
    # ensimmainen ajo alakanttiin (laite 26.9.2026: nousun arvio 0,22-0,43, tarve 0,09-0,10). Tilat: lampin
    # (iskukoko 0,1, tau 1,6 s, tarve 0,31), kylma (0,15 / 2,2, tarve 0,15) ja kiinni (0,05 / 10 s, tarve 0,10:
    # hidas nousu kuten 26.9. a-ajo). Parit: 1. ajo ilman edellista, 2. ajo edellisen pidon tiedoilla.
    states = {'lämmin': (0.1, 1.6), 'kylmä': (0.15, 2.2), 'kiinni': (0.05, 10.0)}

    def run9(state, seed, noisy, carry=None):
        delta, tau = states[state]
        bd9 = BrewData(hold_s=6.0, phi_us=(3100.0 * seed) % 20000, delta=delta, tau=tau, fill_us=1000000,
                       noise=0.02 if noisy else 0.0, cyc_sd=0.25 if noisy else 0.0)
        if carry: bd9.learned_ff_pre, bd9.eu_g_pre, bd9.eu_coast_s, bd9.eu_tau_pre = carry
        out9 = run(bd9, stall_p=0.008 if noisy else 0.0, seed=seed)
        open('/tmp/esiuutto_smoke_9_%s_%d.log' % (state, seed), 'w').write(out9)
        hold9 = num(out9, 'EU_HOLD', 't_ms')
        ps = [float(l.split()[2]) for l in out9.splitlines() if l.startswith('EU ') and hold9 <= int(l.split()[1]) < hold9 + 2000]
        need = 2.5 / (50 * delta * tau)
        return dict(ff=num(out9, 'EU_CUT', 'ff') - need, dev=(sum(ps) / len(ps) - 2.5) if ps else 9.0,
                    c2h=hold9 - num(out9, 'EU_CUT', 't_ms'), learn=bd9.learned_ff_pre - need,
                    over=num(out9, 'EU_END', 'over')), (bd9.learned_ff_pre, bd9.eu_g_pre, bd9.eu_coast_s, bd9.eu_tau_pre)

    # 1. ajo kohinattomana riippuu vain verkon vaiheesta: N_PHASE vaihetta. ff ja opittu tarve ovat vaiheesta
    # riippumattomia (hajonta < 0,01), joten ne pysyvat jokaisen ajon tarkistuksina.
    first = {}
    for st in ('lämmin', 'kylmä'):
        rs = []
        for seed in range(90, 90 + N_PHASE):
            r, c = run9(st, seed, False)
            rs.append(r)
            if seed == 90: first[st] = c
        check('9 1. ajo %s: ff ei yli tarpeen (≤ +0,05)' % st, all(r['ff'] <= 0.05 for r in rs),
              'max %+.2f' % max(r['ff'] for r in rs))
        stat(check, '9 1. ajo %s: pidon 2 s keskiarvo 2,5 −0,15…+0,1' % st, [r['dev'] for r in rs], 0.1, lo=-0.15)
        stat(check, '9 1. ajo %s: katkaisusta pitoon ≤ 3,0 s' % st, [r['c2h'] for r in rs], 3000, fmt='%.0f')
        check('9 1. ajo %s: pidon tarve opittu (±0,03)' % st, all(abs(r['learn']) <= 0.03 for r in rs),
              'max |%.3f|' % max(abs(r['learn']) for r in rs))
    for a, b in (('lämmin', 'kylmä'), ('kylmä', 'lämmin')):
        r, _ = run9(b, 91, False, first[a])
        check('9 %s -> %s: ff ±0,1 tarpeesta' % (a, b), abs(r['ff']) <= 0.1, '%+.2f' % r['ff'])
        check('9 %s -> %s: pidon 2 s keskiarvo 2,5 ± 0,05, yliampuma ≤ 0,2' % (a, b),
              abs(r['dev']) <= 0.05 and r['over'] <= 0.2, '%+.2f bar, over %.2f' % (r['dev'], r['over']))
    # Kiinni: 1. ajo yliarvioi (tunnettu raja, laite 26.9. a), mutta oppii tarpeen, ja 2. ajo osuu
    r1, c1 = run9('kiinni', 92, False)
    check('9 1. ajo kiinni: pidon tarve opittu (±0,03)', abs(r1['learn']) <= 0.03, '%+.3f (1. ajon ff %+.2f)' % (r1['learn'], r1['ff']))
    r2, _ = run9('kiinni', 93, False, c1)
    check('9 kiinni -> kiinni: pidon 2 s keskiarvo 2,5 ± 0,05', abs(r2['dev']) <= 0.05, '%+.2f bar' % r2['dev'])
    # Kohina (jaksokohina 0,25, pysahdykset 0,8 %): lampin -> kylma ja kylma -> lampin, N_NOISE siementa. 3 siementa
    # "kaikki rajan sisalla" kaatui ~joka toisella toteumalla (osuus yli ±0,1 ~20 %).
    for a, b in (('lämmin', 'kylmä'), ('kylmä', 'lämmin')):
        devs = []
        for seed in range(200, 200 + N_NOISE):
            _, c = run9(a, seed, True)
            r, _ = run9(b, seed + 100, True, c)
            devs.append(r['dev'])
        stat(check, '9 kohina %s -> %s: pidon 2 s keskiarvo 2,5 ± 0,1' % (a, b), devs, 0.1, lo=-0.1, share=NOISE_SHARE)

    # 10 pidon alun ylitys kohinasta (EXPRESSO-ESIUUTTO-ALKU): laite 26.9. g/h, kuristin lahes kiinni (tarve ~0,05,
    # tau_obs ~9 s), edellisen pidon tieto (ff = tarve). Jaksokohina 0,25 ja pysahdykset 0,8 %. Nollaan rajattu duty
    # tasasuuntasi kohinan lisaiskuiksi: vanha koodi 2 s keskiarvo +0,16 (max +0,39) 24 siemenella, laite g +0,11.
    # 32 siementa: yhden ajon hajonta on 0,044, joten 8 siemenen keskiarvo heilui 0,016 eli koko marginaalin (V-3601).
    with multiprocessing.get_context('fork').Pool(min(8, os.cpu_count() or 1)) as pool:
        devs = pool.map(dev10, range(100, 132), 1)
    mean10 = sum(devs) / len(devs)
    check('10 kiinni + kohina, edellisen tieto: pidon 2 s keskiarvo ka ≤ +0,06, max ≤ +0,2',
          mean10 <= 0.06 and max(devs) <= 0.2, 'ka %+.3f, max %+.2f' % (mean10, max(devs)))

    # 10b 1. ajo ilman tallennettua tietoa (laite 26.9. f: kuristin lahes kiinni, tarve ~0,05, tau_obs ~9 s, taytto, nousu
    # 4,5-6 bar/s): p5 nousi rampin lopussa 2,49 -> 2,92. Kohina kuten tapaus 10. Yksi isku = 0,2 bar.
    # Malli EI toista f:n ylitystä (HEAD: rampin loppu ka -0,30 / max -0,10, kohinaton pidon 1. s +0,12; kohinan 1. s huiput
    # +0,26 ovat samaa luokkaa kuin tallennetulla tiedolla +0,21), joten tapaus on regressiovartija eikä kaatunut HEADissa.
    # Syy (25.11.2026): f:n 2,49 -> 2,92 osuu kahteen myohastyneeseen iskuun (EU-rivit 2792 late=1 -> 2921 late=3, duty
    # 0,02-0,00), eli rele jai paalle tauon yli vanhalla firmwarella (EU_START ilman vv=, ennen vuoronvarausta ja c1x:aa).
    # Ilman niita f:n p5 paattyi rampin lopussa 2,49:aan (+0,0); samoin e:n +0,17 (late 0 -> 2). Nykyfirmwaressa late 0
    # (c1x 20.10.2026) ja malli ajaa late=0, joten f:n huippuun sovitettu malli (kaasujousto 1,8, ESIU-F 24.11.2026) toisti
    # artefaktin vaaralla mekanismilla (jalkinousu 0,69 vs. laite 0,00). Tapaus pysyy vanhoilla arvoilla.
    over10b, devs10b = [], []
    for seed in range(400, 408):
        bd10b = BrewData(hold_s=6.0, phi_us=(3100.0 * seed) % 20000, delta=0.12, tau=9.0, fill_us=1000000,
                         noise=0.02, cyc_sd=0.25)
        out10b = run(bd10b, stall_p=0.008, seed=seed)
        open('/tmp/esiuutto_smoke_10b_%d.log' % seed, 'w').write(out10b)
        hold10b = num(out10b, 'EU_HOLD', 't_ms')
        cut10b = num(out10b, 'EU_CUT', 't_ms')
        p10b = [(int(l.split()[1]), float(re.search(r'p5=(\S+)', l).group(1))) for l in out10b.splitlines() if l.startswith('EU ')]
        over10b.append(max(v for t, v in p10b if cut10b <= t < hold10b) - 2.5)
        h10b = [v for t, v in p10b if hold10b + 2000 <= t < hold10b + 6000]
        devs10b.append(sum(h10b) / len(h10b) - 2.5 if h10b else 9.0)
    stat(check, '10b 1. ajo ilman tietoa, kiinni + kohina: rampin lopun p5-ylitys (katkaisusta pitoon) ≤ 0,2', over10b, 0.2, share=NOISE_SHARE)
    stat(check, '10b 1. ajo ilman tietoa, kiinni + kohina: pidon 2 s jälkeen p5 ka 2,5 ± 0,1', devs10b, 0.1, lo=-0.1, share=NOISE_SHARE)

    # 11 nopea nousu ilman tayttoa (EXPRESSO-ESIUUTTO-ALKU, laite 26.9. o-q: kuristin lahes kiinni, jarjestelma taynna,
    # nousu 11,5 bar/s, iskun vaikutus ~100 ms viiveella). Huuhtelusaanto p5 >= 1/2 tavoite myohastytti katkaisun 1,3-1,6
    # bariin -> huippu 3,4-4,3. Kohinaton malli: vanha koodi katkaisu 1,46 / over 1,07, uusi 1,05 / 0,61.
    bd11 = BrewData(hold_s=6.0, phi_us=(3100.0 * 510) % 20000, delta=0.25, tau=4.0, lag_us=100000, fill_us=0,
                    noise=0.0)
    out11 = run(bd11, seed=510)
    open('/tmp/esiuutto_smoke_11.log', 'w').write(out11)
    check('11 nopea nousu: katkaisu ennen puolta tavoitetta ja yliampuma ≤ 0,8 bar',
          num(out11, 'EU_CUT', 'p') < 1.25 and num(out11, 'EU_END', 'over') <= 0.8,
          'katkaisu %s, over %s' % (field(out11, 'EU_CUT', 'p'), field(out11, 'EU_END', 'over')))

    # 12 avoin kuristin (EXPRESSO-ESIUUTTO-AVOIN, laite 26.9. l-n: tarve 0,64-0,69, tau_obs 0,35-0,92 s): iskukoko 0,128,
    # tau 0,6 s, taytto 3 s, kohina kuten laitteella. ff EU_TAU_S:lla 0,20 -> pidon 2 ensimmaista s p5 2,33 (laite 2,28-2,37),
    # edellisen tau:lla 0,64 -> 2,49. 1. ajo ff 0,09: integraali rajattiin 0,45:een, joten pito jai 2,27:aan koko ajaksi.
    def run12(seed, carry):
        bd12 = BrewData(hold_s=6.0, phi_us=(3100.0 * seed) % 20000, delta=0.128, tau=0.6, fill_us=3000000,
                        noise=0.02, cyc_sd=0.28)
        if carry: bd12.learned_ff_pre, bd12.eu_g_pre, bd12.eu_coast_s, bd12.eu_tau_pre = carry
        out12 = run(bd12, stall_p=0.008, seed=seed)
        hold12 = num(out12, 'EU_HOLD', 't_ms')
        p5 = [(int(l.split()[1]) - hold12, float(re.search(r'p5=(\S+)', l).group(1))) for l in out12.splitlines()
              if l.startswith('EU ') and int(l.split()[1]) >= hold12]
        h02 = [v for t, v in p5 if t < 2000]
        h26 = [v for t, v in p5 if 2000 <= t < 6000]
        return (sum(h02) / len(h02) if h02 else 0.0, sum(h26) / len(h26) if h26 else 0.0), \
            (bd12.learned_ff_pre, bd12.eu_g_pre, bd12.eu_coast_s, bd12.eu_tau_pre)
    firsts, seconds = [], []
    for seed in (120, 121, 122, 123):
        h1, c = run12(seed, None)
        h2, _ = run12(seed + 50, c)
        firsts.append(h1[1]); seconds.append(h2[0])
    check('12 avoin 1. ajo: pito 2-6 s p5 ≥ 2,42 (integraali ei rajaa tarvetta)', min(firsts) >= 2.42,
          '%s' % ['%.2f' % v for v in firsts])
    check('12 avoin, edellisen tieto: pidon 0-2 s p5 ka ≥ 2,42', sum(seconds) / len(seconds) >= 2.42,
          'ka %.3f, %s' % (sum(seconds) / len(seconds), ['%.2f' % v for v in seconds]))

    # 13 uuttoasento (EXPRESSO-ESIUUTTO-UUTTOASENTO, laite af/ag 26.9.2026: kuristin lahella uuttoa, G 13-18, pidon tarve
    # 0,14-0,19). Kahden osan malli (hidas 0,25 / 0,8 s, nopea 0,6 / 0,08 s, viive 20 ms) sovitettiin af:hen vanhalla
    # saatimella: g 18,6, pidon sd 0,59, 300 ms jakso (p:n autokorrelaatio 3 x 100 ms 0,54, laite 0,62), iskuosuus 0,20.
    # Ketju: 1. ajo ae:n opituilla arvoilla (hidas tila ennen kaantoa, kuten af), 2. ajo edellisen tiedolla. Vanha saadin:
    # jakso 0,51-0,53, pidon p5 sd 0,48-0,49, opittu tarve 0,10-0,12 vs. iskuosuus 0,19 (u:n keskiarvo).
    def run13(seed, carry, cf):
        bd13 = BrewData(hold_s=6.0, phi_us=(3100.0 * seed) % 20000, delta=0.25, tau=0.8, delta_f=0.6, tau_f=0.08,
                        lag_us=20000, fill_us=600000, noise=0.02, cyc_sd=0.25)
        bd13.learned_ff_pre, bd13.eu_g_pre, bd13.eu_coast_s, bd13.eu_tau_pre = carry
        if cf is not None: bd13.eu_coast_fast_s = cf
        out13 = run(bd13, stall_p=0.008, seed=seed)
        open('/tmp/esiuutto_smoke_13_%d.log' % seed, 'w').write(out13)
        hold13 = num(out13, 'EU_HOLD', 't_ms')
        rows = [(int(l.split()[1]) - hold13, float(l.split()[2]), float(re.search(r'p5=(\S+)', l).group(1)),
                 int(re.search(r'rm=(\d+)', l).group(1))) for l in out13.splitlines() if l.startswith('EU ')]
        h = [r for r in rows if 500 <= r[0] < 5000]
        ps = [r[1] for r in h]
        m = sum(ps) / len(ps)
        # 300 ms rajasyklin voimakkuus: p:n autokovarianssi 3 x 100 ms viiveella. Normalisoitu autokorrelaatio mittasi
        # kohinaa, kun vuoronvarauksen korjaus puolitti pidon hajonnan (sd 0,37 -> 0,17, korrelaatio 3/8 yli 0,3:n);
        # kayttajan paatos 27.9.2026: raja = entisten rajojen tulo 0,3 x 0,45^2 (laite af 0,62 x 0,61^2 = 0,23)
        cov3 = sum((ps[i] - m) * (ps[i + 3] - m) for i in range(len(ps) - 3)) / (len(ps) - 3)
        p5 = [r[2] for r in h]
        m5 = sum(p5) / len(p5)
        h25 = [r[2] for r in rows if 2000 <= r[0] < 5000]
        # Iskuosuus poistolaskurista pidon 2 s:sta loppuun, sama ikkuna kuin oppimisessa (EU_LEARN_SKIP_MS)
        l2 = [r for r in rows if r[0] >= F.EU_LEARN_SKIP_MS]
        sfrac = 1 - (l2[-1][3] - l2[0][3]) / ((l2[-1][0] - l2[0][0]) / 20.0)
        return dict(cov3=cov3, sd5=math.sqrt(sum((x - m5) ** 2 for x in p5) / len(p5)), h25=sum(h25) / len(h25) - 2.5,
                    learn=bd13.learned_ff_pre - sfrac), \
            (bd13.learned_ff_pre, bd13.eu_g_pre, bd13.eu_coast_s, bd13.eu_tau_pre), getattr(bd13, 'eu_coast_fast_s', None)
    r13 = {1: [], 2: []}
    for seed in range(130, 138):
        carry, cf = (0.08, 7.73, 0.061, 4.55), None
        for r in (1, 2):
            res, carry, cf = run13(seed + 50 * (r - 1), carry, cf)
            r13[r].append(res)
    for r in (1, 2):
        rs = r13[r]
        stat(check, '13 uuttoasento ajo %d: ei 300 ms rajasykliä (p:n autokovarianssi 3 × 100 ms ≤ 0,3 × 0,45² bar²)' % r,
             [x['cov3'] for x in rs], 0.3 * 0.45 ** 2, share=NOISE_SHARE)
        stat(check, '13 uuttoasento ajo %d: pidon p5 sd ≤ 0,45 bar' % r, [x['sd5'] for x in rs], 0.45, share=NOISE_SHARE)
        stat(check, '13 uuttoasento ajo %d: pidon 2-5 s p5 ka 2,5 ± 0,1' % r, [x['h25'] for x in rs], 0.1, lo=-0.1)
        check('13 uuttoasento ajo %d: opittu tarve = iskuosuus (±0,03)' % r, all(abs(x['learn']) <= 0.03 for x in rs),
              'max |%.3f|' % max(abs(x['learn']) for x in rs))

    # 14 vuoronvaraus (EXPRESSO-ESIUUTTO-VUORONVARAUS, laite ah-am 26.9.2026): silmukka pysahtyi 13-28 ms 0,4-1,2 s valein,
    # ja kun rele oli paalla, tauko jai tekematta (late) ja pidon p5 nousi 3,2-3,6 bariin. Laite an (euv:0): syy on
    # automaattinen roskienkeruu. Uuttoasennon malli (tapaus 13), keruu (Gc) ja toisen tehtavan varaukset (0,8 % vuoroista,
    # 13-28 ms), 2 ajoa. vv=0: 8 siementa. vv=1: 48 siementa, koska piikki on suurin arvo kohinaisesta pidosta: 120 siemenella
    # ka +0,59, sd 0,14 ja noin 20 % yli +0,7, joten 8 siemenen otos ylitti 33 %:n rajan sattumalta 5/30 ryhmassa.
    # vv=0 (euv:0) on vanha: rele paalla vuoron ja keruun ajan. vv=1: vuoro ja keruu vain releen ollessa pois.
    def run14(seed, carry, cf, vv):
        bd14 = BrewData(hold_s=6.0, phi_us=(3100.0 * seed) % 20000, delta=0.25, tau=0.8, delta_f=0.6, tau_f=0.08,
                        lag_us=20000, fill_us=600000, noise=0.02, cyc_sd=0.25)
        bd14.learned_ff_pre, bd14.eu_g_pre, bd14.eu_coast_s, bd14.eu_tau_pre = carry
        if cf is not None: bd14.eu_coast_fast_s = cf
        bd14.eu_vv = vv
        GC.enable()
        IQ_CLOSE_US[0] = 9000
        out14 = run(bd14, stall_p=0.008, seed=seed, stall_ms=(13, 28))
        IQ_CLOSE_US[0] = 0
        auto = GC.auto
        GC.disable()
        open('/tmp/esiuutto_smoke_14_%d_vv%d.log' % (seed, vv), 'w').write(out14)
        r14_len[0] = max(r14_len[0], max(len(l) for l in out14.splitlines()))
        hold14 = num(out14, 'EU_HOLD', 't_ms')
        rows = [(int(l.split()[1]) - hold14, float(re.search(r'p5=(\S+)', l).group(1))) for l in out14.splitlines()
                if l.startswith('EU ')]
        h = [r[1] for r in rows if F.EU_OVER_MS <= r[0] < 5000]
        m = sum(h) / len(h)
        h25 = [r[1] for r in rows if 2000 <= r[0] < 5000]
        return dict(late=int(num(out14, 'EU_END', 'late')), peak=max(h) - 2.5, sd=math.sqrt(sum((x - m) ** 2 for x in h) / len(h)),
                    h25=sum(h25) / len(h25) - 2.5, auto=auto, gc=int(num(out14, 'EU_VV', 'gc_n'))), \
            (bd14.learned_ff_pre, bd14.eu_g_pre, bd14.eu_coast_s, bd14.eu_tau_pre), getattr(bd14, 'eu_coast_fast_s', None)
    r14 = {(vv, r): [] for vv in (0, 1) for r in (1, 2)}
    r14_len = [0]
    for vv in (0, 1):
        for seed in range(140, 188 if vv else 148):
            carry, cf = (0.08, 7.73, 0.061, 4.55), None
            for r in (1, 2):
                res, carry, cf = run14(seed + 50 * (r - 1), carry, cf, vv)
                r14[(vv, r)].append(res)
    for r in (1, 2):
        rs0, rs1 = r14[(0, r)], r14[(1, r)]
        pk0 = sum(x['peak'] for x in rs0) / len(rs0)
        check('14 vuoronvaraus ajo %d: vanha (vv=0) toistaa vian (late > 0, pidon piikki ka ≥ +0,7)' % r,
              all(x['late'] > 0 for x in rs0) and pk0 >= 0.7,
              'late %s, piikki ka %+.2f' % ([x['late'] for x in rs0], pk0))
        check('14 vuoronvaraus ajo %d: vv=1 ei myöhästyneitä taukoja eikä automaattista keruuta' % r,
              all(x['late'] == 0 and x['auto'] == 0 for x in rs1),
              'late %s, auto %s, hallittu %s' % (sum(x['late'] for x in rs1), sum(x['auto'] for x in rs1), sorted({x['gc'] for x in rs1})))
        stat(check, '14 vuoronvaraus ajo %d: vv=1 pidon piikki (p5 max 1 s:sta) ≤ +0,7 bar' % r, [x['peak'] for x in rs1],
             0.7, share=NOISE_SHARE)
        stat(check, '14 vuoronvaraus ajo %d: vv=1 pidon p5 sd ≤ 0,3 bar' % r, [x['sd'] for x in rs1], 0.3, share=NOISE_SHARE)
        stat(check, '14 vuoronvaraus ajo %d: vv=1 pidon 2-5 s p5 ka 2,5 ± 0,1' % r, [x['h25'] for x in rs1], 0.1, lo=-0.1)
    check('14 vuoronvaraus: rivit ≤ 255 merkkiä (USB-CDC:n jono)', r14_len[0] <= 255, '%d' % r14_len[0])

    # 15 rampin loppu (EXPRESSO-ESIUUTTO-RAMPIN-LOPPU, laite ao-as 27.9.2026: kylma, lahes kiinni oleva kuristin, tarve 0,05,
    # G katkaisussa 9-10, isku pidossa +0,35-0,45 bar). Jalkinousu vei paineen rampin ylle (huippu 2,55-2,93), paine putosi
    # rampille 2,0-2,3 bariin, ja rampin myotakytkenta + D antoivat 2-3 iskun ryopyn: ylitys 0,36-1,32, huippu jalkinousun
    # jalkeen +0,32-1,18, ao:n pito alkoi 3,45:ssa. Malli: kaasujousto (isku 0,45 bar 2,5 barissa, ~0,2 katkaisussa), vuoto
    # tau 2,5 s, viive 10 ms, taytto 0,3 s; satunnaishaku laitteen keskiarvoihin, vanha koodi: ylitys 0,53 / 0,65 (laite 0,69),
    # huippu jalkinousun jalkeen 0,49 / 0,58 (0,61), pito alkoi ka 2,72. 1. ajo ao-as:n opituilla arvoilla, 2. ajo edellisesta.
    def run15(seed, carry, cf):
        bd15 = BrewData(hold_s=6.0, phi_us=(3100.0 * seed) % 20000, delta=0.45, tau=2.5, lag_us=10000, fill_us=300000,
                        gas_bar=2.5, noise=0.02, cyc_sd=0.25)
        bd15.learned_ff_pre, bd15.eu_g_pre, bd15.eu_coast_s, bd15.eu_tau_pre = carry
        bd15.eu_coast_fast_s = cf
        out15 = run(bd15, stall_p=0.008, seed=seed)
        open('/tmp/esiuutto_smoke_15_%d.log' % seed, 'w').write(out15)
        cut15, hold15 = num(out15, 'EU_CUT', 't_ms'), num(out15, 'EU_HOLD', 't_ms')
        rows = [(int(l.split()[1]), float(re.search(r'p5=(\S+)', l).group(1))) for l in out15.splitlines() if l.startswith('EU ')]
        # Rampin lopun huippu: jalkinousun ikkunan (EU_COAST_MS) jalkeen pidon 1. sekunnin loppuun
        tail = [p for t, p in rows if cut15 + F.EU_COAST_MS <= t <= hold15 + F.EU_OVER_MS]
        wait = num(out15, 'EU_HOLD', 'wait_ms')
        return dict(over=num(out15, 'EU_END', 'over'), tail=(max(tail) if tail else 9.0) - 2.5, hold_p=num(out15, 'EU_HOLD', 'p'),
                    wait=0.0 if wait != wait else wait), \
            (bd15.learned_ff_pre, bd15.eu_g_pre, bd15.eu_coast_s, bd15.eu_tau_pre), bd15.eu_coast_fast_s
    r15 = {1: [], 2: []}
    for seed in range(150, 150 + N_PHASE):
        carry, cf = (0.05, 9.8, 0.401, 5.2), 0.14
        for r in (1, 2):
            res, carry, cf = run15(seed + 50 * (r - 1), carry, cf)
            r15[r].append(res)
    for r in (1, 2):
        rs = r15[r]
        # Menetelmaohje: yliampuma ei aloita laskuria. Varalla EU_HOLD_WAIT_MS (kuristin ilman vuotoa)
        check('15 rampin loppu ajo %d: pito alkaa tavoitteessa (p5 2,5 ± %s)' % (r, ('%.1f' % F.EU_HOLD_TOL_BAR).replace('.', ',')),
              all(abs(x['hold_p'] - 2.5) <= F.EU_HOLD_TOL_BAR + 1e-9 or x['wait'] >= F.EU_HOLD_WAIT_MS for x in rs),
              'p5 %.2f…%.2f' % (min(x['hold_p'] for x in rs), max(x['hold_p'] for x in rs)))
        stat(check, '15 rampin loppu ajo %d: yliampuma ≤ yksi isku (0,45 bar)' % r, [x['over'] for x in rs], 0.45,
             share=NOISE_SHARE)
        stat(check, '15 rampin loppu ajo %d: huippu jälkinousun jälkeen ≤ yksi isku (0,45 bar)' % r, [x['tail'] for x in rs],
             0.45, share=NOISE_SHARE)


def osa2(check):
    """Tapaukset 16-22: uutto 8 bar."""
    # ======================================================================================================================
    # 16-21 uutto 8 bar vaiheseurannalla (EXPRESSO-UUTTO-8BAR, TILAUS-K vaiheet 3-4, bim:1) ja vanha uuttosilmukka (bim:0).
    # Malli testit/uutto8_sovitus.py: jousto c0 + kaasu, vuoto ~ p^0,8 (M8). Tilat sovitettu laitteen ajoista: 25b (esiuutto-
    # 20260925-b: isku 2,5 barissa 0,238, tau25 0,77 s, tarve 8 barissa 0,69) ja 26b (esiuutto-20260926-b: 0,129 / 3,74 s /
    # 0,26). Vertailu mallin todellisesta paineesta (Plant.probe, 100 ms keskiarvo = p5 ilman mittauskohinaa), jotta
    # vanha ja uusi polku mitataan samalla mittarilla: pito alkaa uudella EB_HOLDista, vanhalla ensimmaisesta hetkesta,
    # jolloin paine >= tavoite - 0,1.
    t16, old_fail = {}, {'over': [], 'drop': [], 'm25': []}
    for st in ('25b', '26b'):
        s25, tau25 = STATES8[st]
        stroke = s25 / kappa8(8.0)
        for noisy in (False, True):
            seeds = range(160, 160 + N8_PHASE) if not noisy else range(260, 260 + N8_NOISE)
            for bim in (1, 0):
                rs = []
                for seed in seeds:
                    bd = brew_bd(st, seed, noisy)
                    txt, stamps = run_brew(bd, 16.0, bim=bim, seed=seed, stall_hz=5.0 if noisy else 0.0)
                    if seed == seeds[0]: open('/tmp/esiuutto_smoke_16_%s_%d_bim%d.log' % (st, noisy, bim), 'w').write(txt)
                    rs.append(brew_metrics(bd, txt, stamps, bim))
                t16[(st, noisy, bim)] = rs
            new, old = t16[(st, noisy, 1)], t16[(st, noisy, 0)]
            lab = '16 siirtymä %s %s' % (st, 'kohina' if noisy else 'kohinaton')
            sh = NOISE_SHARE if noisy else STAT_SHARE
            for key, name, hi, lo in (('over', 'vaiheen 3 ylitys < yksi 8 barin isku (%.2f bar)' % stroke, stroke, None),
                                      ('drop', 'ei pudotusta pidon 1. s:ssa (p ≥ tavoite − 0,5)', None, -0.5),
                                      ('m25', 'pidon 2–5 s keskiarvo 8 ± 0,15', 0.15, -0.15)):
                xs, xo = [m[key] for m in new], [m[key] for m in old]
                stat(check, '%s: %s' % (lab, name), xs, 99.0 if hi is None else hi, lo=lo, share=sh)
                print('     vanha (bim:0): ka %+.3f, min %+.3f, max %+.3f; pitoon uusi %.2f s, vanha %.2f s' % (
                    sum(xo) / len(xo), min(xo), max(xo), sum(m['t_hold'] for m in new) / len(new),
                    sum(m['t_hold'] for m in old) / len(old)))
            for k, hi, lo in (('over', stroke, None), ('drop', None, -0.5), ('m25', 0.15, -0.15)):
                if not stat_ok([m[k] for m in old], 99.0 if hi is None else hi, lo, sh): old_fail[k].append(lab[3:])

    # Tarkistus tunnistaa vian: vanha uuttosilmukka kaatuu ylitykseen (26b: isku 0,34 bar, vanha +0,74...+1,04).
    # Pudotuksessa (25b kohina, vanha ka -0,44...-0,57; c1-nollaus kierroksittain parantaa myos vanhaa polkua) ja pidon
    # keskiarvossa (ka -0,15...0) vanha polku on ~rajalla, joten niiden kaatumista ei vaadita (tulostetaan).
    check('16 vanha uuttosilmukka (bim:0) kaatuu tarkistukseen over', bool(old_fail['over']), ', '.join(old_fail['over']))
    print('     pudotus: vanha kaatuu tiloissa %s' % (', '.join(old_fail['drop']) or '-'))
    print('     pidon keskiarvo: vanha kaatuu tiloissa %s' % (', '.join(old_fail['m25']) or '-'))

    # 17 kuristimen kaanto kesken pidon (TILAUS-C): tarve 8 barissa 0,3 -> 0,6 -> 0,2 askeleena 4 ja 7 s uuton nousun
    # jalkeen (Plant.turns, sama hetki molemmille poluille). Paine palaa kaistalle 8 +- 0,3 ~1 s:ssa eika lukkiudu:
    # keskiarvo 1,5-3 s kaannosta 8 +- 0,15. Integraali ja ff sallivat tarpeen koko valilla 0...1.
    r17 = {1: [], 0: []}
    for bim in (1, 0):
        for seed in range(170, 170 + N8_NOISE):
            bd = brew_bd('kaanto', seed, True, turns=[(4000000, TURN8[0.6]), (7000000, TURN8[0.2])])
            txt, stamps = run_brew(bd, 19.0, bim=bim, seed=seed, stall_hz=5.0)
            if seed == 170: open('/tmp/esiuutto_smoke_17_bim%d.log' % bim, 'w').write(txt)
            pr = p100(bd.plant.probe)
            r17[bim].append([turn_metrics(pr, t) for t, _ in bd.plant.turn_at])
    old17 = []
    for i, name in ((0, '0,3 → 0,6'), (1, '0,6 → 0,2')):
        xs, xo = [r[i][0] for r in r17[1]], [r[i][0] for r in r17[0]]
        stat(check, '17 kuristimen kääntö %s: kaistalle 8 ± 0,3 ≤ 1,0 s' % name, xs, 1.0, share=NOISE_SHARE, fmt='%.2f')
        print('     vanha (bim:0): ka %.2f s, max %.2f s' % (sum(xo) / len(xo), max(xo)))
        check('17 kuristimen kääntö %s: vanha (bim:0) ei palaa kaistalle 1,0 s:ssa' % name,
              not stat_ok(xo, 1.0, None, NOISE_SHARE), 'ka %.2f s' % (sum(xo) / len(xo)))
        xs, xo = [r[i][1] for r in r17[1]], [r[i][1] for r in r17[0]]
        stat(check, '17 kuristimen kääntö %s: ei lukkiutumista (ka 1,5–3 s käännöstä 8 ± 0,15)' % name, xs, 0.15, lo=-0.15,
             share=NOISE_SHARE)
        print('     vanha (bim:0): ka %+.3f, min %+.3f, max %+.3f' % (sum(xo) / len(xo), min(xo), max(xo)))
        old17.append(not stat_ok(xo, 0.15, -0.15, NOISE_SHARE))
    check('17 kuristimen kääntö: vanha (bim:0) kaatuu lukkiutumistarkistukseen vähintään toisessa käännössä', any(old17),
          str(old17))

    # 18 kello (kayttajan valinta a 27.9.2026): lukossa (2,5 sd < EU_PHASE_OK_US) viimeistaan vaiheen 4 alussa, ja
    # vaiheessa 4 tauot ovat 10 ms. 26b:n esiuuton tarve 0,1 on pieni kuten laitteella ao-as: pidon vareily jaa AMP_MIN:n
    # alle, kello on vapaa vaiheessa 2 ja lukittuu vasta vaiheen 3 hitaista ikkunoista (EB_CLK_RATE). Ilman niita
    # (EB_CLK_RATE -inf: vaiheet 3-4 eivat opeta, kuten vanha learn=(phase == 2)) tarkistus kaatuu.
    def clock18(rate):
        # rate < 0: suljetaan myos nousun oppi (EB_CLK_NOUSU_SD_US) ja heikot ikkunat (HEIKKO_R_MIN), muuten kello lukittuu niista
        # EU_GAP10 = True: lukon menetys nakyy tauoissa vain, kun 10 ms tauot ovat kaytossa (oletuksena aina 20 ms)
        keep, keep_sd, keep_r, F.EB_CLK_RATE = F.EB_CLK_RATE, F.EB_CLK_NOUSU_SD_US, verkkokello.HEIKKO_R_MIN, rate
        keep_gap, F.EU_GAP10 = F.EU_GAP10, True
        if rate < 0: F.EB_CLK_NOUSU_SD_US, verkkokello.HEIKKO_R_MIN = None, 9.0
        rs = []
        try:
            for seed, noisy in [(x, False) for x in range(160, 160 + N8_PHASE)] + [(x, True) for x in range(260, 260 + N8_NOISE)]:
                bd = brew_bd('26b', seed, noisy)
                txt, stamps = run_brew(bd, 16.0, bim=1, seed=seed, stall_hz=5.0 if noisy else 0.0)
                rs.append(brew_metrics(bd, txt, stamps, 1))
        finally:
            F.EB_CLK_RATE, F.EB_CLK_NOUSU_SD_US, verkkokello.HEIKKO_R_MIN = keep, keep_sd, keep_r
            F.EU_GAP10 = keep_gap
        return rs
    for st in ('25b', '26b'):
        rs = [m for noisy in (False, True) for m in t16[(st, noisy, 1)]]
        check('18 kello %s: lukossa pidon alussa (2,5 sd < %d us)' % (st, F.EU_PHASE_OK_US),
              all(2.5 * m['sd_hold'] < F.EU_PHASE_OK_US for m in rs),
              'sd_us max %.0f, esiuuton lopussa max %.0f' % (max(m['sd_hold'] for m in rs), max(m['sd_pre'] for m in rs)))
        check('18 kello %s: vaiheen 4 tauot kaikki 20 ms (EU_GAP10 = False)' % st,
              all(m['sk10_4'] == 0 and m['sk20_4'] > 0 for m in rs),
              'sk10/sk20 %s' % ['%d/%d' % (m['sk10_4'], m['sk20_4']) for m in rs[-4:]])
    # Kohinattomassa 26b:ssa kello on esiuuton lopussa vapaa (sd ~9 ms): pidon alun lukko tulee vaiheen 3 hitaista
    # ikkunoista. Kohinaisissa se on lukossa jo vaiheessa 2, mutta ilman vaiheen 4 oppia tauot muuttuvat 20 ms:ksi.
    rs = clock18(-1e9)
    check('18 kello 26b ilman vaiheiden 3-4 oppia: kohinaton lukitsematta pidon alussa, kohinainen 20 ms tauot',
          not all(2.5 * m['sd_hold'] < F.EU_PHASE_OK_US for m in rs[:N8_PHASE]) and
          not all(m['sk10_4'] >= 0.8 * (m['sk10_4'] + m['sk20_4']) for m in rs[N8_PHASE:]),
          'sd_us %s, sk10/sk20 %s' % (['%.0f' % m['sd_hold'] for m in rs[:N8_PHASE]],
                                     ['%d/%d' % (m['sk10_4'], m['sk20_4']) for m in rs[N8_PHASE:]]))

    # 19 vuoronvaraus vaiheissa 3-4: roskienkeruu (Gc kuten tapaus 14), toisen tehtavan varaukset 13-28 ms 5/s ja kellon
    # ikkunan sulku 9 ms. vv=1: ei myohastyneita taukoja (late 0) releen ollessa paalla; vv=0 (euv:0): vahti laskee.
    r19 = {0: [], 1: []}
    for vv in (1, 0):
        for seed in range(190, 190 + N8_NOISE):
            bd = brew_bd('25b', seed, True)
            bd.eu_vv = vv
            txt, stamps = run_brew(bd, 16.0, bim=1, seed=seed, stall_hz=5.0, stall_ms=(13, 28), gc=True, iq_cost=9000)
            # Automaattiset keruut vain vaiheista 3-4 (siirtyman jalkeen): vaiheessa 1 rele on paalla joka tapauksessa
            tb = next(t for t, l in stamps if l.startswith('EU_END '))
            r19[vv].append((int(num(txt, 'EB_END', 'late')), sum(1 for t in bd.gc_auto_t if t >= tb),
                            int(num(txt, 'EB_VV', 'gc_n')), max(len(l) for l in txt.splitlines())))
    check('19 vuoronvaraus vaiheet 3-4 vv=1: late 0, ei automaattista keruuta vaiheissa 3-4',
          all(x[0] == 0 and x[1] == 0 for x in r19[1]),
          'late %s, auto %s, hallittu %s' % ([x[0] for x in r19[1]], [x[1] for x in r19[1]], [x[2] for x in r19[1]]))
    check('19 vuoronvaraus vaiheet 3-4 vv=0: vahti laskee myöhästymiset (late > 0)', all(x[0] > 0 for x in r19[0]),
          'late %s' % [x[0] for x in r19[0]])

    # 20 opitut uuttoarvot erillaan: uuton oppi ei muuta esiuuton arvoja (samat kuin samalla siemenella bim:0:lla, jossa
    # uuttoa ei opita), eb_* talteen, ja 2. ajo kayttaa 1. ajon uuttoarvoja (EB_START). settings.txt: eb_*-avaimet
    # tallentuvat ja latautuvat; vanha tiedosto ilman avaimia -> oletukset.
    pre_keys = ('learned_ff_pre', 'eu_g_pre', 'eu_tau_pre', 'eu_coast_s', 'eu_coast_fast_s')
    vals = {}
    for bim in (1, 0):
        bd = brew_bd('25b', 200, False)
        txt, stamps = run_brew(bd, 16.0, bim=bim, seed=200)
        vals[bim] = (bd, txt, [getattr(bd, k) for k in pre_keys], stamps)
    bd1, txt1, pre1, stamps1 = vals[1]
    check('20 uuton oppi ei muuta esiuuton arvoja (= bim:0 samalla siemenellä)', pre1 == vals[0][2],
          'bim:1 %s, bim:0 %s' % (['%.3f' % v for v in pre1], ['%.3f' % v for v in vals[0][2]]))
    eu_same = [l for l in txt1.splitlines() if l.startswith('EU_END ')] == \
              [l for l in vals[0][1].splitlines() if l.startswith('EU_END ')]
    check('20 esiuuton EU_END sama bim:1 ja bim:0', eu_same)
    eb = {k: getattr(bd1, k, 0.0) for k in ('eb_ff', 'eb_x', 'eb_g', 'eb_tau', 'eb_coast_s')}
    check('20 uuttoarvot opittu (eb_ff, eb_x, eb_g, eb_tau > 0)', all(eb[k] > 0 for k in ('eb_ff', 'eb_x', 'eb_g', 'eb_tau')),
          ' '.join('%s=%.3f' % kv for kv in eb.items()))
    bd1.plant.p, bd1.plant.pending = 0.0, []    # ajojen valissa paine purkautuu (kuten tapaus 2)
    txt2, _ = run_brew(bd1, 16.0, bim=1, seed=201)
    ex = lambda k: float(field(txt2, 'EB_START', k))
    ok2 = abs(ex('x') - eb['eb_x']) < 0.006 and abs(ex('coast_s') - eb['eb_coast_s']) < 0.0006 and \
        abs(ex('g') - eb['eb_g']) < 0.006 and abs(ex('tau') - eb['eb_tau']) < 0.006 and \
        abs(ex('ff') - min(1.0, max(0.05, float(field(txt2, 'EB_START', 'ff_pre')) * eb['eb_x']))) < 0.006
    check('20 2. ajo käyttää 1. ajon uuttoarvoja (EB_START x, coast_s, g, tau; ff = esiuuton tarve × x)', ok2,
          [l for l in txt2.splitlines() if l.startswith('EB_START')][0][:160])
    # V-5133 (laite, shot 25 31.12.2026): kahva alkoi vuotaa vasta nousun lopussa, joten pidon tarve ei kuvannut suoraa ja
    # G 249 / tau 0,05 opittiin. Mahdoton G ei korvaa edellista, mutta uuton tarve opitaan yha
    bdv = brew_bd('tiivis', 201, True, turns=[(600000, tau_for_need8(0.27, 0.8))])
    bdv.eb_g, bdv.eb_tau, bdv.eb_x = 30.32, 0.88, 2.0
    txtv, _ = run_brew(bdv, 16.0, bim=1, seed=201)
    check('20 vuoto alkaa nousun lopussa: G ja tau jäävät edelliseen, tarve opitaan', (bdv.eb_g, bdv.eb_tau) == (30.32, 0.88) and
          bdv.eb_ff > 0.5 and 'EB_HOLD ' in txtv, 'g=%.2f tau=%.2f ff=%.2f' % (bdv.eb_g, bdv.eb_tau, bdv.eb_ff))
    # Suora 4 bar/s, 20 jaksoa, p ka. 5,5 bar, iskuosuus 0,16: tarve 0,72 (lopun oppi), 0,25 (pidon alku) ja 0,13 (kelpaa)
    gs = [F._eb_ramp_g(9.0 / u, 20, 3.2, 110.0, 1.6, 400000)[0] for u in (0.72, 0.25, 0.13)]
    check('20 _eb_ramp_g hylkää mahdottoman G:n', gs[0] == gs[1] == 0.0 and 17.0 < gs[2] < F.EB_G_MAX, '%s' % gs)
    # V-5137 (laite, painekahva 31.12.2026): kahva täyttyi nousussa, G 4,71 / tau 5,33 opittiin ja pito heilui
    low = F._eb_ramp_g(9.0 / 0.36, 20, 18.0, 110.0, 1.6, 400000)
    check('20 _eb_ramp_g hylkää liian pienen G:n', low == (0.0, 0.0), '%s' % (low,))
    STATES8['kahva'] = (0.27, tau_for_need8(0.27, 0.36))
    top = []
    for s in range(300, 304):
        bdk = brew_bd('kahva', s, True)
        bdk.temperature_sensor, bdk.eu_c1x = C1Exec(), 1
        bdk.eb_g, bdk.eb_tau = 4.71, 5.33
        txtk, _ = run_brew(bdk, 14.0, bim=1, seed=s)
        top.append((num(txtk, 'EB_END', 'max'), num(txtk, 'EB_END', 'hold_sd'), bdk.eb_g))
    check('20 tallennettu liian pieni G ei heiluta pitoa (max < 9,5, sd < 0,35) ja oppi korjaa sen',
          all(m < 9.5 and sd < 0.35 and g >= F.EB_G_MIN for m, sd, g in top), '%s' % top)

    # Kulman sade lokissa: brt = asetus, rad = kaytetty sade, arc = kaaren korkeus (lyhyt nousu rajaa: _eb_arc)
    rad, arc = F._eb_arc(bd1.get_brew_round_time(), ex('target') - 2.5, F.EB_RAMP_BAR_PER_S)
    check('20 EB_START kertoo kulman säteen (brt, rad, arc)', abs(ex('brt') - bd1.get_brew_round_time()) < 0.006 and
          abs(ex('rad') - rad) < 0.006 and abs(ex('arc') - arc) < 0.006,
          'brt=%.2f rad=%.2f arc=%.2f' % (ex('brt'), ex('rad'), ex('arc')))
    txt2b, _ = run_brew(brew_bd('25b', 201, False), 16.0, bim=1, seed=201)
    check('20 ilman edellistä uuttoa x = (8 / 2,5)^%.1f' % F.EB_LEAK_N,
          abs(float(field(txt2b, 'EB_START', 'x')) - (8.0 / 2.5) ** F.EB_LEAK_N) < 0.006, field(txt2b, 'EB_START', 'x'))
    check('20 settings.txt: eb_* tallentuu ja latautuu, vanha tiedosto -> oletukset', settings_roundtrip(), '')

    # 21 bim:0 ajaa vanhan uuttosilmukan (TS-rivit, ei EB-riveja, TS_END kerran), ja uuden polun siirtymarivit tulostuvat
    # jonosta enintaan yksi jaksoa kohden (EU_END, EU_END2, EU_VV, EB_START >= 15 ms valein), rivit <= 255 merkkia.
    txt0 = vals[0][1]
    check('21 bim:0: vanha uuttosilmukka (TS-rivejä, ei EB-rivejä, TS_END kerran)',
          sum(1 for l in txt0.splitlines() if l.startswith('TS ')) > 50 and 'EB_' not in txt0 and txt0.count('TS_END') == 1,
          'TS %d, EB %d' % (sum(1 for l in txt0.splitlines() if l.startswith('TS ')), txt0.count('EB_')))
    check('21 bim:1: TS_END kerran, ei TS-rivejä', txt1.count('TS_END') == 1 and '\nTS ' not in txt1, field(txt1, 'TS_END', 'loops'))
    at = [t for t, l in stamps1 if l.startswith(('EU_END ', 'EU_END2', 'EU_VV', 'EB_START'))]
    check('21 siirtymän loppurivit jonosta ≥ 15 ms välein', len(at) == 4 and all(b - a >= 15000 for a, b in zip(at, at[1:])),
          'välit ms %s' % [round((b - a) / 1000) for a, b in zip(at, at[1:])])
    ml = max(m['maxline'] for rs in t16.values() for m in rs)
    check('21 rivit ≤ 255 merkkiä (USB-CDC:n jono)', max(ml, max(x[3] for x in r19[1])) <= 255, '%d' % ml)

    # 22 kattilan lukeman ika lammittimen jokaisessa paallekytkennassa (EXPRESSO-TEMPSTALE-JA-OLETUS): toinen ydin
    # (C1Model) pitaa sen alle 1 s:n bim:1:lla ja bim:0:lla, ja run_shot palauttaa anturin ytimelle 0 (c1_off).
    # Ilman ytimen 1 lukua bim:1 toistaa 28.9.2026:n vian: vaiheissa 3-4 ei lueta, ika ylittaa rele-vahdin rajan.
    import relayguard
    for bim in (1, 0):
        bd = brew_bd('25b', 220, False)
        run_brew(bd, 16.0, bim=bim, seed=220)
        ages, ts = bd.heat_age, bd.temperature_sensor
        check('22 bim:%d: lämmitin päällä vain tuoreella lukemalla (ikä ≤ 1 s)' % bim,
              len(ages) > 10 and None not in ages and max(ages) <= 1000,
              'n %d, max %s ms' % (len(ages), max(ages) if ages and None not in ages else ages[:3]))
        check('22 bim:%d: c1_on kerran, c1_off lopussa' % bim, ts.n_on == 1 and not ts.c1_active(),
              'n_on %d, active %s' % (ts.n_on, ts.c1_active()))

    class NoC1(C1Model):
        def c1_on(self): return False
    bd = brew_bd('25b', 220, False)
    bd.temperature_sensor, bd.boiler_temperature_ms = NoC1(), 0    # paasilmukka luki juuri ennen uuttoa
    run_brew(bd, 16.0, bim=1, seed=220)
    ages = [a for a in bd.heat_age if a is not None]
    check('22 ilman ytimen 1 lukua bim:1 toistaa vian (ikä > %d ms)' % relayguard.HEATER_TEMP_STALE_MS,
          ages and max(ages) > relayguard.HEATER_TEMP_STALE_MS, 'max %s ms' % (max(ages) if ages else None))


def osa3(check):
    """Tapaus 23: esiuutto ytimen 1 jaksoilla."""
    # 23 ytimen 1 jaksot (c1x:1, EXPRESSO-C1-JAKSOT vaihe 3, TILAUS-O): sama silmukka, mutta naytteet ytimen 1 renkaasta ja
    # rele ytimen 1 jonosta (C1Exec virtuaaliajassa: ydin 1 jatkaa ytimen 0 keruun ja vuoron varauksen ajan). Vaatimukset
    # (paketit/C1-JAKSOT.md, Testit): miss = 0, late = 0, nayte joka jaksossa, hold_sd <= vanha polku + siemenhajonta;
    # nalka, vahti ja ytimen 1 kuolema kaantavat pumpun pois.
    def c1x_bd(**kw):
        b = BrewData(**kw)
        b.temperature_sensor, b.eu_c1x = C1Exec(), 1
        return b

    bd = c1x_bd(phi_us=7300.0)
    out = run(bd)
    open('/tmp/esiuutto_smoke_23.log', 'w').write(out)
    v = c1x_vals(out)
    check('23 c1x: ajo loppuun ytimen 1 jaksoilla', field(out, 'EU_START', 'c1x') == '1' and
          field(out, 'EU_END', 'reason') == 'done' and bool(v), '%s %s' % (field(out, 'EU_END', 'reason'), v))
    pos = [out.find(k) for k in ('EU_START', 'EU_CUT', 'EU_COAST', 'EU_HOLD', 'EU_END')]
    check('23 c1x: vaiheet järjestyksessä', all(0 <= a < b for a, b in zip(pos, pos[1:])), str(pos))
    check('23 c1x: pumppu pois lopussa, CX_OK 0', bd.pump.v == 0 and bd.temperature_sensor.cx_ok[0] == 0)
    check('23 c1x: yliampuma ≤ 0,2, pito 2,5 ± 0,05, hajonta < 0,1',
          num(out, 'EU_END', 'over') <= 0.2 and abs(num(out, 'EU_END', 'hold_mean') - 2.5) <= 0.05 and
          num(out, 'EU_END', 'hold_sd') < 0.1, ' '.join('%s=%s' % (k, field(out, 'EU_END', k)) for k in ('over', 'hold_mean', 'hold_sd')))
    sk10, sk20 = int(num(out, 'EU_END', 'sk10')), int(num(out, 'EU_END', 'sk20'))
    check('23 c1x: tauot kaikki 20 ms (EU_GAP10 = False)', sk10 == 0 and sk20 > 0, 'sk10=%d sk20=%d' % (sk10, sk20))
    check('23 c1x: late = 0, miss = 0, nälkä 0, ylivuoto 0',
          field(out, 'EU_END', 'late') == '0' and field(out, 'EU_END', 'miss') == '0' and v.get('starve') == '0'
          and v.get('ovf') == '0' and v.get('late') == '0', str(v))
    check('23 c1x: näytteitä joka jaksossa (cyc_min ≥ 10)', int(v.get('cyc_min', 0)) >= 10, v.get('cyc_min'))
    fw = int(num(out, 'EU_END', 'strokes'))
    check('23 c1x: laitteen iskut = mallin iskut (±2)', abs(bd.plant.strokes - fw) <= 2,
          'laite %d, malli %d' % (fw, bd.plant.strokes))
    offs = bd.plant.pause_offs[5:]
    check('23 c1x: tauon alku passiivisen puolijakson keskellä (±2 ms)', offs and
          abs(sum(offs) / len(offs) - HALF_US / 2) < 2000, 'keskim. %.0f us' % (sum(offs) / len(offs) if offs else -1))
    check('23 c1x: kello seuraa verkkoa', abs(num(out, 'EU_END', 'hz') - F_MAINS) < 0.02, field(out, 'EU_END', 'hz'))

    # Pysahdykset kuten tapaus 3 (vv=1) ja keruu + varaukset kuten tapaus 14/19: ydin 1 kaantaa ajallaan
    bd = c1x_bd(phi_us=2100.0)
    out = run(bd, stall_p=0.005, seed=3)
    t_lock = next((int(l.split()[1]) * 1000 for l in out.splitlines() if l.startswith('EU ')
                   and 2.5 * float(re.search(r'sd_us=(\S+)', l).group(1)) < F.EU_PHASE_OK_US), None)
    offs10 = [o for o, t, n in zip(bd.plant.pause_offs, bd.plant.pause_t, bd.plant.pause_lens)
              if n is not None and t_lock is not None and t >= t_lock]
    check('23 c1x pysähdykset: loppuun, late = 0, jokainen tauko passiivisella puolijaksolla',
          field(out, 'EU_END', 'reason') == 'done' and field(out, 'EU_END', 'late') == '0' and offs10 and
          not [o for o in offs10 if o >= HALF_US], 'reason=%s late=%s väärin %d/%d' % (
              field(out, 'EU_END', 'reason'), field(out, 'EU_END', 'late'), len([o for o in offs10 if o >= HALF_US]), len(offs10)))
    GC.enable()
    IQ_CLOSE_US[0] = 10500          # kellon ikkunan sulku 10-11 ms kuten laitteella (tapaus 14)
    try:
        r23 = []
        for seed in range(230, 234):
            bd = c1x_bd(hold_s=4.0, phi_us=(3100.0 * seed) % 20000, cyc_sd=0.25)
            out = run(bd, seed=seed, aio=Asyncio(stall_ms=(13, 28), stall_hz=5.0))
            v = c1x_vals(out)
            r23.append((field(out, 'EU_END', 'reason'), field(out, 'EU_END', 'late'), field(out, 'EU_END', 'miss'),
                        v.get('starve'), v.get('late'), GC.auto))
    finally:
        GC.disable()
        IQ_CLOSE_US[0] = 0
    check('23 c1x keruu + varaukset 13-28 ms 5/s + ikkunan sulku 10,5 ms: loppuun, late = miss = nälkä = 0',
          all(r[:5] == ('done', '0', '0', '0', '0') for r in r23), str(r23))

    # Pidon hajonta: c1x enintaan vanha polku + yhden siemenen hajonta (K1: +1 jakso viivetta), sovitettu kohinainen malli
    sd_old, sd_new = [], []
    for seed in range(240, 248):
        for path, xs in ((0, sd_old), (1, sd_new)):
            kw = dict(hold_s=6.0, phi_us=(3100.0 * seed) % 20000, delta=0.12, tau=9.0, fill_us=1000000, noise=0.02, cyc_sd=0.25)
            bd = c1x_bd(**kw) if path else BrewData(**kw)
            out = run(bd, stall_p=0.008, seed=seed)
            xs.append(num(out, 'EU_END', 'hold_sd'))
    m_old, m_new = sum(sd_old) / len(sd_old), sum(sd_new) / len(sd_new)
    s_old = math.sqrt(sum((a - m_old) ** 2 for a in sd_old) / (len(sd_old) - 1))
    check('23 c1x: hold_sd ≤ vanha + siemenhajonta [N=%d]' % len(sd_old), m_new <= m_old + s_old,
          'c1x %.3f, vanha %.3f ± %.3f' % (m_new, m_old, s_old))

    # Nalka: ydin 0 seisoo 90 ms nousussa (pumppu paalla, jono <= 40 ms + CX_STARVE_US 35 ms) -> ydin 1 kaantaa pumpun itse
    # pois viimeisen tapahtuman jalkeen, uutto paattyy virheeseen
    bd = c1x_bd(phi_us=7300.0)
    aio = HookAsyncio(0.1, lambda: setattr(U, 'us', U.us + 90000))
    out = run(bd, aio=aio)
    pl = bd.temperature_sensor.pin_log
    off_t = next((t for t, s in pl if s == 0 and t >= aio.t_fn), None) if aio.t_fn else None
    d_ms = None if off_t is None else (off_t - aio.t_fn) / 1000
    check('23 c1x nälkä: reason=starve, EU_STARVE, pumppu pois ytimen 1 nälästä (25-80 ms pysähdyksestä)',
          field(out, 'EU_END', 'reason') == 'starve' and 'EU_STARVE' in out and bd.pump.v == 0 and
          d_ms is not None and 25 <= d_ms <= 80 and pl[-1][1] == 0 and bd.temperature_sensor.cx[CL.CX_STARVE] >= 1,
          'reason=%s pois %s ms pysähdyksestä, viimeinen %s' % (field(out, 'EU_END', 'reason'), d_ms, pl[-1:]))

    # Vahti (K4): (a) ajoraja: allow joka jaksossa, kielto nollaa CX_OK:n; (b) poll laukaisee kesken pidon, myos kun
    # pinni on tauolla 0: CX_OK 0, eika ydin 1 kaanna enaa paalle
    import relayguard
    for case in ('runtime', 'poll'):
        bd = c1x_bd(phi_us=7300.0)
        bd.dev_safe = False
        g = relayguard.RelayGuard(bd, U)
        gr = relayguard.GuardedRelay(bd.pump, g, 'pump')
        bd.get_relays = lambda bd=bd, gr=gr: (gr, bd.solenoid, bd.heater)
        lim0 = relayguard.PUMP_RUN_MAX_MS
        if case == 'runtime':
            relayguard.PUMP_RUN_MAX_MS, aio = 2500, None
        else:
            aio = HookAsyncio(2.5, lambda bd=bd, g=g: (setattr(bd, 'dev_safe', True), g.poll()))
        try:
            out = run(bd, aio=aio)
        finally:
            relayguard.PUMP_RUN_MAX_MS = lim0
        pl = bd.temperature_sensor.pin_log
        tr = (g.trips[0][0] + 1) * 1000 if g.trips else None       # laukaisun ms (vahdin kirjaus), seuraavan ms:n alusta
        late_on = [t for t, s in pl if s == 1 and tr is not None and t > tr]
        check('23 c1x vahti %s: GUARD_TRIP, reason=guard, ei päällekytkentää laukaisun jälkeen, c1_ok irti' % case,
              'GUARD_TRIP pump reason=%s' % ('runtime' if case == 'runtime' else 'devsafe') in out and
              field(out, 'EU_END', 'reason') == 'guard' and not late_on and bd.pump.v == 0 and gr.c1_ok is None,
              'reason=%s on laukaisun jälkeen %s' % (field(out, 'EU_END', 'reason'), late_on[:3]))

    # Ydin 1 lakkaa (ei naytteita, pinni jaa paalle): ydin 0 lopettaa (c1dead) ja kaantaa pinnin pois
    bd = c1x_bd(phi_us=7300.0)
    bd.temperature_sensor.dead_at = 1.5e6
    out = run(bd)
    check('23 c1x ydin 1 lakkaa: reason=c1dead, pumppu pois', field(out, 'EU_END', 'reason') == 'c1dead' and bd.pump.v == 0,
          field(out, 'EU_END', 'reason'))

    # Ilman ytimen 1 toteuttajaa vanha polku
    bd = BrewData(phi_us=7300.0)
    bd.eu_c1x = 1
    out = run(bd)
    check('23 c1x ilman ydintä 1: EU_C1X fail, vanha polku loppuun', 'EU_C1X fail reason=noc1' in out and
          field(out, 'EU_START', 'c1x') == '0' and field(out, 'EU_END', 'reason') == 'done')


def osa4(check):
    """Tapaukset 24-25: uutto ytimen 1 jaksoilla."""
    # 24 uutto ytimen 1 jaksoilla (c1x:1 + bim:1, EXPRESSO-C1-JAKSOT vaihe 4, TILAUS-O): tapausten 16, 17, 19 ja 22 versiot.
    # Vaatimukset: miss = late = 0 ja nalka 0 koko ajossa; siirtyman ja pidon suureet tapauksen 16/17 rajoilla ja enintaan
    # vanhan polun (c1x:0, bim:1, tapaus 16/17) keskiarvo + siemenhajonta; lammittimen lukeman ika <= 1 s.
    def c1x_brew(bd):
        bd.temperature_sensor, bd.eu_c1x = C1Exec(), 1
        return bd

    def c1x_ok(txt):
        v = c1x_vals(txt.replace('EB_C1X', 'EU_C1X'))
        return (field(txt, 'EU_START', 'c1x') == '1' and field(txt, 'EU_END', 'late') == '0' and
                field(txt, 'EU_END', 'miss') == '0' and field(txt, 'EB_END', 'late') == '0' and
                field(txt, 'EB_END', 'miss') == '0' and v.get('starve') == '0' and v.get('late') == '0' and
                v.get('ovf') == '0'), v

    def mean_sd(xs):
        m = sum(xs) / len(xs)
        return m, (math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1)) if len(xs) > 1 else 0.0)

    for st in ('25b', '26b'):
        s25, tau25 = STATES8[st]
        stroke = s25 / kappa8(8.0)
        for noisy in (False, True):
            seeds = range(160, 160 + N8_PHASE) if not noisy else range(260, 260 + N24_NOISE)
            with multiprocessing.get_context('fork').Pool(min(8, os.cpu_count() or 1)) as pool:
                res = pool.map(brew24, [(st, seed, noisy, c1x) for c1x in (1, 0) for seed in seeds])
            rs, bad = [], []
            for seed, (txt, met) in zip(seeds, res):
                if seed == seeds[0]: open('/tmp/esiuutto_smoke_24_%s_%d.log' % (st, noisy), 'w').write(txt)
                ok, v = c1x_ok(txt)
                if not ok: bad.append((seed, field(txt, 'EB_END', 'late'), field(txt, 'EB_END', 'miss'), v.get('starve')))
                rs.append(met)
            lab = '24 c1x uutto %s %s' % (st, 'kohina' if noisy else 'kohinaton')
            sh = NOISE_SHARE if noisy else STAT_SHARE
            check('%s: late = miss = nälkä = 0 koko ajossa' % lab, not bad, str(bad))
            # Vertailutaso = vanha polku 10 ms tauoilla (hyvaksytty taso ennen EU_GAP10 = False): 20 ms tauko tarkentaa
            # vanhaa polkua (25b kohina 0,030 -> 0,010) mutta ei c1x:aa (0,035 -> 0,031), joten uusi vanha olisi tiukempi raja
            old = [met for _, met in res[len(seeds):]]
            for key, name, hi, lo in (('over', 'vaiheen 3 ylitys < yksi 8 barin isku (%.2f bar)' % stroke, stroke, None),
                                      ('drop', 'ei pudotusta pidon 1. s:ssa (p ≥ tavoite − 0,5)', None, -0.5),
                                      ('m25', 'pidon 2–5 s keskiarvo 8 ± 0,15', 0.15, -0.15)):
                stat(check, '%s: %s' % (lab, name), [m[key] for m in rs], 99.0 if hi is None else hi, lo=lo, share=sh)
            # Ylitys vain tulosteena (kayttajan paatos 20.10.2026): jakson lisaviive nostaa sita 0-0,03 bar (26b kohinaton
            # 0,146 vs 0,118 +- 0,025), raja yksi isku tarkistetaan yllä; laiteajo ratkaisee
            mn, _ = mean_sd([m['over'] for m in rs])
            mo, so = mean_sd([m['over'] for m in old])
            print('     ylitys: c1x %.3f, vanha (c1x:0) %.3f ± %.3f' % (mn, mo, so))
            mn, _ = mean_sd([abs(m['m25']) for m in rs])
            mo, so = mean_sd([abs(m['m25']) for m in old])
            check('%s: |pidon keskiarvo − 8| ≤ vanha polku + siemenhajonta' % lab, mn <= mo + so + 1e-9,
                  'c1x %.3f, vanha %.3f ± %.3f' % (mn, mo, so))

    # Jalkinousun oppi polusta riippumaton (EU_C1X_LAG_S): sama kohinaton ajo c1x:lla ja ilman -> eb_coast_s lahes sama
    co = {}
    for path in (0, 1):
        bd = brew_bd('25b', 160, False)
        if path: c1x_brew(bd)
        run_brew(bd, 16.0, bim=1, seed=160)
        co[path] = bd.eb_coast_s
    check('24 c1x: opittu jälkinousu (eb_coast_s) sama kuin vanhalla polulla (±0,015 s)', abs(co[1] - co[0]) <= 0.015,
          'c1x %.3f, vanha %.3f' % (co[1], co[0]))

    # Kulman sade (brt:, T65): kaari sivuaa nousua ja pitoa, joten pito alkaa sade x tan(kulma / 2) / 1,5 s suoran kulman jalkeen
    th = {}
    for rt in (1.0, 2.0, 6.0):
        bd = c1x_brew(brew_bd('25b', 160, False))
        bd.brew_round_time = rt
        txt, stamps = run_brew(bd, 24.0, bim=1, seed=160)
        th[rt] = brew_metrics(bd, txt, stamps, 1)
    tan_s = math.tan(math.atan(F.EB_RAMP_BAR_PER_S / F.EB_BARS_PER_S) / 2.0) / F.EB_BARS_PER_S
    check('24 kaari: pito alkaa säteen verran myöhemmin (±0,3 s)',
          all(abs(th[rt]['t_hold'] - th[1.0]['t_hold'] - (rt - 1.0) * tan_s) <= 0.3 for rt in (2.0, 6.0)),
          str([round(m['t_hold'], 2) for m in th.values()]))
    check('24 kaari: ylitys < 0,6 bar', all(m['over'] < 0.6 for m in th.values()), str([round(m['over'], 2) for m in th.values()]))
    for rad, base in ((1.0, 2.5), (2.0, 2.5), (6.0, 2.5), (6.0, 7.0)):
        pts = [F._eb_ramp(base, 4.0, 8.0, k / 1000.0, rad) for k in range(6000)]
        check('24 kaari %.0f bar alkaen %.1f: jatkuva, nopeus vain laskee, loppuu pitoon' % (rad, base),
              abs(pts[0][0] - base) < 1e-6 and pts[-1] == (8.0, 0.0) and
              all(0.0 <= q[0] - p[0] <= 0.00401 and q[1] <= p[1] + 1e-9 for p, q in zip(pts, pts[1:])))
    check('24 kaari: lyhyt nousu rajaa säteen', abs(F._eb_arc(6.0, 1.0, 4.0)[1] - 1.0) < 1e-6 and F._eb_arc(6.0, -1.0, 4.0)[0] == 1.0)

    # Iskuloki (IS-rivi, V-3601): pidon jokainen jakso rivilla, tila sama kuin pinnin toteutuneet kaannokset (pin_log)
    is_rec, is_f = [], F.Iskuajastin.isku_rivi
    off_rec, nx_f = [], F._c1x_next              # (aika, kohdan etaisyys reunasta): paatoskohdan siirto pidossa

    def is_spy(self, n, t_ms, p):
        r = is_f(self, n, t_ms, p)
        if r: is_rec.append((n, self.t, r))
        return r

    def nx_spy(utime, clock, s, off):
        off_rec.append((utime.ticks_us(), off))
        return nx_f(utime, clock, s, off)

    def pin_at(pl, t):
        on = 0
        for tp, s in pl:
            if tp > t: break
            on = s
        return on

    for noisy in (False, True):
        del is_rec[:], off_rec[:]
        bd = c1x_brew(brew_bd('25b', 160, noisy))
        F.Iskuajastin.isku_rivi, F._c1x_next = is_spy, nx_spy
        try:
            txt, stamps = run_brew(bd, 16.0, bim=1, seed=160, stall_hz=5.0 if noisy else 0.0)
        finally:
            F.Iskuajastin.isku_rivi, F._c1x_next = is_f, nx_f
        lab = '24 IS-rivi %s' % ('kohina' if noisy else 'kohinaton')
        rows = [l for l in txt.splitlines() if l.startswith('IS ')]
        pat = re.compile(r'IS \d+( [012],-?\d+,-?\d+,-?\d+,-?\d+){5} z=-?\d+$')
        check('%s: rivejä koko pidosta, muoto oikea, ≤ 255 merkkiä' % lab, len(rows) >= 50 and
              rows == [r for _, _, r in is_rec] and all(pat.match(l) and len(l) <= 255 for l in rows),
              '%d riviä, pisin %d' % (len(rows), max([len(l) for l in rows] or [0])))
        check('%s: eri jaksolla kuin EU-rivi' % lab, all(n % F.EU_LOG_SLOTS for n, _, _ in is_rec))
        dt = [b[1] - a[1] for a, b in zip(is_rec, is_rec[1:])]
        check('%s: rivit peräkkäin, jaksoja ei puutu' % lab, dt and all(abs(d - 100000) < 5000 for d in dt),
              '%s-%s us' % (min(dt or [0]), max(dt or [0])))
        pl, bad, cells = bd.temperature_sensor.pin_log, [], []
        for _, t, r in is_rec:
            for j, c in enumerate(r.split()[2:-1]):
                c = [int(x) for x in c.split(',')]
                te = t - (4 - j) * 20000
                got = 1 if pin_at(pl, te + 5000) else (2 if pin_at(pl, te + 15000) else 0)
                cells.append(c)
                if got != c[0]: bad.append((te, c[0], got))
        cnt = [sum(c[0] == k for c in cells) for k in (0, 1, 2)]
        check('%s: tila = pinnin toteutuneet käännökset' % lab, cells and not bad and cnt[1] and cnt[0] + cnt[2],
              'poisto %d, isku %d, 10 ms:n tauko %d, eri %d %s' % (cnt[0], cnt[1], cnt[2], len(bad), bad[:3]))
        rng = [(min(c[k] for c in cells), max(c[k] for c in cells)) for k in (1, 2, 3, 4)] if cells else []
        check('%s: etumatka > 0, myöhästymä ≤ CX_LATE_US, poikkeama alle puoli jaksoa, paine pidossa' % lab,
              rng and 0 < rng[0][0] and rng[0][1] < 100000 and rng[1][1] <= CL.CX_LATE_US and
              max(map(abs, rng[2])) < 10000 and 6000 < rng[3][0] and rng[3][1] < 10000, str(rng))
        # Paatoskohdan siirto (EB_HOLD_SHIFT_US): vain uuton pidossa, enintaan EU_SHIFT_STEP_US jaksoa kohti
        eu_t = [t for t, l in stamps if l.startswith('EU_END ')][0]
        pre = [o - F.EU_OFF_US for t, o in off_rec if t <= eu_t]
        sh = [o - F.EU_OFF_US for t, o in off_rec if t > eu_t]
        st = [b - a for a, b in zip(sh, sh[1:])]
        check('%s: päätöskohdan siirto esiuutossa 0' % lab, pre and not any(pre), '%d kohtaa' % len(pre))
        check('%s: siirto nousee pidossa ≤ EU_SHIFT_STEP_US jaksoa kohti tavoitteeseen ja pysyy' % lab,
              sh and sh[0] == 0 and sh[-1] == F.EB_HOLD_SHIFT_US and min(st) >= 0 and max(st) <= F.EU_SHIFT_STEP_US,
              'alku %d, loppu %d, askel %d-%d us' % (sh[0], sh[-1], min(st), max(st)) if st else 'ei kohtia')
        pk = [c[3] for c in cells][10:]
        check('%s: IS-rivin poik = siirto (±500 us)' % lab, pk and max(abs(x - F.EB_HOLD_SHIFT_US) for x in pk) <= 500,
              '%s-%s us, alku %s' % (min(pk or [0]), max(pk or [0]), [c[3] for c in cells][:8]))

    r24 = []
    for seed in range(170, 170 + N8_NOISE):
        bd = c1x_brew(brew_bd('kaanto', seed, True, turns=[(4000000, TURN8[0.6]), (7000000, TURN8[0.2])]))
        txt, stamps = run_brew(bd, 19.0, bim=1, seed=seed, stall_hz=5.0)
        pr = p100(bd.plant.probe)
        r24.append(([turn_metrics(pr, t) for t, _ in bd.plant.turn_at], c1x_ok(txt)[0]))
    check('24 c1x kuristimen kääntö: late = miss = nälkä = 0', all(r[1] for r in r24), str([r[1] for r in r24]))
    for i, name in ((0, '0,3 → 0,6'), (1, '0,6 → 0,2')):
        xs = [r[0][i][0] for r in r24]
        stat(check, '24 c1x kuristimen kääntö %s: kaistalle 8 ± 0,3 ≤ 1,0 s' % name, xs, 1.0, share=NOISE_SHARE, fmt='%.2f')
        stat(check, '24 c1x kuristimen kääntö %s: ei lukkiutumista (ka 1,5–3 s käännöstä 8 ± 0,15)' % name,
             [r[0][i][1] for r in r24], 0.15, lo=-0.15, share=NOISE_SHARE)

    r24g = []
    for seed in range(190, 190 + N8_NOISE):
        bd = c1x_brew(brew_bd('25b', seed, True))
        txt, stamps = run_brew(bd, 16.0, bim=1, seed=seed, stall_hz=5.0, stall_ms=(13, 28), gc=True, iq_cost=10500)
        ok, v = c1x_ok(txt)
        r24g.append((ok, int(field(txt, 'TS_END', 'max_loop_ms') or -1), v.get('lag_max_us')))
    check('24 c1x keruu + varaukset 13-28 ms 5/s + ikkunan sulku 10,5 ms: late = miss = nälkä = 0',
          all(r[0] for r in r24g), str(r24g))
    check('24 c1x TS_END max_loop_ms = ytimen 0 pisin käsittelyviive (< 30 ms)', all(0 <= r[1] < 30 for r in r24g),
          str([r[1] for r in r24g]))

    # Laitteen keko tayttyi 0,42-0,48 s:ssa (v4904-20261230-shot2): automaattinen keruu osui loppulahestymiseen, kun
    # c1x:n keruuvali oli nousussa 300 ms ja releen tila esti keruun koko lahestymisen (V-3601)
    r24h = []
    gc_en = GC.enable
    GC.enable = lambda: gc_en((0.42, 0.48), (31, 37))
    try:
        for st in ('25b', '26b'):
            for seed in range(190, 190 + N8_NOISE):
                bd = c1x_brew(brew_bd(st, seed, True))
                txt, stamps = run_brew(bd, 16.0, bim=1, seed=seed, stall_hz=5.0, stall_ms=(13, 28), gc=True, iq_cost=10500)
                t_end = next((t for t, l in stamps if l.startswith('EU_END ')), None)
                r24h.append((st, seed, c1x_ok(txt)[0], None if t_end is None else sum(t >= t_end for t in bd.gc_auto_t)))
    finally:
        GC.enable = gc_en
    check('24 c1x keko täynnä 0,42-0,48 s: ei automaattista keruuta vaiheissa 3-4, late = miss = nälkä = 0',
          all(r[2] and r[3] == 0 for r in r24h), str([r for r in r24h if not (r[2] and r[3] == 0)]))

    # Laitteella (v3601-20261230-20ec7fa-shot1) keruu ennen 10 ms:n tauon paluuta jatti ytimen 0 kirjoituksen myohaan:
    # lwr = lmax = 3,96 ms. Mallissa keruun jalkeinen naytteiden purku ja paatos maksavat (0,25 ms/nayte, 4 ms/kohta)
    r24i = []
    ij = F.Iskuajastin
    ij_s, ij_f = ij.sample, ij.fire

    def slow_sample(self, *a):
        U.us += 250
        return ij_s(self, *a)

    def slow_fire(self, *a):
        U.us += 4000
        return ij_f(self, *a)

    ij.sample, ij.fire = slow_sample, slow_fire
    GC.enable = lambda: gc_en((0.42, 0.48), (31, 37))
    try:
        for st in ('25b', '26b'):
            for seed in range(500, 503):
                bd = c1x_brew(brew_bd(st, seed, True))
                txt, stamps = run_brew(bd, 16.0, bim=1, seed=seed, stall_hz=5.0, stall_ms=(4, 12), gc=True, iq_cost=10500)
                ok, v = c1x_ok(txt)
                r24i.append((st, seed, ok, v.get('late'), len(bd.gc_auto_t)))
    finally:
        ij.sample, ij.fire = ij_s, ij_f
        GC.enable = gc_en
    check('24 c1x hidas ydin 0: keruu ei myöhästytä 10 ms tauon paluuta, late = miss = nälkä = 0',
          all(r[2] and r[4] == 0 for r in r24i), str([r for r in r24i if not (r[2] and r[4] == 0)]))

    bd = c1x_brew(brew_bd('25b', 220, False))
    txt, _ = run_brew(bd, 16.0, bim=1, seed=220)
    ages, ts = bd.heat_age, bd.temperature_sensor
    check('24 c1x: lämmitin päällä vain tuoreella lukemalla (ikä ≤ 1 s), toteuttaja pois lopussa, EB_C1X',
          len(ages) > 10 and None not in ages and max(ages) <= 1000 and not ts.run and C1X[0] is None and 'EB_C1X' in txt
          and bd.pump.v == 0, 'n %d, max %s ms' % (len(ages), max(ages) if ages and None not in ages else ages[:3]))

    # 25 uuton kayran alku (T81): sailion ilma siirtaa kayran alkua, ei muuta kayraa. Rajat mitattu 31.12.2026: ilmatta 0 ms,
    # ilman kanssa odotus = ilma + 199-399 ms, ero kayraan +0,42 / -1,32 bar, rms 0,62, suurin paine 8,46 bar.
    js = [(st, s, n, air) for st in ('25b', '26b') for s, n in ((160, False), (161, True), (162, True))
          for air in (0, 100000, 400000, 800000)]
    with multiprocessing.get_context('fork').Pool(min(8, os.cpu_count() or 1)) as pool: r25 = list(zip(js, pool.map(brew25, js)))
    bad = [(j, r) for j, r in r25 if not (r[0] <= 20 if not j[3] else 150 <= r[0] - j[3] / 1000 <= 450)]
    check('25 käyrän alku siirtyy ilman verran: 0 ms ilmatta, muuten ilma + 150-450 ms', not bad, str(bad))
    bad = [(j, r) for j, r in r25 if not (r[2] == 2.5 and r[1] >= r[2] - F.EB_START_BAR - 0.005)]
    check('25 käyrä alkaa esiuuton tavoitteesta, 1. isku enintään 0,2 bar sen alla', not bad, str(bad))
    bad = [(j, r) for j, r in r25 if not (r[3] <= 0.6 and r[4] >= -1.5 and r[5] <= 0.75 and r[6] <= 8.6)]
    check('25 paine seuraa käyrää: ero ≤ +0,6 / ≥ −1,5 bar, rms ≤ 0,75 bar, suurin ≤ 8,6 bar', not bad,
          str(bad) if bad else 'ero %+.2f / %+.2f, rms %.2f, max %.2f' % (
              max(r[3] for _, r in r25), min(r[4] for _, r in r25), max(r[5] for _, r in r25), max(r[6] for _, r in r25)))

    # 26 kahvan tarve kasvaa nousussa (V-5134): integraali kertyy nousussa ilman kaistaa
    js = [(s, g) for g in (15.0, 30.0, 60.0) for s in range(6)]
    with multiprocessing.get_context('fork').Pool(min(8, os.cpu_count() or 1)) as pool: r26 = list(zip(js, pool.map(brew26, js)))
    worst = 'ero %+.2f, rms %.2f, max %.2f' % (min(r[0] for _, r in r26), max(r[1] for _, r in r26), max(r[2] for _, r in r26))
    bad = [(j, r) for j, r in r26 if not (r[0] >= -1.5 and r[1] <= 0.75 and r[2] <= 8.8)]
    check('26 tarve kasvaa nousussa: ero ≥ −1,5 bar, rms ≤ 0,75 bar, suurin ≤ 8,8 bar', not bad, worst + (' ' + str(bad) if bad else ''))


OSAT = {'1': osa1, '2': osa2, '3': osa3, '4': osa4}


def aja_osa(nimi):
    failed = []

    def check(name, cond, extra=''):
        print('%s %s %s' % ('OK  ' if cond else 'FAIL', name, extra))
        if not cond: failed.append(name)

    OSAT[nimi](check)
    print('RESULT osa %s: %d failed' % (nimi, len(failed)))
    return len(failed)


def main(osat):
    """Ilman argumentteja kaikki osat rinnakkain omissa prosesseissaan, tulosteet osien jarjestyksessa; muuten nimetyt osat."""
    if osat:
        n = sum([aja_osa(o) for o in osat])
        return 1 if n else 0
    ps = {o: subprocess.Popen([sys.executable, os.path.abspath(__file__), o], stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True) for o in OSAT}
    with ThreadPoolExecutor(len(ps)) as ex:
        outs = dict(zip(ps, ex.map(lambda q: q.communicate()[0], ps.values())))
    for o in ps: print(outs[o], end='')
    # Kaatunut osa (poikkeus) ei tulosta RESULT-rivia: se lasketaan yhdeksi viaksi
    n = 0
    for o, q in ps.items():
        r = re.search(r'^RESULT osa %s: (\d+) failed$' % o, outs[o], re.M)
        n += int(r.group(1)) if r else 1
    print('RESULT: %d failed' % n)
    return 1 if n else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
