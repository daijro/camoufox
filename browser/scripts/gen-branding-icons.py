#!/usr/bin/env python3
"""Regenerate the branding icons from the Camoucat mark.

Every icon in additions/browser/branding/camoucat/ that shows the product is
drawn from one SVG, browser/assets/CamoucatLogo.svg, at the sizes and in the
formats the build packages: the PNGs, the Windows .ico files and tiles, the
MSIX assets, the macOS .icns files and the Assets.xcassets app icon set. The
compiled Assets.car is not written here: actool runs only on macOS, so run
`make generate-assets-car` there afterwards.

    python3 scripts/gen-branding-icons.py [--svg <mark.svg>] [--out <branding dir>]

Needs Inkscape (to rasterise the SVG) and Pillow.

The icons pages can load (chrome://branding/content/) are Firefox's own, by
design (content/jar.mn), and the installer images, which no package ships,
are left alone.
"""

import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

BROWSER = Path(__file__).resolve().parent.parent
SVG = BROWSER / "assets" / "CamoucatLogo.svg"
OUT = BROWSER / "additions" / "browser" / "branding" / "camoucat"

# The mark is rendered once at this height and scaled down from there.
RENDER = 4096

# (file, (width, height), the share of the shorter side the mark fills).
# Icons fill almost all of their square; Windows tiles keep the padding the
# Start menu expects around a tile's logo.
APP = 0.94
TILE = 0.6
PNGS = [
    *[(f"default{n}.png", (n, n), APP) for n in (16, 22, 24, 32, 48, 64, 128, 256)],
    ("logo.png", (2026, 2026), APP),
    ("VisualElements_70.png", (126, 126), TILE),
    ("VisualElements_150.png", (270, 270), TILE),
    ("msix/Assets/LargeTile.scale-200.png", (620, 620), TILE),
    ("msix/Assets/SmallTile.scale-200.png", (142, 142), TILE),
    ("msix/Assets/Square150x150Logo.scale-200.png", (300, 300), TILE),
    ("msix/Assets/Wide310x150Logo.scale-200.png", (620, 300), TILE),
    ("msix/Assets/Square44x44Logo.scale-200.png", (88, 88), APP),
    ("msix/Assets/Square44x44Logo.targetsize-256.png", (256, 256), APP),
    ("msix/Assets/Square44x44Logo.altform-unplated_targetsize-256.png", (256, 256), APP),
    ("msix/Assets/Square44x44Logo.altform-lightunplated_targetsize-256.png", (256, 256), APP),
    ("msix/Assets/StoreLogo.scale-200.png", (100, 100), APP),
]
# The app icon set: point size and scale, as Contents.json lists them.
XCASSETS = [(n, s) for n in (16, 32, 128, 256, 512) for s in (1, 2)]
ICO_SIZES = {"firefox.ico": (256, 128, 64, 48, 32, 16), "firefox64.ico": (256, 128, 64, 48, 32, 16)}
DOCUMENT_ICO_SIZES = (16, 32, 48, 256)


def render(svg: Path) -> Image.Image:
    """The mark as RGBA, cropped to what it draws."""
    with tempfile.TemporaryDirectory() as tmp:
        png = Path(tmp) / "mark.png"
        subprocess.run(["inkscape", str(svg), "--export-type=png", f"--export-filename={png}",
                        f"--export-height={RENDER}"], check=True, capture_output=True)
        mark = Image.open(png).convert("RGBA")
    return mark.crop(mark.getbbox())


def fit(mark: Image.Image, size, fill: float) -> Image.Image:
    """`mark` centred on a transparent canvas of `size`, filling `fill` of its shorter side."""
    w, h = size
    box = fill * min(w, h)
    scale = box / max(mark.size)
    scaled = mark.resize((max(1, round(mark.width * scale)), max(1, round(mark.height * scale))),
                         Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", size, (0, 0, 0, 0))
    canvas.alpha_composite(scaled, ((w - scaled.width) // 2, (h - scaled.height) // 2))
    return canvas


def document(mark: Image.Image, n: int) -> Image.Image:
    """A file-type icon: a white page with a folded corner, the mark on it."""
    big = 1024
    page = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(page)
    left, right, top, bottom, fold = 160, 864, 40, 984, 220
    outline = (120, 120, 120, 255)
    draw.polygon([(left, top), (right - fold, top), (right, top + fold), (right, bottom), (left, bottom)],
                 fill=(255, 255, 255, 255), outline=outline, width=16)
    draw.polygon([(right - fold, top), (right - fold, top + fold), (right, top + fold)],
                 fill=(225, 225, 225, 255), outline=outline, width=16)
    logo = fit(mark, (right - left, right - left), 0.7)
    page.alpha_composite(logo, (left, (top + bottom - logo.height) // 2 + 40))
    return page.resize((n, n), Image.Resampling.LANCZOS)


def save_ico(path: Path, images) -> None:
    images = sorted(images, key=lambda im: -im.width)
    images[0].save(path, format="ICO", sizes=[im.size for im in images], append_images=images[1:])


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--svg", type=Path, default=SVG)
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args()
    if not shutil.which("inkscape"):
        raise SystemExit("inkscape is not on PATH; it rasterises the SVG")
    mark = render(args.svg)
    out = args.out

    for name, size, fill in PNGS:
        fit(mark, size, fill).save(out / name, optimize=True)
    for name, sizes in ICO_SIZES.items():
        save_ico(out / name, [fit(mark, (n, n), APP) for n in sizes])
    fit(mark, (1024, 1024), APP).save(out / "firefox.icns", format="ICNS")

    save_ico(out / "document.ico", [document(mark, n) for n in DOCUMENT_ICO_SIZES])
    document(mark, 1024).save(out / "document.icns", format="ICNS")
    document(mark, 44).save(out / "msix" / "Assets" / "Document44x44.png", optimize=True)

    icons = out / "Assets.xcassets" / "AppIcon.appiconset"
    for n, s in XCASSETS:
        suffix = "@2x" if s == 2 else ""
        fit(mark, (n * s, n * s), APP).save(icons / f"icon_{n}x{n}{suffix}.png", optimize=True)
    print(f"wrote the icons in {out}; compile Assets.car on macOS with `make generate-assets-car`")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
