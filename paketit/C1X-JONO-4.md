# Brief C1X-JONO-4 — Iskuajastimen c1x-jono 2 → 4 kohtaa (uutto + kswp/kuri)

Käyttäjä 15.12.2026: "Yhteinen jono 4:ään". Tausta: paketit/KUIVAKOE-ISKUAJASTIN-20261215.md (err=19 = ytimen 1
relekäännöt > CX_LATE_US 300 us myöhässä; vanha kuri piti jonossa 4 kohtaa, KURI_C1X_AHEAD = 4, a1f79ef^
functions.py:3316). Iskuajastin (pico/functions.py:379-) kirjoittaa c1x-jonoon vain 2 kohtaa (slot, slot1).

VAATIMUS: TILAUS-L — pienin tauko EU_GAP_US säilyy; tauon (gap) päätös ja tapahtumat ennallaan, vain etumatka kasvaa.
VAATIMUS: SIIRTO-RINNAKKAIS — yksi yhteinen ajastus, ei kurille omaa haaraa (Sääntö 24).

## Tee
1. pico/functions.py: lisää vakio `EU_C1X_AHEAD = 4` (kirjoitettuja, käsittelemättömiä kohtia; kommentti: ~80 ms,
   KUIVAKOE-ISKUAJASTIN-20261215). Älä palauta KURI_C1X_AHEAD:ia (testi kuri_smoke.py:213 vaatii sen puuttumisen).
2. Iskuajastin, c1x-aloitus (:433-440): kirjoita kohdat slot + (EU_C1X_AHEAD-1) seuraavaa `_c1x_next`-ketjulla, kaikki
   on=1; cq:hun EU_C1X_AHEAD alkiota [True, True, False]; viimeinen kirjoitettu kohta muuttujaan (esim. `self.slot_w`
   korvaa slot1:n roolin "viimeisin kirjoitettu"); q_dl = slot_w + EU_GAP_US.
3. Iskuajastin, kohdan vaihto (:545-572): nykyinen logiikka päättää viimeisimmän kirjoitetun kohdan (slot1) tauon ja
   kirjoittaa uuden kohdan s2 = _c1x_next(slot1) arvolla pump_next. Yleistä: qe = cq[-1] (viimeisin kirjoitettu,
   ei cq[0]), te/gap/fill suhteessa slot_w:hen, s2 = _c1x_next(u, clock, self.slot_w), lopuksi slot_w = s2 ja
   q_dl = s2 + EU_GAP_US. Tapahtumat pysyvät aikajärjestyksessä (gap- ja fill-tapahtumat ovat slot_w:n ja s2:n välissä).
   Tarkista, mihin `self.slot` ja `self.slot1` muualla viittaavat (grep), ja pidä niiden merkitys oikeana; pop(0) :486
   käsittelee yhä vanhimman kohdan. Jos qe[0]/qe[1]-kirjanpito tai skips-laskenta olettaa jonon 2 alkiota, korjaa.
4. Tarkista `_c1x_start`/rengaskoko (cx_ne): mahtuuko 4 kohtaa + gap- ja fill-tapahtumat (enintään 3 per kohta) renkaaseen.
   Raportoi luku.
5. Testit: päivitä/lisää testit/kswp_smoke.py ja testit/kuri_smoke.py sekä uuton c1x-testi (grep `c1x` testit/*.py),
   jotta ne tarkistavat: alussa jonossa EU_C1X_AHEAD kohtaa; tapahtumat aikajärjestyksessä; gap 10 ms säilyy.
   Aja kaikki testit/*_smoke.py, joita muutos koskee, aikarajalla (`timeout 300 python3 ... > /tmp/c1x4-<nimi>.log 2>&1; echo $?`).

## Älä
- Älä committoi, älä aja manifestia äläkä flashaa (pääistunto tekee). Älä aja laitetta (pico_dev.py).
- Älä muuta muita ajoitusvakioita.

## Raportti (enintään 6 riviä)
muutetut tiedostot:rivit; rengaskokolaskelma; testit (nimi + exit + failed-luku); poikkeamat briefistä.

## Tulos 15.12.2026 (Sonnet, ei committia; diff työpuussa: functions.py, esiuutto_smoke.py, kuri_c1x_smoke.py)
- Vihreät: kuri, kuri_c1x, kswp, c1x_todennus, ystall. Rengas CX_NE 64, jono enintään 13 tapahtumaa.
- Punaiset (ennen muutosta vihreät, /tmp/c1x4-*-base.log): c1x_lag C7 eb_coast diff 0,0152 > 0,015 s;
  esiuutto 24 eb_coast 0,141 vs 0,126; esiuutto 24 kuristimen kääntö 0,6→0,2 kaistalle ka 1,52 s > 1,0 s.
- Tulkinta: 80 ms etumatka hidastaa uuton paineensäätöä. Päätös käyttäjälle.
