#!/usr/bin/env python3
"""hsweep_analyysi.py — vsweep:h<reps>-lokin analyysi (V-3601, T19). Päätössääntö kirjattiin ennen ajoa:
V3601-hsweep-suunnitelma.md. D = iskulohkon kehäkeskiarvo − 13,6 ms = kellon virhe pidossa harvoilla iskuilla.

    python3 testit/hsweep_analyysi.py <loki> [...]
"""
import cmath
import math
import re
import statistics as st
import sys

REF_US, N_OFF, SHAM, FULL = 13600, 20, 20, 21


def parse(text):
    return [{k: float(v) for k, v in re.findall(r'(\w+)=(\S+)', l)}
            for l in text.splitlines() if l.startswith('HSWEEP k=')]


def wrap(us, T):
    return (us + T / 2) % T - T / 2


def circ(rows):
    T = rows[0]['T_us']
    v = sum(cmath.exp(2j * math.pi * r['act_us'] / T) for r in rows)
    return wrap(cmath.phase(v) * T / (2 * math.pi) - REF_US, T)


def fit(rows, thr):
    """Puoliskon D: puoliskossa kohdat ovat epätasaisesti, joten keskiarvon sijaan 10 ms:n lohko, joka luokittelee
    eniten kokeita oikein (tasapelissä parhaiden keskikohtien kehäkeskiarvo)."""
    T, best, cs = rows[0]['T_us'], -1, []
    for i in range(80):
        c = i * T / 80
        ok = sum((abs(wrap(r['act_us'] - c, T)) < T / 4) == (r['dp'] > thr) for r in rows)
        if ok > best: best, cs = ok, []
        if ok == best: cs.append({'act_us': c, 'T_us': T})
    return circ(cs)


def analyse(rows):
    full = [r['dp'] for r in rows if r['cond'] == FULL]
    sham = [r['dp'] for r in rows if r['cond'] == SHAM]
    if not full or not sham: return {'valid': False, 'why': 'vertailut puuttuvat'}
    thr = (st.median(full) + st.median(sham)) / 2
    probes = [r for r in rows if r['cond'] < N_OFF]
    hits = [r for r in probes if r['dp'] > thr]
    n_pos = 0
    for c in range(N_OFF):
        v = [r['dp'] > thr for r in probes if r['cond'] == c]
        n_pos += 2 * sum(v) > len(v)
    a = {'full': st.median(full), 'sham': st.median(sham), 'n_pos': n_pos, 'valid': False}
    if not (min(full) > thr > max(sham)): a['why'] = 'vertailut eivät erotu'; return a
    if not 8 <= n_pos <= 12: a['why'] = 'iskukohtia %d/20' % n_pos; return a
    h = len(probes) // 2
    a.update(valid=True, D=circ(hits) / 1000, D1=fit(probes[:h], thr) / 1000, D2=fit(probes[h:], thr) / 1000)
    a['drift'] = abs(wrap((a['D1'] - a['D2']) * 1000, rows[0]['T_us'])) / 1000
    return a


def verdict(a):
    if not a['valid']: return 'ei ratkaise (%s)' % a['why']
    if a['drift'] > 2: return 'kello ajautuu, vakiosiirto ei ole korjaus'
    d = abs(a['D'])
    return 'LAG_US-epäily kumoutuu' if d <= 1.5 else 'LAG_US-epäily vahvistuu' if d >= 3 else 'toinen ajo ennen päätöstä'


if __name__ == '__main__':
    for path in sys.argv[1:]:
        res = analyse(parse(open(path, encoding='utf-8', errors='replace').read()))
        print(path, {k: round(v, 3) if isinstance(v, float) else v for k, v in res.items()}, '->', verdict(res))
