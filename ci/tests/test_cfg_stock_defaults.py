"""Prefs camoucat.cfg must leave at Firefox's own value, because a page can tell."""

import re
from pathlib import Path

CFG = Path(__file__).resolve().parents[2] / "browser" / "settings" / "camoucat.cfg"


def test_reader_parse_on_load_stays_at_stock():
    # Stock Firefox checks every page for Reader View after its first paint, and
    # the check defines DOMRectList and HTMLParagraphElement on the page's
    # window. With it off, a page that lists its window's names finds another
    # order than in stock.
    assert not re.search(r"""[pP]ref\(\s*["']reader\.parse-on-load\.enabled["']""", CFG.read_text())
