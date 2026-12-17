"""verkkokello.py — sisainen verkkojaksokello (brief VERKKOKELLO, paketit/VERKKOKELLO.md).

`Verkkokello` on `testit/verkkokello_sim.py`:n `KF3Clock`-luokan MicroPython-kaannos, lisattyna
I/Q-vaihemittaus paineesta. Holdout (`testit/verkkokello_holdout.py`) todentaa numeerisen
vastaavuuden ja rajaosumat; talla tiedostolla ei ole omaa hyvaksyntaa.

RP2040:n MicroPython-float on 32-bittinen eika mahdu absoluuttiseen ticks-arvoon (enintaan 2^30)
mikrosekunnin tarkkuudella. Siksi vaiheen viite `ref` pidetaan kokonaislukuna (ticks) ja pieni
jaljelle jaava osa `frac`:ssa liukulukuna; liukulukuun muunnetaan vain erotuksia, ja `frac`
normalisoidaan takaisin `ref`:iin joka paivityksen jalkeen (`_norm`), jotta se pysyy pienena.
"""

import math
import utime

N_WIN = 8
SIGMA1 = 1450
SIGMAW = 500
Q_D = 0.001
D0 = 0.04
T_START = 20000
T_MIN = 19950
T_MAX = 20050
LAG_US = 39000
LOCK_US = 1000
AMP_MIN = 0.1     # bar: heikompi vareily ei paivita kelloa (amplitudiportti)
# Transienttiportti (EXPRESSO-VERKKOKELLO-KORJAUS 23.9.2026): paineen uudelleennousussa tauon
# jalkeen vareilyn viive on 4-5 ms tavallista suurempi ~0,8 s ajan ja amplitudi 2-5-kertainen
# (vkello-20260923-a/b/d, 5 s tauko). Ikkuna, jonka amplitudi ylittaa GATE_RATIO x hyvaksyttyjen
# liukuvan keskiarvon, ei paivita kelloa. GATE_MAX perakkaisen hylkayksen jalkeen viite siirtyy
# nykyiseen amplitudiin (pysyva painetason muutos ei ole transientti); havaittu pisin 10 ikkunaa.
GATE_RATIO = 2.0
GATE_ALPHA = 0.2
GATE_MAX = 20
# Paineportti (EXPRESSO-VERKKOKELLO-LAITETESTI2 23.9.2026): tauon jalkeen paineen palautumisen hanta
# lapaisee amplitudiportin, ja sen vareilyn viive on 0,5-1,5 ms tasannetta lyhyempi (viive riippuu
# paineesta, TILAUS-G) -> kello lukittuna 1,4-1,7 ms vaarassa (vkello-20260923-e/g). Ikkuna, jonka
# keskipaine on yli P_GATE_BAR hyvaksyttyjen liukuvan keskiarvon alapuolella, ei paivita kelloa;
# replay e/g/h: lukittuja virheita > LOCK_US 0 (ilman 16/10/0). GATE_MAX:n jalkeen viite siirtyy
# (pysyva painetason muutos, esim. kuristimen kaanto).
P_GATE_BAR = 1.0
# Iskuoppi (K7 vaihe 2, TILAUS-B: vaihe paineesta): kuvion iskun rele-hetki t_on -> paineen nousun alku. Mitattu
# K7c viiveajo 2 (15.12.2026, 9 bar, solenoidi auki): mediaani RISE_LAG_US, hajonta R_ISKU_SD_US (n=400).
RISE_LAG_US = 18826
R_ISKU_SD_US = 1735
R_ISKU_GATE = 3     # |z| > 3 sd -> isku ei paivita kelloa (smoke 15.12.2026: muuten overpressure)
# Kalibrointiportti (V-3601, 17.12.2026): RISE_LAG_US on mitattu vain tavallisista iskuista 9 barissa. Gap-iskun
# (rele paalla jo ennen kohtaa) ja matalan paineen viive poikkeaa (09c37ee: gap-iskut 0,9-2,4 bar, z-harha +2,6 ms
# ajoi T:n 35 us/jakso yli). Isku paivittaa kelloa vain kalibroiduissa oloissa, kunnes viive(p) on mitattu.
P_ISKU_MIN_BAR = 7.0

_TAB_N = 256
# I/Q-taulukot kokonaislukuina (Q13): iq_add laskee vain pienilla kokonaisluvuilla, jotka eivat varaa keko-oliota
# (MicroPythonin liukuluvut ovat laatikoituja, 16 t/kpl; 1 kHz:n naytepolku varasi ~9 liukulukua/naytetta). Raaka-ADC (16 bit)
# * Q13 < 2^30 mahtuu pieneen kokonaislukuun; tulo siirretaan _IQ_SH bittia ennen summaamista (summa < 2^30 ~250 naytteelle).
_IQ_Q = 8192.0
_IQ_SH = 8
_IQ_RND = 1 << (_IQ_SH - 1)
_COS = [round(math.cos(2 * math.pi * i / _TAB_N) * _IQ_Q) for i in range(_TAB_N)]
_SIN = [round(math.sin(2 * math.pi * i / _TAB_N) * _IQ_Q) for i in range(_TAB_N)]


class Verkkokello:
    """Kolmitilainen Kalman-suodin (vaihe, jakso T, jakson muutos d) + I/Q-vaihemittaus."""

    def __init__(self, t0_us):
        self.ref, self.frac, self.T, self.d = t0_us, 0.0, float(T_START), 0.0
        self.P = [[1e8, 0.0, 0.0], [0.0, 45.0 ** 2, 0.0], [0.0, 0.0, D0 * D0]]
        self.traja = 0
        self.r = SIGMA1 * SIGMA1 / N_WIN + SIGMAW * SIGMAW
        self.q = Q_D * Q_D
        self.iq_n = 0
        self.iq_a, self.iq_b = 1.0, 0.0       # raaka-ADC -> bar (iq_cal)
        self.iq_Tq = self.iq_span = self.iq_si = self.iq_sq = self.iq_sc = self.iq_ss = self.iq_sum = 0
        self.last_amp, self.last_g = 0.0, -3
        self.amp_ref, self.gate_run, self.gated, self.rebased = None, 0, 0, 0
        self.p_ref, self.p_run, self.pgated = None, 0, 0

    def _m(self, t):
        return (utime.ticks_diff(t, self.ref) - self.frac) / self.T

    def _norm(self):
        df = round(self.frac)
        if df:
            self.ref = utime.ticks_add(self.ref, int(df)); self.frac -= df

    def _grow(self, m):
        # Viitekaava (testit): ajonaikainen update ja sd_us laskevat saman ilman listoja.
        P = self.P
        F = [[1.0, m, m * m / 2.0], [0.0, 1.0, m], [0.0, 0.0, 1.0]]
        a = abs(m)
        Q = [[a ** 5 / 20.0, a ** 4 / 8.0, a ** 3 / 6.0],
             [a ** 4 / 8.0, a ** 3 / 3.0, a * a / 2.0],
             [a ** 3 / 6.0, a * a / 2.0, a]]
        FP = [[sum(F[i][k] * P[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
        return [[sum(FP[i][k] * F[j][k] for k in range(3)) + self.q * Q[i][j] for j in range(3)]
                for i in range(3)]

    def edge(self, t):
        m = round(self._m(t))
        return utime.ticks_add(self.ref, round(self.frac + m * self.T + self.d * m * m / 2.0))

    def update(self, t_mid, z, r=None):
        """r: mittauksen varianssi (us^2); oletus self.r (IQ-ikkuna)."""
        m = round(self._m(t_mid))
        self.frac += m * self.T + self.d * m * m / 2.0
        self._norm()
        self.T += self.d * m
        # _grow(m) ja Kalman-paivitys ilman listoja (K7d starve 15.12.2026): iskuoppi kutsuu tata ~17/s, ja _grow:n
        # ~20 listaa + generaattorit per kutsu tayttivat keon -> automaattinen gc (45 ms) iq_closessa. P paivitetaan
        # paikallaan. Sama algebra kuin _grow:ssa (F = [[1,m,h],[0,1,m],[0,0,1]]); _grow jaa viitteeksi testeille.
        P0, P1, P2 = self.P
        h = m * m / 2.0
        a = abs(m)
        a2 = a * a; a3 = a2 * a; a4 = a3 * a
        q = self.q
        # FP = F P
        f00 = P0[0] + m * P1[0] + h * P2[0]; f01 = P0[1] + m * P1[1] + h * P2[1]; f02 = P0[2] + m * P1[2] + h * P2[2]
        f10 = P1[0] + m * P2[0]; f11 = P1[1] + m * P2[1]; f12 = P1[2] + m * P2[2]
        f20, f21, f22 = P2[0], P2[1], P2[2]
        # G = FP F^T + q Q
        g00 = f00 + m * f01 + h * f02 + q * (a4 * a / 20.0)
        g01 = f01 + m * f02 + q * (a4 / 8.0)
        g02 = f02 + q * (a3 / 6.0)
        g10 = f10 + m * f11 + h * f12 + q * (a4 / 8.0)
        g11 = f11 + m * f12 + q * (a3 / 3.0)
        g12 = f12 + q * (a2 / 2.0)
        g20 = f20 + m * f21 + h * f22 + q * (a3 / 6.0)
        g21 = f21 + m * f22 + q * (a2 / 2.0)
        g22 = f22 + q * a
        s = g00 + (self.r if r is None else r)
        k0 = g00 / s; k1 = g10 / s; k2 = g20 / s
        self.frac += k0 * z
        self._norm()
        self.T += k1 * z; self.d += k2 * z
        P0[0] = g00 - k0 * g00; P0[1] = g01 - k0 * g01; P0[2] = g02 - k0 * g02
        P1[0] = g10 - k1 * g00; P1[1] = g11 - k1 * g01; P1[2] = g12 - k1 * g02
        P2[0] = g20 - k2 * g00; P2[1] = g21 - k2 * g01; P2[2] = g22 - k2 * g02
        if not (T_MIN <= self.T <= T_MAX):
            # Rajalla ulospain tyontava muutos nollataan (VKELLO_TRAJA, kayttajan paatos 23.9.2026).
            self.traja += 1
            self.T = max(T_MIN, min(T_MAX, self.T))
            if (self.T >= T_MAX and self.d > 0) or (self.T <= T_MIN and self.d < 0):
                self.d = 0.0
            # Rajattu T ei ole mitattu arvo: palauta T:n epavarmuus alkuarvoon, jotta lukituksen jalkeiset
            # iskuopit voivat siirtaa T:n oikeaan jaksoon (V-3601: rajattu T jai P:n mukaan "varmaksi").
            P1[1] = 45.0 ** 2
            P0[1] = P1[0] = P1[2] = P2[1] = 0.0

    def sd_us(self, t):
        # _grow(m)[0][0] ilman 3x3-listoja (EXPRESSO-GC-UUTTO 20.10.2026): kutsutaan jopa 50 kertaa sekunnissa
        # uuton aikana, ja jokainen _grow varasi ~20 listaa. Sama laskujarjestys kuin _grow:ssa -> sama tulos.
        m = self._m(t)
        P = self.P
        h = m * m / 2.0
        a = abs(m)
        v = (P[0][0] + m * P[1][0] + h * P[2][0]) \
            + (P[0][1] + m * P[1][1] + h * P[2][1]) * m \
            + (P[0][2] + m * P[1][2] + h * P[2][2]) * h \
            + self.q * (a ** 5 / 20.0)
        return math.sqrt(v) if v > 0.0 else 0.0

    def locked(self, t, sd=None):
        """sd: saman hetken sd_us(t), jos kutsuja laski sen jo."""
        return 2.5 * (self.sd_us(t) if sd is None else sd) < LOCK_US

    def iq_cal(self, a, b):
        """Paine (bar) = a * raaka + b: iq_add saa raaka-ADC-arvon kokonaislukuna, skaalaus tehdaan kerran ikkunassa (iq_close)."""
        self.iq_a, self.iq_b = a, b

    def iq_start(self, t):
        self.iq_t0, self.iq_e, self.iq_T = t, self.edge(t), self.T
        self.iq_Tq = int(self.iq_T * 16 + 0.5)    # jakso 1/16 us:n yksikossa (kokonaisluku, vaihe ilman liukulukuja)
        span = N_WIN * self.iq_T                  # vakio ikkunalle: lasketaan kerran, ei iq_ready:ssa joka naytteella
        self.iq_span = int(span) + (1 if span > int(span) else 0)
        self.iq_si = self.iq_sq = self.iq_sc = self.iq_ss = self.iq_sum = 0
        self.iq_n = 0

    def iq_add(self, t, raw):
        # Ei liukulukuja eika cos/sin-kutsuja tassa (1 kHz:n silmukka, ei keko-allokointia): vaihe kokonaislukuna
        # taulukon indeksiksi (pyoristys lahimpaan), Q13-taulukot, summat kokonaislukuina.
        Tq = self.iq_Tq
        idx = ((((utime.ticks_diff(t, self.iq_e) << 12) + (Tq >> 1)) // Tq) & 255)
        c, s = _COS[idx], _SIN[idx]
        self.iq_si += (raw * c + _IQ_RND) >> _IQ_SH; self.iq_sq += (raw * s + _IQ_RND) >> _IQ_SH
        self.iq_sc += c; self.iq_ss += s
        self.iq_sum += raw; self.iq_n += 1

    def iq_mean(self):
        """Ikkunan keskipaine (bar); 0.0 jos ikkuna on tyhja."""
        return self.iq_a * (self.iq_sum / self.iq_n) + self.iq_b if self.iq_n else 0.0

    def iq_ready(self, t):
        return utime.ticks_diff(t, self.iq_t0) >= self.iq_span

    def iq_abort(self):
        self.iq_n = 0

    def gate(self, amp):
        """True = ikkuna saa paivittaa kellon (transienttiportti, ks. GATE_RATIO)."""
        if self.amp_ref is None:
            self.amp_ref = amp; return True
        if amp > GATE_RATIO * self.amp_ref:
            self.gate_run += 1; self.gated += 1
            if self.gate_run < GATE_MAX: return False
            self.amp_ref, self.gate_run = amp, 0; self.rebased += 1
            return True
        self.amp_ref += GATE_ALPHA * (amp - self.amp_ref); self.gate_run = 0
        return True

    def pgate(self, p):
        """True = ikkunan paine kelpaa (paineportti, ks. P_GATE_BAR). Kutsutaan vain, kun
        amplitudiportti on paastanyt ikkunan."""
        if self.p_ref is None:
            self.p_ref = p; return True
        if p < self.p_ref - P_GATE_BAR:
            self.p_run += 1; self.pgated += 1
            if self.p_run < GATE_MAX: return False
            self.p_ref, self.p_run = p, 0; self.rebased += 1
            return True
        self.p_ref += GATE_ALPHA * (p - self.p_ref); self.p_run = 0
        return True

    def gate_reset(self):
        """Porttien viitteet alusta (EXPRESSO-UUTTO-8BAR): esiuutosta uuttoon siirryttaessa paineen taso muuttuu
        pysyvasti 2,5 -> 8 bar ja vareilyn amplitudi sen mukana. Ilman nollausta amplitudiportti hylkaisi GATE_MAX
        ikkunaa (~3 s) ennen viitteen siirtoa, ja kello lukittuisi vasta pidossa."""
        self.amp_ref, self.gate_run, self.p_ref, self.p_run = None, 0, None, 0

    def accept(self, amp, p):
        """0 = ikkuna paivittaa kellon, 1 = amplitudiportti hylkasi, 2 = paineportti hylkasi."""
        if not self.gate(amp): return 1
        return 0 if self.pgate(p) else 2

    def isku(self, t_on, t_rise, p, gap=False):
        """Kuvion iskusta: z = (t_rise - RISE_LAG_US) - edge(t_on) modulo T (puoliaalto: yksi aktiivinen nollakohta
        jaksossa). Paineportti kuten IQ-ikkunalla (amplitudiportti ei: IQ-amp 9 barissa = kohina). Poikkeamaportti:
        |z| > R_ISKU_GATE sd ei paivita (nousun tunnistus vareilysta heiluttaisi kelloa). Palauttaa (z, g),
        g 0 = paivitti, 1 = poikkeamaportti hylkasi, 2 = paineportti hylkasi, 3 = kalibroinnin ulkopuolella
        (gap-isku tai p < P_ISKU_MIN_BAR; ei koske paineportin viitetta)."""
        z = utime.ticks_diff(utime.ticks_add(t_rise, -RISE_LAG_US), self.edge(t_on))
        z -= self.T * round(z / self.T)
        if gap or p < P_ISKU_MIN_BAR: return z, 3
        if not self.pgate(p): return z, 2
        if abs(z) > R_ISKU_GATE * R_ISKU_SD_US: return z, 1
        self.update(t_on, z, R_ISKU_SD_US * R_ISKU_SD_US)
        return z, 0

    def iq_close(self, t, learn=True):
        n = self.iq_n
        if n == 0: return None
        mr = self.iq_sum / n
        mean = self.iq_a * mr + self.iq_b
        k = self.iq_a / _IQ_Q
        sh = float(1 << _IQ_SH)
        I = k * (sh * self.iq_si - mr * self.iq_sc)
        Q = k * (sh * self.iq_sq - mr * self.iq_ss)
        amp = 2.0 * math.sqrt(I * I + Q * Q) / n
        self.iq_n = 0
        self.last_amp, self.last_g = amp, -2   # KURI-lokiin (K7 iskuvaje): -2 = alle AMP_MIN
        if amp < AMP_MIN: return None
        ang = math.atan2(Q, I)
        z = ang * self.iq_T / (2 * math.pi) - LAG_US
        z -= self.iq_T * round(z / self.iq_T)
        half = utime.ticks_diff(t, self.iq_t0) // 2
        t_mid = utime.ticks_add(self.iq_t0, half)
        if not learn:
            return (z, amp, mean, -1)   # vain lokiin (nousu, TILAUS-G): ei portteja, ei paivitysta
        g = self.accept(amp, mean)
        self.last_g = g
        if g == 0: self.update(t_mid, z)
        return (z, amp, mean, g)
