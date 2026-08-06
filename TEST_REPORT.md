# Precision Pump Control — Full Project Test Report

**Date:** 2026-08-06
**Scope:** Full-project pass — backend (Python/FastAPI/Modbus), frontend (JS/HTML/CSS), calculation logic, and cross-file consistency between them.

## How this was done

No code execution was possible in this session (the sandbox was unavailable every time it was tried). Every finding below comes from reading the actual current files line by line, plus hand-worked arithmetic for every numeric claim — not assumption or memory. Two real, runnable pytest files are included in `backend/`; you'll need to run them yourself (instructions below).

## Delivered test files

- **`backend/test_calculations.py`** — 20 tests covering every function in `calculations.py` (flow rate, run time, volume, required RPM, suck-back time, calibration factor), including a round-trip check (required-RPM is the exact algebraic inverse of flow-rate) and every guard clause (zero/negative RPM, zero volume, unknown tube).
- **`backend/test_app_api.py`** — 33 tests against the real FastAPI app via `TestClient` + `SimPump` (never touches real hardware or your real `settings.json`): start/stop/speed clamping/direction, the full motor-lock state machine (Dashboard/Dispensing/Timing/Calibration mutual exclusion), Dispensing and Timing validation (including the exact "277 hours" bug this project fixed), calibration apply/reset, suck-back clamping, and the recipe CRUD roundtrip.

Run them with:
```
cd backend
pip install pytest httpx --break-system-packages
pytest test_calculations.py test_app_api.py -v
```
Run these two files explicitly — a bare `pytest` will also try to collect `test_connection.py`, which is a standalone hardware script, not a test suite, and will error.

## Bugs found and fixed this session

1. **Reverse direction wasn't a fill operation.** Animation and volume tracking used to treat Reverse like a suck-back/drain. Both directions now fill identically; only the rotor's spin and the direction readout differ.
2. **Direction control was Dashboard-only.** Dispensing, Timing, and Calibration each now have their own Forward/Reverse control, and suck-back always reverses relative to whichever direction *that specific run* actually used, not a hardcoded direction.
3. **CSS specificity bug** made the "pump disconnected" banner show permanently regardless of actual connection state (`.hidden` and `.danger-banner` had equal specificity, so whichever was declared later in the file won, every time). Fixed with `!important` on `.hidden`; confirmed this session that no other `.hidden` usage in the file has a competing rule that could still win.
4. **No cable-disconnect safety stop.** A lost connection now triggers a best-effort motor stop and flags any in-progress Dispensing/Timing/Calibration run to bail out immediately instead of finishing its timer and falsely reporting "Complete."
5. **Stale "Lost connection" status text** stuck around after the pump had actually reconnected — now clears on reconnect.
6. **Suck-Back angle field silently capped around 350** instead of the documented 0–360 (it relied on the browser's native `max` enforcement, which isn't reliable while typing in this webview). Fixed with an explicit JS clamp, matching the pattern Timing already used.
7. **Timing H/M/S fields** had the same class of typing bug, and lacked tap-friendly steppers. Both fixed — the fields stay fully typable, with small +/- buttons alongside.
8. **Dispensing had no thread-join on Stop→Start.** A fast enough Stop-then-Start could run two background threads against the pump at once. Now joins the previous thread first, matching how Timing already worked.
9. **`TimingRequest.rpm` had no speed clamp** — Dashboard and Calibration already clamped to `[0, MAX_RPM]`, Timing didn't. Added.
10. **`/api/calc/flow_rate` and `/api/calc/required_rpm`** raised a raw 500 on an unknown tube or zero seconds. Now return a clean `{"error": ...}`.
11. *(This pass)* **`modbus_pump.py`'s `_read_status_locked`** had dead code left over from an earlier edit — a stray no-op statement plus a duplicate connectivity check, with a local import that re-ran on every single status poll (every 150ms–2s in normal operation). Cleaned up: import moved to module level, duplicate check removed. No behavior change, small perf win in a hot path.
12. *(This pass)* **`test_app_api.py`'s cleanup fixture** only signaled leftover background threads to stop, never waited for them to actually exit. A dispensing test's thread can still be mid suck-back (a real, short `time.sleep`) when the next test starts, and both would be touching the same lock-free `SimPump` at once. Now joins both thread types before every test.

## Verified correct (re-checked fresh this pass, not just recalled from earlier)

- Every `document.getElementById` target in `app.js` exists exactly once in `index.html` — no typos, no duplicate IDs (confirmed via a full scan of every `id="..."` attribute in the file).
- Every `fetch`/`postJSON` call's URL and JSON body field names match an actual `app.py` route and Pydantic model, field-for-field (18 endpoints cross-checked by hand).
- HTML tag balance across the whole file — every `<div>`/`<section>` opened has exactly one matching close, checked by hand including the newer Timing stepper markup.
- No other CSS cascade-order conflicts of the same class as the disconnect-banner bug. The `!important` fix on `.hidden` structurally covers every current use of that class (`dashGrid`, all 5 tab panels, `settingsScreen`, `settingsSub`, `lockBanner`, `cableDangerBanner`) — nothing else in the stylesheet uses `!important` or higher specificity against it.
- `SimPump` has full method/attribute parity with the real `Pump` class — every method `app.py` calls on `pump` exists on both.
- `calculations.py`'s formulas, re-derived by hand against the actual current source.

## Flagged, not changed — your call

- **`/api/pump/stop` doesn't check `motor_lock`**, so it can stop the motor from outside whichever page currently "owns" it. That's arguably correct (Stop should always work, from anywhere) — but it means an external stop during an active Dispensing run isn't noticed by that run's own loop, which would still report "Complete" once its timer runs out even though the motor was actually stopped early by something else.
- **Common Mode's "Speed" field** is saved and displayed in the recipe table, but `applyRecipe()` in `app.js` never actually applies it to Dispensing (Dispensing always computes its own RPM from Volume ÷ Time). Either the field is vestigial or it was meant to do something that never got wired up.
- **Dashboard's "Bottle nearing full" warning box** exists in the HTML but is permanently hidden via inline `style="display:none"` and never touched by any JS. This looks intentional — the code comments explain there's no real capacity/sensor concept yet — not a bug, but flagging in case it was meant to be live.

## Not tested

Nothing that requires actual serial hardware or the pywebview shell — both test files run entirely against `SimPump`. Happy to write a manual on-hardware smoke-test checklist (start/stop/direction/speed against the real pump) if useful.
