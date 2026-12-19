# V-4052 MemoryError 2560 B bootissa — juurisyytutkimus (19.12.2026, kesken)

Käyttäjän ohje 19.12.: selvitä paremmin, mistä syy on lähtöisin; selvitä muutokset ennen vian ilmenemistä; huomioi, että äpin manuaalinen sleep mode -asetus ei toimi (erillinen vika, kirjaamatta).

## Todettu
- Diag-lokin (palvelin `~/.local/state/expresso-diag/2026-12-19.log`) ensimmäinen MemoryError 2560 B on 08:00 (boot 950a0399), ennen päivän ensimmäistä esilatauskommittia (270ce0c, 09:06). Esilatauskorjaukset eivät siis aiheuta vikaa; ne vain siirtävät sitä: water_tank → smart_tray → scale → `import diagnet` (main.py rivi 62, bootcap 19.12.).
- MEM_FREE on 451392 B, mutta 2560 B yhtenäistä lohkoa ei löydy: kyse on heapin pirstoutumisesta, ei vapaan muistin loppumisesta.
- Jokainen moduuli käännetään bootissa .py-lähteestä (scale 20,8 kB, diagnet 17,3 kB, smart_tray 17,3 kB, wifilink 13,3 kB, scalecal 12,1 kB, water_tank 10,3 kB); kääntäjän tilapäinen varaus on todennäköinen 2560 B:n lähde.
- Muutokset ennen 19.12.: c1b2639 (18.12. 08:59) classes.py +44, commands.py +13, bluetooth_handler.py +4 riviä; 6d324e1 (17.12. 23:23) pcapmax functions/commands; a907196/c86c5c7 (17.12.) functions.py ja verkkokello.py edestakaisin.

## Juurisyy (todennettu gitistä 19.12.)
- 16.12. 21:47 – 17.12. 08:38 jokainen laiteflash oli `.mpy`-setti (900ee21, 8156bdb, 4e37bd6, b5a0056, 5698198, a733182, a7089d3, ee0ea62: "`.mpy`-setti flashattu FLASH_OK 27/27"). Setin rakensi `Infra/iot/expresso_private/pico_dev.py mpy` (V3 .mpy-vaihe, 11311e1 16.12.), joka kääntää bytekoodin Macilla, joten Picon keko ei kuormitu kääntäjästä.
- Julkinen `Infra/iot/expresso/pico_dev.py` (kortit käyttävät tätä; 861 riviä) EI sisällä `mpy`-komentoa eikä `shadowed`-poistoa; se flashaa MANIFESTin raakoina `.py`-tiedostoina. `.py` voittaa `.mpy`:n tuonnissa, joten laite ajaa nyt 27 `.py`-lähdettä ja kääntää ne bootissa: heap pirstoutuu (MEM_FREE 451392, silti 2560 B lohko puuttuu).
- c1b2639 (18.12., +61 riviä, ei flashattu) ei ole syy; se vain kasvatti lähdekokoa (classes.py 121 955 B). Syy on siirtyminen `.mpy`-setistä `.py`-settiin, ei yksittäinen koodimuutos.
- Ei todennettu: milloin ensimmäinen `.py`-flash tehtiin ja onko laitteella vielä vanhoja `.mpy`-tiedostoja (`pico_dev.py verify` kertoo; vain kortilla).

## Kesken
- Rakenteellinen korjaus: tuo `mpy`-komento ja `shadowed`-poisto privaatista `pico_dev.py`:stä (rivit 569–575, 630–675, flashin REMOVED-silmukka) julkiseen. `mpy-cross` Macilla on v1.29 (mpy v6.3, `~/Library/Python/3.9/bin/mpy-cross`), privaatin oletuspolku `~/.local/src/mp-1.28.0/...` puuttuu → aseta `MPY_CROSS`. Tarkista, että Pico (v1.28.0) hyväksyy v6.3. Esilatausketju (270ce0c…d7ace42) on paikkausta (Sääntö 24); poista se, kun `.mpy`-setti on todennettu.
- Nykyinen tila: d7ace42 flashattu (27/27), bootti ei vielä tarkistettu; reset+bootcap kortilla.
