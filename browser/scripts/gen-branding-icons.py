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

The logos the browser's own pages and windows show are written to ui/; the
wordmarks there are drawn by hand. The ones pages can load are Firefox's own, by
design (content/jar.mn), and the installer images, which no package ships,
are left alone.
"""

import argparse
import re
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
VIEWBOX = re.compile(r'viewBox="([^"]+)"')
# Firefox's own shapes: the mask of browser/themes/shared/icons/privateBrowsing.svg and
# the letters of browser/branding/official/content/document_pdf.svg.
MASK = "M15.931 5.479c-1.525-2.001-4.517-2.257-6.381-.545l-1.043.958-1.02 0-1.042-.958C4.581 3.223 1.589 3.478.064 5.479c-.197.78.108 3.66.28 4.113.347 1.83 1.842 3.206 3.635 3.206.895 0 1.706-.357 2.347-.929l.391-.334a1.936 1.936 0 0 1 2.511-.021l.586.486 0-.003c.617.497 1.375.801 2.203.801 1.792 0 3.288-1.376 3.635-3.206.172-.453.488-3.321.279-4.113zM6.232 8.452c-.427.482-1.088.792-1.832.792-.744 0-1.405-.31-1.832-.792a.693.693 0 0 1 0-.905c.427-.482 1.088-.792 1.832-.792.744 0 1.405.31 1.832.792a.693.693 0 0 1 0 .905zm7.2 0c-.427.482-1.088.792-1.832.792-.744 0-1.405-.31-1.832-.792a.693.693 0 0 1 0-.905c.427-.482 1.088-.792 1.832-.792.744 0 1.405.31 1.832.792a.693.693 0 0 1 0 .905z"
PDF = "M65.4878 194.342V213.441H53V158H72.5629C86.5327 158 93.5176 163.889 93.5176 175.668C93.5176 181.236 91.5072 185.746 87.4864 189.2C83.4913 192.628 78.1431 194.342 71.4417 194.342H65.4878ZM65.4878 167.588V184.87H70.3978C77.0477 184.87 80.3726 181.957 80.3726 176.132C80.3726 170.436 77.0477 167.588 70.3978 167.588H65.4878Z M107.767 213.441V158H127.407C147.099 158 156.945 167.008 156.945 185.025C156.945 193.659 154.251 200.554 148.864 205.709C143.503 210.864 136.351 213.441 127.407 213.441H107.767ZM120.255 168.168V203.312H126.441C131.853 203.312 136.093 201.688 139.16 198.44C142.253 195.193 143.8 190.772 143.8 185.179C143.8 179.896 142.266 175.746 139.199 172.73C136.158 169.689 131.879 168.168 126.363 168.168H120.255Z M203.051 168.624H183.488V182.233H201.466V192.362H183.488V213.897H171V158.456H203.051V168.624Z"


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


def draw(svg: str, size) -> Image.Image:
    """An SVG document as RGBA at `size`."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "drawing.svg"
        path.write_text(svg)
        png = path.with_suffix(".png")
        subprocess.run(["inkscape", str(path), "--export-type=png", f"--export-filename={png}",
                        f"--export-width={size[0]}", f"--export-height={size[1]}"], check=True, capture_output=True)
        return Image.open(png).convert("RGBA")


def private_logo(mark: Image.Image, n: int) -> Image.Image:
    """The private window's logo: Firefox's mask on a purple disc, the mark in its corner."""
    logo = draw(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 192 192"><circle cx="94" cy="94" r="90" '
                f'fill="#7a00cc"/><path transform="translate(22 22) scale(9)" fill="#fff" d="{MASK}"/></svg>', (n, n))
    badge = round(n * 0.5)
    ground = draw('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 2 2"><circle cx="1" cy="1" r=".98" '
                  'fill="#fff"/></svg>', (badge, badge))
    ground.alpha_composite(fit(mark, (badge, badge), 1))
    logo.alpha_composite(ground, (n - badge, n - badge))
    return logo


def about_image(mark: Image.Image, wordmark: str) -> Image.Image:
    """about.png: the mark over the wordmark on a dark ground."""
    image = draw('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 236"><path fill="#20123a" '
                 f'd="M0 0h300v236H0z"/><path transform="translate(70 178) scale(.446)" fill="#fff" d="{wordmark}"/></svg>',
                 (300, 236))
    image.alpha_composite(fit(mark, (144, 144), 1), (78, 24))
    return image.convert("RGB")


def pdf_icon(svg: str) -> str:
    """The PDF document icon: a page with the mark greyed behind the PDF label."""
    body = svg[svg.index(">", svg.index("<svg")) + 1:svg.rindex("</svg>")]
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256" viewBox="0 0 256 256" fill="none">
  <path d="M37.5 9.5 163.7 8.5 218.5 62.7V247.8h-181z" fill="#fafafa" stroke="#80808e" stroke-width="3"/>
  <g filter="grayscale(1)" opacity=".35"><svg x="70" y="36" width="116" height="116" viewBox="{VIEWBOX.search(svg)[1]}">{body}</svg></g>
  <path d="M28 136h200v100H28z" fill="#f00"/>
  <path d="{PDF}" fill="#fff"/>
</svg>
"""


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

    ui = out / "ui"
    svg = args.svg.read_text()
    for suffix, n in (("", 192), ("@2x", 384)):
        fit(mark, (n, n), 1).save(ui / f"about-logo{suffix}.png", optimize=True)
        private_logo(mark, n).save(ui / f"about-logo-private{suffix}.png", optimize=True)
    (ui / "about-logo.svg").write_text(svg)
    (ui / "document_pdf.svg").write_text(pdf_icon(svg))
    wordmark = re.search(r' d="([^"]+)"', (ui / "about-wordmark.svg").read_text())[1]
    about_image(mark, wordmark).save(ui / "about.png", optimize=True)

    icons = out / "Assets.xcassets" / "AppIcon.appiconset"
    for n, s in XCASSETS:
        suffix = "@2x" if s == 2 else ""
        fit(mark, (n * s, n * s), APP).save(icons / f"icon_{n}x{n}{suffix}.png", optimize=True)
    print(f"wrote the icons in {out}; compile Assets.car on macOS with `make generate-assets-car`")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
