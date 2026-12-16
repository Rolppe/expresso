# Ulka EP5/EX5 (CEME E5, 230 V 50 Hz, 48 W): pumpattu vesimaara paineen funktiona.
#
# Lahde: CEME "Family pump E - high pressure", s. 2 taulukko Average Flow Rate, sarake E5 (malli EP5/EX5 s. 3):
# http://files.cemegroup.com/elettropompe/0/60/Scheda tecnica E high pressure.639070095522790454.pdf
# Pisteiden valilla suora, kuten valmistajan kaaviossa. Pumppu iskee kerran verkkojaksossa (diodi), joten
# jatkuvan kaynnin ml/isku = taulukon cc/min / 3000.
#
# PC_K_PULSED: talla laitteella pulssitettu pumppu (9-22 iskua/s) tuotti iskua kohden enemman kuin taulukko:
# 8,0 bar 0,118 g/isku (n=9) ja 9,0 bar 0,100 g/isku (n=4) pidon lopussa (uutot 20.10.-2.11.2026, kaukalon nousu /
# iskut). Koko uutosta EB_RAMP_DONE-rivista alkaen (V = iskujen stroke_ml(p) summa, k=1): paino ~ 1,165 x V + 1,5 g,
# loppupaino ~ 1,165 x V + 7,6 g. Mitattu vain 8-9 barissa.
# Syy pumppuyksilo (15.12.2026, w?): kuppi 289 g erillisella vaa'alla, keittimen vaa'alla 279,9-283,1 g, eli vaaka
# lukee 2-3 % alakanttiin eika selita 16,5 %:a. Kerroin on keittimen vaa'an grammoissa, koska sita kaytetaan
# kaukalon painon ennusteeseen (EB_PC w_est); todellinen pumpattu vesi ~1,19-1,20 x taulukko.
# Kerroin riippuu paineesta (K7h 16.12.2026, k-porras.py, K7-iskuvaje-havainto.md): 4-8 bar k 1,13-1,21,
# 1,4-2,4 bar 1,01-1,07 ja K0 0,5 bar 0,96-0,99. k_pulsed(p): PC_K_LOW kun p <= PC_K_P_LOW, PC_K_PULSED kun
# p >= PC_K_P_HIGH, valilla suora.
#
# PC_ML_TAB: iskun ml kertoimella k_pulsed(p) 0,1 barin valein 0-15 bar (151 arvoa), uuttosilmukkaan yksi haku iskua
# kohden (TILAUS-O: ei silmukkaa jakson sisalla).

from array import array

PC_BAR = (0.0, 2.0, 4.0, 6.0, 7.0, 8.0, 10.0, 12.0, 14.0, 15.0)
PC_CC_MIN = (650.0, 520.0, 420.0, 350.0, 330.0, 300.0, 210.0, 140.0, 60.0, 0.0)
PC_MAINS_HZ = 50.0       # iskua/s taydella pumpulla
PC_K_PULSED = 1.165      # kerroin stroke_ml:lle pulssitetulla pumpulla, p >= PC_K_P_HIGH
PC_K_LOW = 1.0           # kerroin, p <= PC_K_P_LOW
PC_K_P_LOW = 2.5         # bar
PC_K_P_HIGH = 4.0        # bar
PC_W_OFS_G = 1.5         # paino ~ ml (RAMP_DONE:sta) + tama
# Loppupaino: pumpun sammuttua kaukaloon valuu viela tail = PC_TAIL_A + PC_TAIL_B * clamp(f_end, 0, PC_TAIL_F_MAX) g,
# f_end = vaa'an w:n OLS-kulma (g/s) uuton viimeiselta PC_TAIL_WIN_MS:lta. w_end_est = w_est + tail. Sovitus 16.12.2026
# kuudesta ajosta (kahvi, painekahva, diagnet; jaannos <= 1,5 g, OPV-havikkia ei kata; ESIUUTTO-LAITETESTI-20261216.md,
# "Virtausriippuva jalkivalunta"). Korvasi vakion PC_W_END_OFS_G (7,6 g).
PC_TAIL_A = 2.5
PC_TAIL_B = 3.8
PC_TAIL_F_MAX = 6.0      # g/s
PC_TAIL_WIN_MS = 1000
# Esiuutollinen ajo: esiuuton vedesta (ml_pre) se osa, joka ei ehtinyt kaukaloon ennen RAMP_DONEa (w_pre), tulee
# uuton aikana osittain kaukaloon: w_est_pre = w_est + PC_W_PRE_X * (ml_pre - w_pre). Sovitus 16.12.2026 yhdesta
# ajosta (ajo 2: ml_pre 8,7, w_pre 1,9, ylitys 3,2 g -> 0,47; ESIUUTTO-LAITETESTI-20261216.md). Vain EB_PC-tieto.
PC_W_PRE_X = 0.47


def flow_ml_min(p_bar):
    """Valmistajan virtaus (ml/min) jatkuvalla pumpulla paineessa p_bar. Alle 0 bar = 0 bar, 15 bar ja yli = 0."""
    if p_bar <= PC_BAR[0]:
        return PC_CC_MIN[0]
    for i in range(1, len(PC_BAR)):
        if p_bar <= PC_BAR[i]:
            p0 = PC_BAR[i - 1]
            q0 = PC_CC_MIN[i - 1]
            return q0 + (PC_CC_MIN[i] - q0) * (p_bar - p0) / (PC_BAR[i] - p0)
    return 0.0


def stroke_ml(p_bar, k=1.0):
    """Yhden iskun tilavuus (ml) paineessa p_bar. Pulssitetulle pumpulle k=k_pulsed(p_bar)."""
    return flow_ml_min(p_bar) / (PC_MAINS_HZ * 60.0) * k


def k_pulsed(p_bar):
    """Pulssitetun pumpun kerroin paineessa p_bar: PC_K_LOW .. PC_K_PULSED, valilla suora."""
    if p_bar <= PC_K_P_LOW:
        return PC_K_LOW
    if p_bar >= PC_K_P_HIGH:
        return PC_K_PULSED
    return PC_K_LOW + (PC_K_PULSED - PC_K_LOW) * (p_bar - PC_K_P_LOW) / (PC_K_P_HIGH - PC_K_P_LOW)


PC_ML_TAB = array('f', [stroke_ml(i / 10.0, k_pulsed(i / 10.0)) for i in range(151)])


def stroke_ml_tab(p_bar):
    """stroke_ml(p_bar, k_pulsed(p_bar)) taulukosta lahimmasta 0,1 barista; alle 0 = 0 bar, yli 15 = 15 bar."""
    i = int(p_bar * 10.0 + 0.5)
    return PC_ML_TAB[0 if i < 0 else (150 if i > 150 else i)]
