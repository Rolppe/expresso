# KSWP-UUTTOAJASTUS — kswp/kuri samalle iskuajastukselle kuin uutto

Käyttäjä 15.12.2026: pumppukäyrän jaksotuskokeen (kswp, kuri) pitää käyttää kaikkia uuton pumpun
taajuussäädön ja korjauksen ominaisuuksia. Nyt `throttle_set_run` (pico/functions.py:3347) on oma
avoimen silmukan toteutus; uutto on `pre_infusion_phased` (pico/functions.py:388).

VAATIMUS: TILAUS-M, TILAUS-RELEET-ALAS, TILAUS-AUTONOMIA

## Ero nyt (tarkistettu)
- Tauon kohta: uutto `EU_OFF_US` 13600 + 10 ms tauko `pend_on` (:162, :902-920); kuri `KURI_OFF_US`
  8600 ja rele pois koko syklin (:3307, :3540-3548).
- Myöhästynyt isku: uutto `skip_late` siirtää velan seuraaviin jaksoihin (:904-906); kuri vain laskee err.
- Ennen lukitusta: uutto poistaa iskuja 20 ms tauoin (skips20); kuri pumppaa täysillä (`on = True`).
- Lukitusraja: uutto `EU_PHASE_OK_US` 4000; kuri `KURI_PHASE_OK_US` 5000.
- Kellon oppiminen: uutto vain hitaassa paineen nousussa (`EB_CLK_RATE`, :345, :1009-1018); kuri aina
  `learn=True` (:3444).
- c1x-jono: uutto täyttötapahtumat `EU_C1X_FILL_US` (:245, :862-898); kuri ei täytä (`KURI_C1X_AHEAD`).

## Tee
1. Lue pre_infusion_phased ja throttle_set_run. Erota uuton iskuajastus (kellon reuna → päätös →
   tauko/pend_on, skip_late-velka, lukitus ja 20 ms tauot ennen sitä, kellon oppimisen ehto, c1x-jono
   täyttöineen) yhdeksi yhteiseksi funktioksi tai luokaksi, jota MOLEMMAT käyttävät. Päätöksen lähde
   (montako iskua per jakso) on parametri: uutossa nykyinen paine­säädin (delta-sigma/PI), kswp/kurissa
   vakiotaajuus (`_kuri_on`-kuvio tai sama delta-sigma-kertymä vakio-osuudella).
2. Poista kurin oma kopio (KURI_OFF_US, KURI_PHASE_OK_US, kurin täyttö, oma silmukka) — ei rinnakkaista
   haaraa (sääntö 24). Uuton käytös ei saa muuttua: sama ajoitus, samat lokirivit.
3. Pidä kswp/kuri: lämmitin pois, PcapOver-ylipaineraja, `_mcal_vent`, kswp-askelten loki (n, p, g/isku,
   err, lmax) samassa muodossa kuin nyt, ettei analyysi (paketit/pumppukayra-20261102) hajoa.
4. Päivitä testit: testit/kswp_smoke.py, kuri_smoke.py, kuri_c1x_smoke.py ja uuton testit
   (esiuutto_smoke.py, c1x_*_smoke.py, eu_rivi_smoke.py). Lisää testi, joka todentaa, että kswp-polku
   kutsuu samaa ajastusfunktiota kuin uutto ja tekee 10 ms tauon EU_OFF_US-kohdassa.
5. Aja kaikki testit: jokaisesta `timeout 120 python3 testit/<f>.py > /tmp/<f>.log 2>&1`, lue exit-koodi.

## Älä
- Älä committoi, flashaa, aja pico_dev.py:tä tai koske laitteeseen. Älä aja `cd`:tä; käytä absoluuttisia polkuja.

## Raportoi (≤ 15 riviä)
Muutetut tiedostot ja funktiot (file:line), mikä yhteistä nyt, mitä poistettiin, testien tulos
(läpi/hylätty per tiedosto), avoimet riskit.
