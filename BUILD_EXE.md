# Building the client .exe

## Why you're running this yourself, not me

Two hard constraints, not just a limitation of this session:

1. **A Windows `.exe` has to be built on Windows.** PyInstaller doesn't cross-compile - it packages whatever Python/OS it's actually running on. There's no way to produce a real Windows executable from anywhere else.
2. Converting the logo to an icon needs to actually run Pillow, which needs a working Python environment - something I don't have in this session regardless.

So what's here is a ready-to-run build kit: three commands (or one double-click) on your own machine produce the finished `.exe`. Nothing about the app itself needed to change - `main.py`/`app.py` were already written to detect when they're running frozen and adjust their file paths accordingly.

## One-time setup

You need Python + pip on the Windows machine you're building on (doesn't have to be the client's machine - build once, hand over the resulting file).

## Build

Easiest: double-click **`build.bat`** in the project root.

Or run the three steps yourself from a Command Prompt in the project root:

```
pip install -r requirements.txt pyinstaller pillow
python build_icon.py
pyinstaller PrecisionPumpControl.spec --noconfirm
```

Output: **`dist\Precision Pump Control.exe`** - that one file is what you send to the client. Everything else in `dist\`/`build\` is intermediate junk you can ignore or delete.

## What's deliberately NOT in the exe

- **Your source code isn't readable.** It's compiled to bytecode and packed inside the exe - a casual look won't show anyone your Python. (Worth knowing honestly: this isn't the same as real code protection against someone determined to reverse-engineer a PyInstaller binary - tools for that exist. For "the client shouldn't casually see our code," which is what you asked for, this is the standard, sufficient approach.)
- **Your `backend/settings.json` isn't bundled**, on purpose. That file has your own COM port, calibration factor, and saved recipes on it. The exe creates a fresh, blank config the first time it runs on the client's machine, so the client starts clean and configures their own COM port from Settings.
- **That fresh config doesn't live next to the exe.** It's written to `C:\ProgramData\Precision Pump Control\pump.dat`, machine-wide (not tied to whichever Windows account is logged in), marked Hidden, and its contents are obfuscated - not readable as plain text even if someone finds it. Worth knowing honestly: this deters a non-technical operator from casually opening it and changing a number, it isn't real security against someone determined and technical - the app has to be able to decode it with no secret the client doesn't also have.
- Every stray/test script in the project (`s.py`, `t.py`, `read.py`, `start.py`, `backend/test_*.py`, `backend/check_status.py`, `frontend_mockups/`) never gets touched by the build - PyInstaller only bundles what `main.py` actually imports, plus the `frontend/` folder. None of that reaches the client.

## Before you actually hand it to a client - smoke test

Run the exe (ideally on a second machine, or at least a fresh folder, not the dev one) and check:

- Icon shows correctly - taskbar, and the file's icon in File Explorer (both should be the VISA logo, not the default Python/blank icon).
- Window title bar says "Precision Pump Control", no console/terminal window appears behind or alongside it.
- A brand-new `C:\ProgramData\Precision Pump Control\pump.dat` appears on first launch, with blank/default values (`"port": ""`, no recipes) - not your dev machine's COM9/recipes. It won't show in a normal Explorer window (Hidden attribute) - turn on "Show hidden items" in the View tab to confirm it's there. Opening it in Notepad should show an unreadable block of text, not readable JSON.
- With no pump physically attached, the app opens to a clean "No pump" / disconnected state rather than hanging or crashing - Dashboard, Settings > Communication > Check Connection, all still usable.
- Settings > Communication > Refresh actually lists the client's real COM ports once their USB-RS485 adapter is plugged in.
- If it's a machine that's never had this app on it before and launches noticeably slowly the very first time, that's expected (onefile builds self-extract on every launch) - `main.py` already waits up to ~30s for the server before opening the window specifically because of this.

If the exe fails to launch at all on a clean machine with a `ModuleNotFoundError`, that's almost always a missing hidden-import for whichever package it names - tell me which one and I'll add it to the `.spec` file's `collect_all(...)` list.
