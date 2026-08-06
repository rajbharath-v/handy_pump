# PrecisionPumpControl.spec
#
# Builds the single-file client-facing .exe for Precision Pump Control.
# Must be run on Windows (PyInstaller doesn't cross-compile - a Windows
# .exe has to be built on Windows). Run from the project root:
#
#     pyinstaller PrecisionPumpControl.spec --noconfirm
#
# Output: dist\Precision Pump Control.exe  (one file, hand that to the client)
#
# Why this isn't just `pyinstaller main.py --onefile --windowed --icon=...`:
#
# 1. main.py only adds backend/ to sys.path at RUNTIME
#    (sys.path.insert(0, ...)) so `from app import app` works in normal
#    dev. PyInstaller's static analysis can't see that - it has no idea
#    backend/app.py (or calculations.py/sim_pump.py/modbus_pump.py, which
#    app.py in turn imports) exist at all unless told where to look.
#    pathex=["backend"] below is that missing piece.
#
# 2. app.py serves the UI from FRONTEND_DIR = sys._MEIPASS / "frontend"
#    when frozen (already written that way - see the `if getattr(sys,
#    "frozen", False)` branch near the top of app.py). The frontend/ folder
#    has to actually be bundled as data, under that exact name, for that
#    lookup to find anything.
#
# 3. backend/settings.json is deliberately NOT bundled. It holds this dev
#    machine's own COM port, calibration factor, and saved recipes -
#    shipping it would mean every client's first launch silently inherits
#    settings that only make sense on this machine. app.py's
#    load_settings() creates a fresh default config on first run instead
#    (in %ProgramData%, not next to the .exe - see app.py) - that's the
#    correct behavior for a new install, so this spec just has to not get
#    in the way of it by bundling one. IMPORTANT: this also means a fresh
#    install's COM port starts BLANK - it does not inherit whatever port
#    was configured in dev or in a previous build. Go to Settings ->
#    Communication and select/save the real port after first launch, same
#    as any brand-new install would need to.
#
# 4. uvicorn, pymodbus, pywebview, and pyserial (imported as `serial` -
#    that's pymodbus's actual serial transport, a separate package from
#    pymodbus itself) all do some of their importing dynamically at
#    runtime (picking a protocol implementation, a serial framer, a GUI
#    backend, a platform-specific port-listing backend, etc.) -
#    PyInstaller's static analysis misses those on its own. This is the
#    single most common reason a PyInstaller FastAPI/uvicorn/pymodbus app
#    runs fine with `python main.py` in dev but the packaged .exe either
#    crashes on launch with a ModuleNotFoundError, or (pyserial
#    specifically) launches fine but can never actually open a COM port -
#    dev keeps working throughout because dev never goes through
#    PyInstaller's bundling at all. collect_all below pulls in everything
#    each package might need rather than guessing at individual
#    hidden-import names.

from PyInstaller.utils.hooks import collect_all

datas = [("frontend", "frontend")]
binaries = []
hiddenimports = []

for pkg in ("uvicorn", "pymodbus", "pywebview", "serial"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

a = Analysis(
    ["main.py"],
    pathex=["backend"],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="Precision Pump Control",
    icon="icon.ico",
    # Connection issue is resolved and confirmed working - console window
    # turned back off. Live output still goes to debug.log (see main.py)
    # either way, so nothing is lost for future debugging.
    console=False,
    # UPX shrinks the exe but is a well-known trigger for false-positive
    # Windows Defender/SmartScreen flags on unsigned binaries - not worth
    # it for something that's about to be handed to an external client.
    upx=False,
)
