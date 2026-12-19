# V-4052 MemoryError 2560 B bootissa — juurisyytutkimus (19.12.2026, kesken)

Käyttäjän ohje 19.12.: selvitä paremmin, mistä syy on lähtöisin; selvitä muutokset ennen vian ilmenemistä; huomioi, että äpin manuaalinen sleep mode -asetus ei toimi (erillinen vika, kirjaamatta).

## Todettu
- Diag-lokin (palvelin `~/.local/state/expresso-diag/2026-12-19.log`) ensimmäinen MemoryError 2560 B on 08:00 (boot 950a0399), ennen päivän ensimmäistä esilatauskommittia (270ce0c, 09:06). Esilatauskorjaukset eivät siis aiheuta vikaa; ne vain siirtävät sitä: water_tank → smart_tray → scale → `import diagnet` (main.py rivi 62, bootcap 19.12.).
- MEM_FREE on 451392 B, mutta 2560 B yhtenäistä lohkoa ei löydy: kyse on heapin pirstoutumisesta, ei vapaan muistin loppumisesta.
- Jokainen moduuli käännetään bootissa .py-lähteestä (scale 20,8 kB, diagnet 17,3 kB, smart_tray 17,3 kB, wifilink 13,3 kB, scalecal 12,1 kB, water_tank 10,3 kB); kääntäjän tilapäinen varaus on todennäköinen 2560 B:n lähde.
- Muutokset ennen 19.12.: c1b2639 (18.12. 08:59) classes.py +44, commands.py +13, bluetooth_handler.py +4 riviä; 6d324e1 (17.12. 23:23) pcapmax functions/commands; a907196/c86c5c7 (17.12.) functions.py ja verkkokello.py edestakaisin.

## Kesken
- Selvitä, millä versiolla viimeksi boottasi puhtaasti (diag-loki 17.–18.12., `git log` -aikaleimat) ja vertaa lähdekokoja siihen.
- Rakenteellinen korjaus: esikäännä moduulit .mpy:ksi (`python3 -m mpy_cross` v1.29 löytyy Macilta; Pico ajaa v1.28.0, tarkista mpy-versio ennen) ja laajenna `pico_dev.py flash`/MANIFEST .mpy:lle; esilatausketju on paikkausta (Sääntö 24).
- Nykyinen tila: d7ace42 flashattu (27/27), bootti ei vielä tarkistettu; reset+bootcap kortilla.
