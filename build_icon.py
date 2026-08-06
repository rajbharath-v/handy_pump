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
orig_size = img.size

# Pillow's ICO writer silently DROPS any requested size that's bigger than
# the source image itself instead of upscaling to it - logo.jpeg is
# smaller than 256x256 (and maybe smaller than 128x128 too), so those
# entries in SIZES were never actually written into icon.ico. Only the
# small sizes made it in, so Explorer/the taskbar has nothing bigger to
# show and displays one of those small icons un-scaled inside a much
# bigger tile - that's the "tiny logo floating in an empty box" look
# next to Word/Excel/PDF's icons, which fill their tiles edge to edge.
#
# Pad to a square canvas first (so a non-square source isn't stretched),
# then upscale to the largest requested size before calling save() - that
# way every size in SIZES actually gets embedded.
side = max(orig_size)
square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
square.paste(img, ((side - orig_size[0]) // 2, (side - orig_size[1]) // 2))

max_size = max(SIZES)
square = square.resize(max_size, Image.LANCZOS)

square.save(OUTPUT, format="ICO", sizes=SIZES)
print(f"Wrote {OUTPUT} ({len(SIZES)} sizes embedded) from {SOURCE} (source was {orig_size[0]}x{orig_size[1]})")
