# ============================================================================
# COMMANDS — one dispatcher for BLE writes and serial "CMD <command>" lines (17.9.2026)
# ============================================================================

from functions import set_pcap_cap, PCAP_GATE_PERIOD_US, PSWEEP_N_MAX, PSWEEP_MULT_MAX, PGAP_SPACING_MAX_MS


class SerialLine:
    """Bytes from the USB serial port -> 'CMD ...' lines. Only printable ASCII is kept: commands are ASCII,
    and sys.stdin.read(1) in text mode raised UnicodeError on one stray non-UTF-8 byte, which ended every
    asyncio task, dropped the relays and let the watchdog reset the Pico (DIAGNET caught it 20.10.2026 10.18.58)."""
    MAX = 80

    def __init__(self):
        self.buf = bytearray()

    def feed(self, b):
        """One byte (int). Returns the finished line (str) at CR/LF, else None."""
        if b == 13 or b == 10:
            line = bytes(self.buf).decode().strip()
            self.buf = bytearray()
            return line
        if 32 <= b < 127 and len(self.buf) < self.MAX:
            self.buf.append(b)
        return None


def _float_arg(command):
    return float(command.split(':', 1)[1])


def handle_command(brew_data, command):
    """Apply a command. Returns True when a persisted setting changed (caller resends settings)."""
    updated = False
    stby_report = False
    stby_startup_report = False
    wake = True     # stby:on sets the standby latch itself, so it must not count as activity

    # App tare and scale calibration (scalecal.py, EXPRESSO-WIFI-APPI vaihe 0): the app sent these all along
    if command == 'tare':
        import scalecal
        print('TARE %s abs=%s' % ('ok' if scalecal.tare(brew_data) else 'no_reading', brew_data.tare_abs_g))
        return False
    if command == 'w?':
        import scalecal
        print(scalecal.info(brew_data))
        return False
    if command.startswith('cal:'):
        sc = getattr(brew_data, 'scale_cal', None)
        if sc is None:
            print('SCALE_CAL no_scale')
        elif not sc.command(command[4:]):
            print('SCALE_CAL unknown %s' % command)
        return False

    if command == 'tray?':
        st = getattr(brew_data, 'smart_tray', None)
        if st is not None:
            print(st.info())
        else:
            print('TRAY no_smart_tray')
        return False

    if command.startswith('tray:'):
        sub = command[5:]
        st = getattr(brew_data, 'smart_tray', None)
        if st is None:
            print('TRAY no_smart_tray')
            return False
        if sub == 'empty':
            st.reset_water()
            print('TRAY_EMPTY ok')
        elif sub == 'cal_empty':
            ok = st.calibrate_empty()
            print('TRAY_CAL_EMPTY %s base=%.1f' % ('ok' if ok else 'fail', st.tray_base_g))
        elif sub.startswith('wmax:'):
            ok = st.set_max_water(sub[5:])
            print('TRAY_WMAX %s max=%.1f' % ('ok' if ok else 'fail', st.max_water_g))
        else:
            print('TRAY unknown %s' % sub)
        return False

    if command == 'tank?':
        wt = getattr(brew_data, 'water_tank', None)
        if wt is not None:
            print(wt.info())
        else:
            print('TANK no_water_tank')
        return False

    if command.startswith('tank:'):
        sub = command[5:]
        wt = getattr(brew_data, 'water_tank', None)
        if wt is None:
            print('TANK no_water_tank')
            return False
        if sub == 'fill':
            wt.fill_tank()
            print('TANK_FILL ok level=%.2fL' % wt.tank_water_l)
        elif sub.startswith('set:'):
            try:
                val = float(sub[4:])
                wt.set_water_level(val)
                print('TANK_SET ok level=%.2fL status=%s' % (wt.tank_water_l, wt.status))
            except Exception as e:
                print('TANK_SET err %r' % e)
        elif sub.startswith('consume:'):
            try:
                val = float(sub[8:])
                wt.consume_water_ml(val)
                print('TANK_CONSUME ok level=%.2fL status=%s' % (wt.tank_water_l, wt.status))
            except Exception as e:
                print('TANK_CONSUME err %r' % e)
        elif sub.startswith('cal:'):
            try:
                parts = sub[4:].split(':')
                if len(parts) == 2:
                    wt.set_calibration(float(parts[0]), float(parts[1]))
                    print('TANK_CAL ok a=%.4f b=%.2f' % (wt.model_a, wt.model_b))
                else:
                    print('TANK_CAL syntax_error')
            except Exception as e:
                print('TANK_CAL err %r' % e)
        else:
            print('TANK unknown %s' % sub)
        return False

    if command == 'obj?':
        st = getattr(brew_data, 'smart_tray', None)
        if st is not None:
            print('OBJ detected=%s weight=%.1fg cup=%.1fg scale=%.1fg vessel=%.1fg'
                  % (st.detected_object, st.object_weight if getattr(st, 'object_present', False) else 0.0,
                     st.cup_g, st.scale_g, st.vessel_g))
        else:
            print('OBJ no_smart_tray')
        return False

    if command.startswith('obj:'):
        sub = command[4:]
        st = getattr(brew_data, 'smart_tray', None)
        if st is None:
            print('OBJ no_smart_tray')
            return False
        parts = sub.split(':', 1)
        if len(parts) == 2 and parts[0] in ('cup', 'scale', 'vessel'):
            ok = st.set_object_weight(parts[0], parts[1])
            print('OBJ_SET %s %s=%s' % ('ok' if ok else 'fail', parts[0], parts[1]))
        else:
            print('OBJ unknown %s' % sub)
        return False

    if command.startswith('pre:'):
        if command == 'pre:on':
            brew_data.set_pre_infusion_mode(True)
            updated = True
        elif command == 'pre:off':
            brew_data.set_pre_infusion_mode(False)
            updated = True

    elif command.startswith('spr:'):
        if command == 'spr:on':
            brew_data.set_pressure_soft_release_time(5)
            brew_data.set_pressure_soft_release_mode(True)
            updated = True
        elif command == 'spr:off':
            brew_data.set_pressure_soft_release_time(0)
            brew_data.set_pressure_soft_release_mode(False)
            updated = True

    elif command.startswith('fhu:'):
        if command == 'fhu:on':
            brew_data.set_fast_heatup_mode(True)
            updated = True
        elif command == 'fhu:off':
            brew_data.set_fast_heatup_mode(False)
            updated = True

    elif command.startswith('ptrig:') or command.startswith('pitrig:'):
        # Preinfusion trigger: toggle on/off or set threshold grams (0.05 - 0.50 g)
        arg = command.split(':', 1)[1]
        if arg == 'on':
            brew_data.set_pre_infusion_trigger_mode(True)
            updated = True
        elif arg == 'off':
            brew_data.set_pre_infusion_trigger_mode(False)
            updated = True
        else:
            try:
                brew_data.set_pre_infusion_trigger_threshold(_float_arg(command))
                updated = True
            except Exception:
                pass

    elif command.startswith('pcal:'):
        # Pressure calibration wizard: pcal:run:<pre|brew>, pcal:m:<pre|brew>:<bar>, pcal:save, pcal:end
        parts = command.split(':')
        try:
            if parts[1] == 'run':
                brew_data.request_pressure_calibration(parts[2])
            elif parts[1] == 'm':
                brew_data.pressure_calibration_measured(parts[2], float(parts[3]))
            elif parts[1] == 'save':
                brew_data.pressure_calibration_save()
            elif parts[1] == 'end':
                brew_data.pressure_calibration_end_session()
            elif parts[1] == 'st':
                # The wizard is app-driven and used to say nothing at all on the serial link, so a
                # calibration run from pico_dev.py was flown blind (PCAL-KORJAUS, 19.9.2026).
                st = brew_data.get_pressure_calibration_status()
                print('PCAL_ST state=%s stage=%s gain=%.4f offset=%.3f msg=%s' % (
                    st['pcal_state'], st['pcal_stage'], st['pcal_gain'], st['pcal_offset'],
                    st['pcal_msg']))
        except Exception as e:
            brew_data.pcal_state = 'error'
            brew_data.pcal_msg = 'command failed: ' + str(e)

    elif command.startswith('pcalset:'):
        # pcalset:<gain>:<offset> writes the sensor calibration directly and saves it. The wizard's
        # own run is a locked-line tool: its dosing is a fixed stroke per window, which is too much
        # for a closed circuit (a bar a stroke) and far too little for a flowing one (duty 0.034
        # against the 0.13 a real hold needs, measured 19.9.2026). A calibration measured during
        # ordinary shots therefore needs a way in that does not go through the wizard.
        try:
            parts = command.split(':')
            gain = float(parts[1])
            offset = float(parts[2])
            sensor = brew_data.pressure_sensor
            if not sensor.calibration_valid(gain, offset):
                print('PCALSET_REJECT gain=%.4f offset=%.3f' % (gain, offset))
            else:
                sensor.set_calibration(gain, offset)
                sensor.save_calibration()
                print('PCALSET_OK gain=%.4f offset=%.3f' % (sensor.gain, sensor.offset))
        except Exception as e:
            print('PCALSET_FAIL %s' % e)

    elif command.startswith('pzero:'):
        # Vented zero: heater off, solenoid cycled until the raw value stops moving. A resting
        # reading is not a zero (PCAL-KORJAUS, 19.9.2026).
        brew_data.request_pressure_zero()

    elif command.startswith('pcalw:'):
        # Fine-phase stroke window in ms for the calibration run, not persisted (like fwin:).
        try:
            brew_data.set_pcal_window_ms(_float_arg(command))
        except Exception:
            pass

    elif command.startswith('mcal:'):
        # mcal:<ms 500-5000> | mcal:stop (PWM-1G, TILAUS-F/G/H)
        arg = command.split(':', 1)[1]
        if arg == 'stop':
            brew_data.abort_mains_calibration()
        else:
            try: brew_data.request_mains_calibration(float(arg))
            except Exception: pass

    elif command in ('descale', 'descale:rinse'):
        # Kalkinpoisto; pumppu käynnistyy vasta uuttokytkimestä (descale.py)
        brew_data.request_descale(command == 'descale:rinse')

    elif command.startswith('pvent'):
        # pvent — pelkka purkusykli, ei pumppausta perassa (TILAUS-H kohta 3)
        brew_data.request_pressure_vent()

    elif command.startswith('plen:'):
        # plen:<bar>[:<reps>] | plen:stop — tauon pituuden pyyhkaisy (tilaus 20.9.2026)
        arg = command.split(':', 1)[1]
        brew_data.plen_reps = None
        if arg == 'stop':
            brew_data.abort_pressure_len()
        else:
            try:
                parts = arg.split(':')
                if len(parts) > 1: brew_data.plen_reps = min(6, max(1, int(float(parts[1]))))
                brew_data.request_pressure_len(float(parts[0]))
            except Exception:
                brew_data.plen_reps = None

    elif command.startswith('pgap:'):
        # pgap:<bar>[:<n>[:<spacing_ms>]] | pgap:stop — monta 20 ms:n taukoa ja kohdistushaku
        # ajon aikana (tilaus 20.9.2026).
        arg = command.split(':', 1)[1]
        brew_data.pgap_n = None
        brew_data.pgap_spacing_ms = None
        brew_data.pgap_len_ms = None
        brew_data.pgap_phases = None
        brew_data.pgap_lo_us = None
        brew_data.pgap_hi_us = None
        if arg == 'stop':
            brew_data.abort_pressure_gap()
        else:
            try:
                parts = arg.split(':')
                if len(parts) > 1: brew_data.pgap_n = min(60, max(2, int(float(parts[1]))))
                if len(parts) > 2: brew_data.pgap_spacing_ms = max(250, min(PGAP_SPACING_MAX_MS, int(float(parts[2]))))
                if len(parts) > 3: brew_data.pgap_len_ms = max(2, min(60, int(float(parts[3]))))
                if len(parts) > 4: brew_data.pgap_phases = max(2, min(20, int(float(parts[4]))))
                if len(parts) > 6:
                    brew_data.pgap_lo_us = max(0, int(float(parts[5])))
                    brew_data.pgap_hi_us = max(1, int(float(parts[6])))
                brew_data.request_pressure_gap(float(parts[0]))
            except Exception:
                brew_data.pgap_n = None
                brew_data.pgap_spacing_ms = None
                brew_data.pgap_len_ms = None
                brew_data.pgap_phases = None
                brew_data.pgap_lo_us = None
                brew_data.pgap_hi_us = None
    elif command.startswith('vkello:'):
        # vkello:<bar> | vkello:stop — brief VERKKOKELLO
        arg = command.split(':', 1)[1]
        if arg == 'stop':
            brew_data.abort_pressure_clock()
        else:
            try: brew_data.request_pressure_clock(float(arg))
            except Exception: pass
    elif command.startswith('vsweep:'):
        # vsweep:<reps 1-5> | vsweep:h<reps 1-3> | vsweep:stop — vaihepyyhkaisy kellon reunasta (TILAUS-K/L);
        # h = harvat iskut pitopaineessa (hsweep.py, V-3601)
        arg = command.split(':', 1)[1]
        if arg == 'stop':
            brew_data.abort_phase_sweep()
        else:
            try: brew_data.request_phase_sweep(float(arg.lstrip('h')), arg.startswith('h'))
            except Exception: pass
    elif command.startswith('pstep:'):
        # pstep:<bar>[:<hold_ms>[:<tail_ms>]] | pstep:stop — yksi ohitettu verkkojakso
        # tasapainossa (tilaus 20.9.2026). Kentat nollataan joka pyynnolla, kuten psweep:ssa.
        arg = command.split(':', 1)[1]
        brew_data.pstep_hold_ms = None
        brew_data.pstep_tail_ms = None
        if arg == 'stop':
            brew_data.abort_pressure_step()
        else:
            try:
                parts = arg.split(':')
                if len(parts) > 1: brew_data.pstep_hold_ms = max(200, int(float(parts[1])))
                if len(parts) > 2: brew_data.pstep_tail_ms = max(200, int(float(parts[2])))
                brew_data.request_pressure_step(float(parts[0]))
            except Exception:
                brew_data.pstep_hold_ms = None
                brew_data.pstep_tail_ms = None

    elif command.startswith('pcap:'):
        # Raw pressure capture for mains-frequency analysis: pcap:<ms 200-2500>[:<bar>[:<phase_us>]]
        # | pcap:stop. The optional third field is the settling target bar (korjaus 2); classes.py
        # is out of scope this round, so it rides on brew_data as a plain attribute, not a declared
        # field. The optional fourth field is the mains gate phase in microseconds (PWM-1B2-PORTITUS,
        # spec 4) — it requires the target bar, since gating without a target would measure from an
        # unknown state. It resets to None on every request, including stop and bad input, so a
        # stale phase never survives into the next run.
        arg = command.split(':', 1)[1]
        brew_data.pcap_gate_phase_us = None
        if arg == 'stop':
            brew_data.pcap_target_bar = None
            brew_data.stop_pressure_capture()
        else:
            try:
                parts = arg.split(':')
                brew_data.pcap_target_bar = float(parts[1]) if len(parts) > 1 else None
                if len(parts) > 2:
                    if brew_data.pcap_target_bar is None:
                        raise ValueError('gate requires a target bar')
                    brew_data.pcap_gate_phase_us = int(float(parts[2])) % PCAP_GATE_PERIOD_US
                brew_data.request_pressure_capture(float(parts[0]))
            except Exception:
                brew_data.pcap_target_bar = None
                brew_data.pcap_gate_phase_us = None

    elif command.startswith('psweep:'):
        # psweep:<ms 200-2500>:<bar>[:<n 2-8>[:<mult 2-16>]] | psweep:stop (PWM-1B4-PYYHKAISY,
        # spec 5; kerroin PWM-1B6, spec 3). Kentät nollataan None:ksi joka pyynnöllä, myös
        # stop:lla ja virheellisellä syötteellä — kelvoton kerroin hylkää koko pyynnön.
        arg = command.split(':', 1)[1]
        brew_data.psweep_target_bar = None
        brew_data.psweep_n = None
        brew_data.psweep_mult = None
        if arg == 'stop':
            brew_data.abort_pressure_sweep()
        else:
            try:
                parts = arg.split(':')
                if len(parts) < 2:
                    raise ValueError('psweep requires a target bar')
                brew_data.psweep_target_bar = float(parts[1])
                if len(parts) > 2:
                    brew_data.psweep_n = min(PSWEEP_N_MAX, max(2, int(float(parts[2]))))
                if len(parts) > 3:
                    brew_data.psweep_mult = min(PSWEEP_MULT_MAX, max(2, int(float(parts[3]))))
                brew_data.request_pressure_sweep(float(parts[0]))
            except Exception:
                brew_data.psweep_target_bar = None
                brew_data.psweep_n = None
                brew_data.psweep_mult = None

    elif command.startswith('phold:'):
        # Free pump+valve run for restrictor balancing: phold:<s 1-120> | phold:stop.
        arg = command.split(':', 1)[1]
        if arg == 'stop':
            brew_data.stop_pressure_hold()
        else:
            try:
                brew_data.request_pressure_hold(float(arg))
            except Exception:
                pass

    elif command.startswith('ystall:'):
        # ystall:<s 5-120>[:<mode>] — asyncio-vuoron katkot ilman pumppua (ystall.py, EXPRESSO-GC-UUTTO)
        try:
            parts = command.split(':')
            if not brew_data.dev_safe:
                brew_data.ystall_request = (min(120, max(5, int(parts[1]))), int(parts[2]) if len(parts) > 2 else 3)
        except Exception:
            pass

    elif command.startswith('klamp:'):
        # Throttle warm-up (24.9.2026): klamp:<s 10-120> | klamp:stop. Continuous pump to the
        # plateau, then that pressure is held until the pump no longer needs limiting.
        arg = command.split(':', 1)[1]
        if arg == 'stop':
            brew_data.stop_throttle_warmup()
        else:
            try:
                brew_data.request_throttle_warmup(float(arg))
            except Exception:
                pass

    elif command.startswith('tshot:'):
        # Remote test shot without the brew switch: tshot:<seconds 5-60> | tshot:stop
        arg = command.split(':', 1)[1]
        if arg == 'stop':
            brew_data.stop_test_shot()
        else:
            try:
                brew_data.request_test_shot(float(arg))
            except Exception:
                pass

    elif command.startswith('tshotlog:'):
        # tshotlog:1 = test shots (tshot) are logged as shots, for testing the log queue (V-4904). Default 0,
        # RAM only: ordinary test shots are action logs (kind 'test') and open no log form on the phone.
        brew_data.test_shot_log = command.split(':', 1)[1].strip() == '1'
        print('TSHOTLOG %d' % brew_data.test_shot_log)

    elif command.startswith('kswp:'):
        # Frequency sweep without the brew switch: kswp:<step s 3-30>:<n1>,<n2>,... (1-8 rates 1-50) | kswp:stop
        arg = command.split(':', 1)[1]
        if arg == 'stop':
            brew_data.stop_kswp()
        else:
            # Acknowledge every request (V-3815): a rejection used to be silent, so a sweep that never
            # started looked the same as a lost serial line
            try:
                s_str, r_str = arg.split(':', 1)
                rej = brew_data.request_kswp(float(s_str), [int(r) for r in r_str.split(',')])
            except Exception:
                rej = 'parse'
            print('KSWP_REJ %s' % rej if rej else 'KSWP_OK')

    elif command.startswith('dev:'):
        # dev:safe = relays off and no heating/pumping until dev:resume (or reboot)
        if command == 'dev:safe':
            brew_data.set_dev_safe(True)
        elif command == 'dev:resume':
            brew_data.set_dev_safe(False)

    elif command.startswith('pit:'):
        # Pre-infusion time 0-6 s from app slider; 0 s = pre-infusion off
        try:
            t = min(6.0, max(0.0, _float_arg(command)))
            brew_data.set_pre_infusion_time(t)
            brew_data.set_pre_infusion_mode(t > 0)
            updated = True
        except Exception:
            pass

    elif command.startswith('srt:'):
        # Soft pressure release time 0-6 s from app slider; 0 s = off
        try:
            t = min(6.0, max(0.0, _float_arg(command)))
            brew_data.set_pressure_soft_release_time(t)
            brew_data.set_pressure_soft_release_mode(t > 0)
            updated = True
        except Exception:
            pass

    elif command.startswith('pim:'):
        # Pre-infusion method (24.9.2026): 0 = PI with 17 ms window, 1 = phase-tracked (TILAUS-K 1-2).
        # RAM only like the weight limits: every restart and flash returns to 1 (default since
        # EXPRESSO-TEMPSTALE-JA-OLETUS, 28.9.2026; pim:0 = old path for A/B); TS_START prints it.
        try:
            brew_data.pre_infusion_method = 1 if int(_float_arg(command)) == 1 else 0
            updated = True
        except Exception:
            pass

    elif command.startswith('bim:'):
        # Uuton tapa (EXPRESSO-UUTTO-8BAR, 27.9.2026): 1 = vaiheet 3-4 esiuuton jatkona (TILAUS-K 3-4), vain pim:1:n,
        # paalla olevan esiuuton ja painetilan kanssa; 0 = vanha uuttosilmukka. RAM only kuten pim, oletus 1; TS_START
        # tulostaa bim=.
        try:
            brew_data.brew_method = 1 if int(_float_arg(command)) == 1 else 0
            updated = True
        except Exception:
            pass

    elif command.startswith('kuri:'):
        # Kuristimen saatotila (kayttaja 28.9.2026, TILAUS-M): kuri:<n> = uuttonappi ajaa pumppua n iskua sekunnissa
        # (1-50, tasaisesti) ilman paineensaatoa, jotta kayttaja saataa kuristimen annettuun paineeseen (8 barille 24);
        # kuri:0 = normaali uutto. RAM only, oletus 0: uudelleenkaynnistys ja flash palauttavat normaalin uuton.
        try:
            brew_data.throttle_set = min(50, max(0, int(_float_arg(command))))
            updated = True
        except Exception:
            pass

    elif command.startswith('euv:'):
        # Vuoronvarauksen korjaus pim:1:ssa (EXPRESSO-ESIUUTTO-VUORONVARAUS, 26.9.2026): 1 = pidossa asyncio-vuoro ja
        # roskienkeruu vain releen ollessa pois, 0 = vanha, jotta varaava tehtava voidaan mitata. RAM only, oletus 1.
        try:
            brew_data.eu_vv = 1 if int(_float_arg(command)) == 1 else 0
            updated = True
        except Exception:
            pass

    elif command.startswith('c1x:'):
        # Ytimen 1 jaksot pim:1:n esiuutossa ja bim:1:n uutossa (EXPRESSO-C1-JAKSOT vaiheet 3-4, TILAUS-O): 1 = ydin 1
        # nayttee ja kaantaa pumppureleen jonosta, 0 = vanha polku. bim:0:n vanha uuttosilmukka ei kayta sita.
        # RAM only, oletus 1 (classes.BrewData, kayttaja 20.10.2026): uudelleenkaynnistys ja flash palauttavat c1x:1:n.
        try:
            brew_data.eu_c1x = 1 if int(_float_arg(command)) == 1 else 0
            updated = True
        except Exception:
            pass

    elif command.startswith('pip:'):
        try:
            brew_data.set_pre_infusion_pressure(_float_arg(command))
            updated = True
        except Exception:
            pass

    elif command.startswith('bp:'):
        try:
            brew_data.set_brew_pressure(_float_arg(command))
            updated = True
        except Exception:
            pass

    elif command.startswith('brt:'):
        # Radius of the corner between the brew ramp and the hold, bars (T65)
        try:
            brew_data.set_brew_round_time(_float_arg(command))
            updated = True
        except Exception:
            pass

    elif command.startswith('wrise:'):
        # How much the tray may gain during a single test shot, 0 = off (18.9.2026)
        try:
            brew_data.set_weight_rise_limit(_float_arg(command))
            updated = True
        except Exception:
            pass

    elif command.startswith('fwin:'):
        # Flow window in ms (18.9.2026): the whole latency/noise trade-off of the flow reading, see
        # scale.FLOW_WINDOW_MS. A measurement knob, not a limit, so it is not persisted and the
        # default returns on every boot.
        try:
            brew_data.set_flow_window_ms(_float_arg(command))
        except Exception:
            pass

    elif command.startswith('fmode:'):
        # Outer flow cascade on/off (VIRTAUSSAATO, 18.9.2026), runtime-only like fwin: — not
        # persisted, so the device is always in pressure control after a boot or a flash.
        arg = command[len('fmode:'):]
        if arg == 'on':
            brew_data.set_flow_mode(True)
        elif arg == 'off':
            brew_data.set_flow_mode(False)
        else:
            brew_data.command_known = False
            return updated

    elif command.startswith('fset:'):
        # Flow target g/s, runtime-only like fmode: (see above).
        try:
            brew_data.set_flow_target(_float_arg(command))
        except Exception:
            pass

    elif command.startswith('pcapmax:'):
        # Raakapaineen katkaisukatto (kswp/pcap/pstep/pgap/plen-ajot), pcapmax:<bar> rajattuna 6,0-11,0.
        # RAM only: uudelleenkaynnistys ja flash palauttavat oletuksen 10,0. Kuittaus PCAPMAX=<bar>.
        try:
            print('PCAPMAX=%.2f' % set_pcap_cap(_float_arg(command)))
        except Exception:
            pass

    elif command.startswith('wmax:'):
        # Drip-tray weight limit in grams for TEST SHOTS only, 0 = off (18.9.2026). Persisted since
        # devsafe12: the limits are only read on the tshot path, so they cannot leak into normal use,
        # and not persisting them meant the guard was silently off after every boot and flash.
        try:
            brew_data.set_weight_limit(_float_arg(command))
            updated = True
        except Exception:
            pass

    elif command == 'devt:on' or command == 'devt:off':
        # Dev mode (18.12.2026): RAM only, off after boot. Enables bt:off and bt 40-110 without saving.
        brew_data.set_dev_mode(command == 'devt:on')
        updated = True

    elif command == 'bt:off' or command == 'bt:on':
        # bt:off = heater held off (dev mode only); bt:on = heating resumes at the current bt
        try:
            brew_data.set_brew_off(command == 'bt:off')
            updated = True
        except Exception:
            pass

    elif command.startswith('bt:'):
        try:
            brew_data.set_brew_temperature(_float_arg(command))
            updated = True
        except Exception:
            pass

    elif command.startswith('steam:'):
        try:
            brew_data.set_steam_temperature(_float_arg(command))
            updated = True
        except Exception:
            pass

    elif command.startswith('stmax:') or command.startswith('stm:'):
        try:
            brew_data.set_steam_temperature_max(_float_arg(command))
            updated = True
        except Exception:
            pass

    elif command.startswith('svt:') or command.startswith('spl:') or command.startswith('spmin:'):
        try:
            brew_data.set_steam_valve_trigger(_float_arg(command))
            updated = True
        except Exception:
            pass

    elif command.startswith('svr:') or command.startswith('svrel:'):
        try:
            brew_data.set_steam_valve_release(_float_arg(command))
            updated = True
        except Exception:
            pass

    elif command.startswith('sph:') or command.startswith('spmax:'):
        try:
            brew_data.set_steam_pressure_high(_float_arg(command))
            updated = True
        except Exception:
            pass

    elif command.startswith('stby:'):
        # Standby (VALMIUSTILA):
        # stby:on = siirry valmiustilaan heti
        # stby:wake / stby:off = herää valmiustilasta heti (äpin herätysnappi)
        # stby:start:<min> / stby:boot:<min> = valmiustila-aika käynnistyksen jälkeen (1h - 4h, wake=False)
        # stby:brew:<min> = valmiustila-aika uuton / höyrytyksen jälkeen (15min - 2h, wake=False)
        # stby:<min> = yleinen / uuttoajan asetus (yhteensopivuus, wake=False)
        arg = command[len('stby:'):]
        try:
            if arg == 'on':
                brew_data.standby = True
                wake = False
                print('STBY_ON idle_s=0 target=%s' % min(brew_data.brew_temperature, brew_data.standby_temperature))
                stby_report = True
            elif arg in ('off', 'wake'):
                wake = True
                updated = True
                stby_report = True
            elif arg.startswith('start:') or arg.startswith('boot:'):
                sub = arg.split(':', 1)[1]
                minutes = min(240.0, max(0.0, float(sub)))
                brew_data.standby_startup_timeout_ms = int(minutes * 60000)
                wake = False
                stby_startup_report = True
            elif arg.startswith('brew:'):
                sub = arg.split(':', 1)[1]
                minutes = min(240.0, max(0.0, float(sub)))
                brew_data.standby_brew_timeout_ms = int(minutes * 60000)
                brew_data.standby_timeout_ms = brew_data.standby_brew_timeout_ms
                wake = False
                stby_report = True
            else:
                minutes = min(240.0, max(0.0, float(arg)))
                brew_data.standby_brew_timeout_ms = int(minutes * 60000)
                brew_data.standby_timeout_ms = brew_data.standby_brew_timeout_ms
                wake = False
                stby_report = True
            updated = True
        except Exception:
            stby_report = True

    elif command == 'stby?':
        stby_startup_min = getattr(brew_data, 'standby_startup_timeout_ms', 120 * 60000) // 60000
        stby_brew_min = getattr(brew_data, 'standby_brew_timeout_ms', getattr(brew_data, 'standby_timeout_ms', 30 * 60000)) // 60000
        print('STBY startup_min=%d brew_min=%d has_brewed=%d standby=%d target=%s' % (
            stby_startup_min, stby_brew_min,
            1 if getattr(brew_data, 'has_brewed', False) else 0,
            1 if brew_data.standby else 0,
            brew_data.get_target_temperature()))

    elif command.startswith('stbt:'):
        # Standby temperature (EXPRESSO-IOS valmiustila, 6.10.2026): stbt:<C 60-95> replaces the fixed 90 C;
        # the IDLE target in standby stays min(brew, stbt). RAM only like stby: the app resends it after
        # every connect, so it is not activity - a reconnect must not wake the boiler from standby.
        try:
            brew_data.standby_temperature = int(min(95.0, max(60.0, float(command[len('stbt:'):]))))
            updated = True
            wake = False
        except Exception:
            pass
        print('STBT temp=%d standby=%d target=%s' % (
            brew_data.standby_temperature, 1 if brew_data.standby else 0, brew_data.get_target_temperature()))

    elif command == 'heat?':
        # Heater guard state (V-154-SYY, 6.10.2026): the measured boiler reading and the no-rise latch.
        # Read-only, so not activity: the stby report's temp= was the target and misled the 6.10. check.
        guard = brew_data.relay_guard
        print(guard.heat_status(guard.utime.ticks_ms()))

    elif command in ('heat:on', 'heat:off'):
        brew_data.set_heat_off(command == 'heat:off')
        updated = True
        print('HEAT_OFF %d' % (1 if brew_data.get_heat_off() else 0))

    elif command.startswith('peq:'):
        arg = command[len('peq:'):].strip().lower()
        if arg in ('0', 'off', 'false'):
            if hasattr(brew_data, 'set_idle_pressure_equalize_mode'):
                brew_data.set_idle_pressure_equalize_mode(False)
            else:
                brew_data.idle_pressure_equalize_flag = False
            updated = True
            print('PEQ disabled')
        elif arg in ('1', 'on', 'true'):
            if hasattr(brew_data, 'set_idle_pressure_equalize_mode'):
                brew_data.set_idle_pressure_equalize_mode(True)
            else:
                brew_data.idle_pressure_equalize_flag = True
            updated = True
            print('PEQ enabled')
        else:
            print('PEQ unknown %s' % arg)

    elif command == 'peq?':
        p = getattr(brew_data, 'pressure', None)
        last = getattr(brew_data, 'last_pressure_equalize_ms', None)
        last_s = 'never' if last is None else ('%d' % (brew_data.utime.ticks_diff(brew_data.utime.ticks_ms(), last) // 1000))
        print('PEQ enabled=%d p=%s th=%.1f int_s=%d last_s=%s' % (
            1 if getattr(brew_data, 'idle_pressure_equalize_flag', False) else 0,
            p,
            getattr(brew_data, 'idle_pressure_equalize_threshold', 0.5),
            getattr(brew_data, 'idle_pressure_equalize_interval_ms', 30000) // 1000,
            last_s))

    elif command in ('ts?', 'thermal?'):
        th = getattr(brew_data, 'thermostat', None)
        ts = getattr(brew_data, 'get_thermal_stability', lambda: -10.0)()
        p0 = getattr(th, 'ts_p0', 0.045)
        pi_i = getattr(th, 'pi_i', 0.05)
        print('TS val=%.1f p0=%.3f pi_i=%.3f' % (ts, p0, pi_i))

    elif command.startswith('ts:p0:'):
        sub = command[6:]
        th = getattr(brew_data, 'thermostat', None)
        if th is not None:
            try:
                val = float(sub)
                th.ts_p0 = val
                th._ts_save()
                th._update_ts()
                print('TS_P0 ok=%.3f' % val)
            except Exception as e:
                print('TS_P0 err %r' % e)
        else:
            print('TS_P0 no_thermostat')

    # App protocol of the August firmware (EXPRESSO-UUTTOLOKI, 5.10.2026). The app sends these on every connect;
    # none sets updated, so none counts as activity or leaves standby. bluetooth_handler acts on the flags.
    elif command in ('sync', 'get:settings', 'settings?'):
        brew_data.settings_requested = True

    elif command in ('brew_log?', 'brew_log:get'):
        # Resend the pending shot from its meta frame; nothing pending = nothing to do
        if brew_data.pending_brew_log is not None:
            brew_data.brew_log_tx_reset = True
            brew_data.brew_log_send_requested = True
        print('BREW_LOG resend %s' % ('id=%s' % brew_data.pending_brew_log['id'] if brew_data.pending_brew_log
                                      else 'none pending'))

    elif command.startswith('brew_log:ack'):
        # brew_log:ack:<id> clears only the log it names (V-4904): a late ack must not remove the next shot.
        # brew_store.BrewQueue removes the file and loads the next log at rest.
        ack_id = command[len('brew_log:ack:'):]
        log = brew_data.pending_brew_log
        if log is not None and ack_id == str(log['id']):
            brew_data.pending_brew_log = None
            brew_data.brew_log_acked = log['id']
            brew_data.brew_log_send_requested = False
            brew_data.brew_log_tx_reset = True
            print('BREW_LOG ack id=%s' % ack_id)
        else:
            print('BREW_LOG ack ignored id=%s' % ack_id)

    else:
        # Unknown command: the caller must be able to tell. main.py printed CMD_OK for every line it
        # read, so a typo or a command missing from the flashed firmware acknowledged exactly like a
        # real one - that is how wrise:40 was silently ignored on 18.9.2026 while a test shot ran on
        # without its limit.
        brew_data.command_known = False
        return updated
    brew_data.command_known = True
    if updated and wake:
        import utime    # lazy: smokes import this module without a fake clock
        brew_data.note_activity(utime.ticks_ms(), 'app')
    if stby_startup_report:
        print('STBY startup_min=%d standby=%d target=%s' % (
            brew_data.standby_startup_timeout_ms // 60000, 1 if brew_data.standby else 0, brew_data.get_target_temperature()))
    elif stby_report:
        print('STBY timeout_min=%d standby=%d target=%s' % (
            brew_data.standby_timeout_ms // 60000, 1 if brew_data.standby else 0, brew_data.get_target_temperature()))
    return updated
