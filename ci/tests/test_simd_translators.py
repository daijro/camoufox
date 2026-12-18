"""browser/scripts/a64toc.py and x86toc.py: a translated instruction computes
what the CPU it emulates would. Each test translates a few instructions,
compiles the C standalone and reads back what the function stored."""

import subprocess
import sys

from ci._util import BROWSER_ROOT


def _run(tmp_path, script, standalone, name, asm, main):
    """Translate `asm` (objdump lines of one function), link it with `main`
    and return what the program prints."""
    (tmp_path / "f.dis").write_text(f"0000000000000000 <{name}>:\n" + "".join(
        f"{4 * i:8x}:\t{line}\n" for i, line in enumerate(asm)))
    (tmp_path / "ro.hex").write_text("")
    c = subprocess.run([sys.executable, str(BROWSER_ROOT / "scripts" / script), "f.dis", "ro.hex"],
                       cwd=tmp_path, capture_output=True, text=True, check=True).stdout
    (tmp_path / "f.c").write_text(f"#define {standalone}\n{c}\n#include <stdio.h>\n{main}\n")
    subprocess.run(["cc", "-o", "f", "f.c"], cwd=tmp_path, check=True)
    return subprocess.run([tmp_path / "f"], capture_output=True, text=True, check=True).stdout.split()


def test_a64_add_and_sub_apply_an_immediates_shift(tmp_path):
    # f(s, out, in, stride): x1 is out, x3 is stride (0).
    out = _run(tmp_path, "a64toc.py", "NEONEMU_STANDALONE", "f_neon", [
        "add\tx0, x3, #0x1, lsl #12",
        "str\tx0, [x1]",
        "sub\tx0, x3, #0x2, lsl #12",
        "str\tx0, [x1, #0x8]",
        "ret",
    ], """int main(void) {
    long long out[2];
    f_neonemu(0, out, 0, 0);
    printf("%lld %lld\\n", out[0], out[1]);
}""")
    assert out == ["4096", "-8192"]
