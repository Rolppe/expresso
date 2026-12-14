"""Regressio UUTTO-STARVE-2026-12-14: pre_infusion_phased ei tuo moduuleja ytimen 1 virityksen (CX_ARMED) jalkeen.
Kylma tuonti viritetyn jonon aikana pysaytti ytimen 0 ~80 ms -> EU_STARVE bootin ensimmaisessa uutossa."""
import os, re, sys
src = open(os.path.join(os.path.dirname(__file__), "..", "pico", "functions.py")).read()
i = src.index("async def pre_infusion_phased(")
j = src.index("\nasync def ", i + 1) if "\nasync def " in src[i + 1:] else len(src)
j2 = src.find("\ndef ", i + 1)
body = src[i:min(j, j2) if j2 > 0 else j]
arm = body.index("cx[CL.CX_ARMED] = 1")
bad = [l.strip() for l in body[arm:].splitlines() if re.match(r"\s+(from \S+ )?import ", l)]
if bad:
    print("FAIL tuonti CX_ARMEDin jalkeen:", bad); sys.exit(1)
print("OK: ei tuonteja CX_ARMEDin jalkeen")
