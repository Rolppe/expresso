# Kuivakoe Iskuajastin (a1f79ef, flash a5b8fcf) 15.12.2026
Ajo: kswp:5:50,33,25,17, kahva irti, loki kuivakoe-iskuajastin-20261215.log.
Tulos: lukitus 1699 ms, 4 askelta, 634 iskua, err=19, lmax=4521 us, jmax gc 39864 us.
Tulkinta: c1x=1:llä err = cx[CX_LATE] = ytimen 1 relekäännöt > CX_LATE_US 300 us myöhässä
(classes.py:2351, 2706), ei KURI_ERR_US 9 ms. Suurin 4,5 ms < 10 ms toleranssi -> isku ei vaihdu.
Err alkaa 7 s kohdalla ja kasvaa tasaisesti (~1/s).
Avoin: vanhan koodin vertailuluku (K0b/K1 err c1x=1) puuttuu; selvitä, onko 300 us -myöhästyminen
uusi (c1x-jonon etumatka 4 -> 2 kohtaa, toteuttajan poikkeama) -> korjaus: etumatka takaisin 4.
