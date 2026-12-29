# ============================================================================
# DESCALING PROGRAMME, CITRIC ACID (huoltotoiminnot, käyttäjä 23.9.2026)
# ============================================================================
# Three phases, each with its own tank fill: ACID (short pulses, long soaks), RINSE_1, RINSE_2.
# No portafilter, a vessel under the group. The steam wand path is not descaled.
#
# Start: command 'descale' (or 'descale:rinse' to rinse only). The command alone never starts the
# pump: every phase waits until the brew switch has been off and is then turned on, so somebody is at
# the machine and has filled the tank. Brew switch off during a phase = abort at once.
# The boiler is kept at DESCALE_TEMP_C: in hot water citric acid can deposit calcium citrate. A hotter boiler first
# cools by itself to ACID_MAX_C (mode DESCALE_COOL, slow blink); only then does the acid phase ask for the switch.
#
# acid_left is kept in a file from the first acid pulse until the last rinse is complete, so an abort
# or a power cut cannot hide that acid is still in the boiler; 'descale' then goes straight to rinsing. While it is
# set, main.py prints ACID_LEFT at boot, blinks the brew LED and starts no backflush, shot or hot water.
#
# NOT MEASURED ON THE MACHINE: pulse lengths, counts and the volume they take. The firmware cannot see
# an empty tank here, so check on the first run that a phase uses less than one tank.
# ============================================================================
from acidflag import STATE_FILE, load_acid_left, save_acid_left
from relayguard import pump_then_solenoid_off

DESCALE_TEMP_C     = 50       # classes.get_target_temperature, modes DESCALE_*
ACID_MAX_C         = 55       # no acid into a boiler hotter than this; a failed sensor reads 200
COOL_TIMEOUT_MS    = 7200000  # cooling from the brew temperature; the rate is not measured
BLOCKED_BAR        = 6.0      # an open group stays near 0 bar: a blind filter or a blockage
CONFIRM_TIMEOUT_MS = 600000   # waiting for the brew switch before a phase
STEP_MS            = 50

# name, pulses, pump on ms, pause ms. A pause must exceed relayguard.PUMP_RUN_GAP_MS (5 s),
# otherwise the guard counts the pulses as one run and cuts it at 180 s.
ACID   = ('ACID',    10, 12000, 120000)
RINSES = (('RINSE_1', 15, 12000, 8000),
          ('RINSE_2', 15, 12000, 8000))


async def descale_run(brew_data, thermostat, utime, asyncio, rinse_only=False, path=STATE_FILE):
    """Runs the programme and returns the end reason: 'done', 'switch', 'timeout', 'blocked', 'hot' (the boiler
    did not cool), 'pump' (relay guard), 'devsafe' or 'state' (the acid flag could not be saved)."""
    RELAY_PUMP, RELAY_SOLENOID, RELAY_HEATER = brew_data.get_relays()
    SWITCH_BREW = brew_data.get_switches()[0]
    LED_BREW = brew_data.get_leds()[0]
    last_read = None

    async def step():
        # Temperature at least once a second: the relay guard cuts the heater on a stale reading
        nonlocal last_read
        now = utime.ticks_ms()
        if last_read is None or utime.ticks_diff(now, last_read) >= 1000:
            brew_data.get_boiler_temperature()
            last_read = now
        thermostat.run()
        await asyncio.sleep_ms(STEP_MS)

    async def cool():
        brew_data.set_mode('DESCALE_COOL')
        print('DESCALE_COOL temp=%.1f max=%d' % (brew_data.get_boiler_temperature(), ACID_MAX_C))
        start = utime.ticks_ms()
        while brew_data.boiler_temperature > ACID_MAX_C:
            now = utime.ticks_ms()
            if brew_data.dev_safe:
                return 'devsafe'
            if utime.ticks_diff(now, start) >= COOL_TIMEOUT_MS:
                return 'hot'
            LED_BREW.value((now // 2000) % 2)
            await step()
        return None

    async def confirm():
        start = utime.ticks_ms()
        seen_off = False
        while True:
            now = utime.ticks_ms()
            if brew_data.dev_safe:
                return 'devsafe'
            if not SWITCH_BREW.value():
                seen_off = True
            elif seen_off:
                LED_BREW.value(1)
                return None
            if utime.ticks_diff(now, start) >= CONFIRM_TIMEOUT_MS:
                return 'timeout'
            LED_BREW.value((now // 300) % 2)
            await step()

    async def hold(ms, pumping):
        start = utime.ticks_ms()
        while utime.ticks_diff(utime.ticks_ms(), start) < ms:
            if brew_data.dev_safe:
                return 'devsafe'
            if not SWITCH_BREW.value():
                return 'switch'
            if pumping:
                if brew_data.get_pressure() >= BLOCKED_BAR:
                    return 'blocked'
                if not RELAY_PUMP.value():
                    return 'pump'
            await step()
        return None

    async def phase(name, pulses, on_ms, pause_ms):
        if name == ACID[0]:
            reason = await cool()
            if reason:
                return reason
        brew_data.set_mode('DESCALE_WAIT_' + name)
        print('DESCALE_WAIT phase=%s' % name)
        reason = await confirm()
        if reason:
            return reason
        if name == ACID[0]:
            try:
                save_acid_left(True, path)
                brew_data.acid_left = True
            except OSError:
                return 'state'
        brew_data.set_mode('DESCALE_' + name)
        for i in range(pulses):
            print('DESCALE_PULSE phase=%s n=%d/%d' % (name, i + 1, pulses))
            RELAY_SOLENOID.value(1)
            RELAY_PUMP.value(1)
            try:
                reason = await hold(on_ms, True)
            finally:
                pump_then_solenoid_off(RELAY_PUMP, RELAY_SOLENOID, utime)
            reason = reason or await hold(pause_ms, False)
            if reason:
                return reason
        return None

    phases = RINSES if rinse_only or load_acid_left(path) else (ACID,) + RINSES
    reason = None
    try:
        for p in phases:
            reason = await phase(*p)
            if reason:
                break
        else:
            save_acid_left(False, path)
            brew_data.acid_left = False
            reason = 'done'
        brew_data.set_mode('DESCALE_END')
        print('DESCALE_END reason=%s acid_left=%d' % (reason, load_acid_left(path)))
        # The main loop would start a shot from a brew switch that is still on
        while SWITCH_BREW.value():
            await step()
    finally:
        pump_then_solenoid_off(RELAY_PUMP, RELAY_SOLENOID, utime)
        RELAY_HEATER.value(0)
        LED_BREW.value(0)
        brew_data.set_mode('IDLE')
    return reason
