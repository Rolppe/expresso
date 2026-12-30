"""hsweep.py — vaihepyyhkaisy harvoilla iskuilla pitopaineessa, vsweep:h<reps> (V-3601, T19, TILAUS-K/L).

Rele on pois; koepulssi pitaa sen paalla 10 ms kohdasta x (0..19 ms kellon reunasta). Nollaylitys-SSR johtaa puolijakson,
jonka alkava nollakohta osuu pulssiin, joten isku syntyy vain, kun x on valilla Z - 10 ms ... Z. Jos kello on pidossa
oikeassa, lohko on sama 8,5-18,7 ms kuin vsweep-20260924-a:ssa. Valipulssit (koko jakso, aina yksi isku) pitavat paineen.
Oma moduuli, jotta se vie muistia vain, kun sita kaytetaan. Menetelma ja paatossaanto: V3601-hsweep-suunnitelma.md.
"""

import functions as F

HS_REACH_BAR = 7.5        # tayden syklin nousu tahan jaksokeskipaineeseen
HS_TARGET_BAR = 8.0       # valipulssi vain, kun jaksokeskipaine on alle taman (8,8: ajo 1 katkesi ylipaineeseen 10/66)
HS_PEAK_BAR = 9.5         # ei pulssia, kun jakson raakahuippu on vahintaan tama
HS_SETTLE_US = 4000000
HS_RUN_MAX_US = 45000000
HS_CYC_N = 20             # naytteita jaksossa (1 kHz)
HS_HOLD_CYC = 11          # kokeen alun jaksot, joissa valipulssi on sallittu, enintaan joka toisessa: perakkaiset iskut
                          # ovat taytta syklia, ja kello mittaisi seoksen (hsweep_smoke: D vain 40 % siirrosta)
HS_PROBE_CYC = 15         # koepulssin jakso: viimeisen valipulssin vaste ehtii laantua (viive ~39 ms)
HS_RESP_MS = (5, 60)      # pmax tassa valissa pulssin alusta
HS_POST_MS = 120          # koe paattyy
HS_CLOSE_US = 5000        # I/Q-ikkuna suljetaan vain, kun seuraava releen tapahtuma on vahintaan nain kaukana


async def pressure_sparse_sweep_run(brew_data, utime, asyncio, reps):
    pov = F.PcapOver()
    import devsafe
    from verkkokello import Verkkokello
    diff, add, ticks = utime.ticks_diff, utime.ticks_add, utime.ticks_us
    RELAY_PUMP, RELAY_SOLENOID, _ = brew_data.get_relays()
    sensor = brew_data.pressure_sensor.pressure_sensor
    gain, offset = brew_data.pressure_sensor.gain, brew_data.pressure_sensor.offset
    n_trials = max(1, min(3, int(reps))) * F.VSWEEP_N_COND
    r = F._sweep_break(brew_data, 'vsweep_abort')
    tray_state = None
    if not r: tray_state, r = F.tray_guard_start(brew_data, utime)
    if r: print('HSWEEP_END trials=0 reason=%s' % r); return
    trials, late, high, holds, reason, clock = 0, 0, 0, 0, 'ok', None
    brew_data.set_mode('vsweep')
    try:
        # TILAUS-H: purku ennen pumppua
        RELAY_PUMP.value(0)
        cycles, bar = await F._mcal_vent(brew_data, utime, asyncio, sensor, gain, offset)
        print('HSWEEP_VENT cycles=%d bar=%.2f' % (cycles, bar))
        if cycles >= F.MCAL_VENT_MAX_CYCLES: reason = 'vent_runaway'
        else: RELAY_SOLENOID.value(1); RELAY_PUMP.value(1)
        t0 = next_t = ticks(); clock = Verkkokello(t0); clock.iq_start(t0)
        off_hold = F.EU_OFF_US
        ring, sm = [0.0] * HS_CYC_N, [0.0] * F.PGAP_SMOOTH_N
        j = cyc = cond = off_us = len_us = 0
        # rise: taysi sykli; hold: valipulssit; probe: odottaa koepulssia; pulse: koepulssi paalla; resp: vaste
        state, ev, settled = 'rise', None, False
        t_p = t_rise = t0
        pre = act = 0.0; pmax = -99.0

        def slot_after(t, off):
            # Ensimmainen kohta (kellon reuna + off), joka on vahintaan LEAD_US hetken t jalkeen
            s = add(clock.edge(t), off)
            while diff(s, t) < F.VSWEEP_LEAD_US: s = add(s, round(clock.T))
            return s

        while reason == 'ok':
            while diff(next_t, ticks()) > 0: pass
            now = ticks()
            next_t = add(next_t, F.PCAP_RATE_US)
            bar = gain * (sensor.read_u16() * F.PCAP_RAW_A + F.PCAP_RAW_B) + offset
            if pov.hit(bar): reason = 'overpressure'; break
            if (j & F.PSTEP_FEED_MASK) == 0:
                devsafe.feed(); r = F._sweep_break(brew_data, 'vsweep_abort') or F.tray_guard_poll(brew_data, utime, tray_state)
                if r: reason = r; break
                if diff(now, t0) > HS_RUN_MAX_US: reason = 'timeout'; break
            ring[j % HS_CYC_N] = bar
            sm[j % F.PGAP_SMOOTH_N] = bar
            j += 1
            clock.iq_add(now, bar)
            if clock.iq_ready(now) and (ev is None or diff(ev, now) >= HS_CLOSE_US):
                # Pidon ikkunat kuten uutossa (heikko=True), nousun ikkunat gate 6
                clock.iq_close(now, learn=state != 'rise', heikko=True, nousu_sd=F.EB_CLK_NOUSU_SD_US)
                clock.iq_start(now)
            if state == 'rise':
                mean = sum(ring) / HS_CYC_N
                if mean >= HS_REACH_BAR:
                    RELAY_PUMP.value(0)
                    t_rise = ticks()
                    print('HSWEEP_RISE bar=%.2f ms=%d sd_us=%.0f z_us=%.0f' % (mean, diff(t_rise, t0) // 1000, clock.sd_us(t_rise), clock.last_z))
                    state, cyc, ev = 'hold', 0, slot_after(ticks(), off_hold)
                elif diff(now, t0) > F.VKELLO_REACH_MAX_MS * 1000: reason = 'noreach'
                continue
            if state == 'resp':
                el = diff(now, t_p) // 1000
                if HS_RESP_MS[0] <= el < HS_RESP_MS[1]:
                    v = sum(sm) / F.PGAP_SMOOTH_N
                    if v > pmax: pmax = v
                elif el >= HS_POST_MS:
                    print('HSWEEP k=%d cond=%d off_us=%d len_us=%d act_us=%.0f pre=%.3f pmax=%.3f dp=%.3f z_us=%.0f g=%d amp=%.3f sd_us=%.0f T_us=%.3f' % (
                        trials, cond, off_us, len_us, act, pre, pmax, pmax - pre, clock.last_z, clock.last_g, clock.last_amp, clock.sd_us(now), clock.T))
                    trials += 1
                    if trials >= n_trials: break
                    state, cyc, ev = 'hold', 0, slot_after(ticks(), off_hold)
                continue
            if diff(ev, now) >= F.PCAP_RATE_US: continue
            while diff(ev, ticks()) > 0: pass
            t = ticks()
            on_time = diff(t, ev) <= F.VSWEEP_LATE_MAX_US
            if state == 'pulse':
                RELAY_PUMP.value(0)
                # Venynyt pulssi voi osua kahteen nollakohtaan: koe uusitaan
                if on_time: state, ev = 'resp', None
                else: late += 1; state, cyc, ev = 'hold', 0, slot_after(t, off_hold)
                continue
            peak_ok = max(ring) < HS_PEAK_BAR
            if state == 'hold':
                want = on_time and peak_ok and not RELAY_PUMP.value() and cyc < HS_HOLD_CYC and sum(ring) / HS_CYC_N < HS_TARGET_BAR
                RELAY_PUMP.value(1 if want else 0)
                if want: holds += 1
                if not settled: settled = diff(t, t_rise) >= HS_SETTLE_US
                else: cyc += 1
                if cyc <= HS_HOLD_CYC:
                    # Seuraava jakso kellon nykyisesta reunasta (kello on voinut paivittya). edge() pyoristaa lahimpaan
                    # reunaan: puolen jakson lisa venytti jakson kahdeksi ja valipulssin kahdeksi iskuksi
                    ev = add(clock.edge(add(t, round(clock.T) - off_hold)), off_hold)
                    continue
                rep, i = divmod(trials, F.VSWEEP_N_COND)
                cond = (i * F.VSWEEP_STRIDES[rep]) % F.VSWEEP_N_COND
                if cond == F.VSWEEP_SHAM: off_us, len_us = 0, 0
                elif cond == F.VSWEEP_FULL: off_us, len_us = 0, F.VSWEEP_FULL_US
                else: off_us, len_us = cond * F.VSWEEP_STEP_US, F.VSWEEP_GAP_US
                state = 'probe'
                ev = add(clock.edge(add(t, round((HS_PROBE_CYC - HS_HOLD_CYC) * clock.T) - off_hold)), off_us)
                continue
            # probe
            if not (on_time and peak_ok):
                # Myohassa tai huippu liian korkea: ei pulssia, sama koe alusta
                if on_time: high += 1
                else: late += 1
                state, cyc, ev = 'hold', 0, slot_after(t, off_hold)
                continue
            if len_us: RELAY_PUMP.value(1)
            t_p = t
            pre, pmax = sum(ring) / HS_CYC_N, -99.0
            act = diff(t, clock.edge(t)) % clock.T
            if len_us: state, ev = 'pulse', add(t, len_us)
            else: state, ev = 'resp', None
    except Exception as e:
        reason = 'error'
        print('HSWEEP_ERR %r' % (e,))
    finally:
        F.pump_then_solenoid_off(RELAY_PUMP, RELAY_SOLENOID, utime)
        brew_data.set_mode('IDLE'); brew_data.vsweep_abort = False
    tray_reason = await F.tray_guard_recheck(brew_data, utime, asyncio, tray_state)
    if tray_reason and reason == 'ok': reason = tray_reason
    print('HSWEEP_END trials=%d holds=%d late=%d high=%d T_us=%.3f %s reason=%s' % (
        trials, holds, late, high, clock.T if clock else 0.0, clock.heikot() if clock else 'hk=0/0', reason))
