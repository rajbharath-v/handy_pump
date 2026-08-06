"""
build_icon.py

One-time step: converts the company logo (frontend/img/logo.jpeg) into a
proper multi-resolution Windows .ico for the packaged .exe. PyInstaller's
--icon option needs a real .ico, not a .jpg/.png - Windows embeds several
sizes in one .ico so the right one gets used for the taskbar, the desktop
shortcut, File Explorer's "Details" view, etc.

Run once (from the project root):
    pip install pillow
    python build_icon.py

Re-run only if the logo image itself changes. icon.ico is what
PrecisionPumpControl.spec points PyInstaller's --icon at.
"""
from PIL import Image

SOURCE = "frontend/img/logo.jpeg"
OUTPUT = "icon.ico"
SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]

img = Image.open(SOURCE).convert("RGBA")
img.save(OUTPUT, format="ICO", sizes=SIZES)
print(f"Wrote {OUTPUT} ({len(SIZES)} sizes embedded) from {SOURCE}")
