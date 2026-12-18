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


def test_x86_movlps_and_movhps_move_their_own_half(tmp_path):
    # f(s, out, in, stride): rdi is s, rsi is out, rdx is in.
    out = _run(tmp_path, "x86toc.py", "X86EMU_STANDALONE", "f", [
        "vmovups\tymm1, ymmword ptr [rdi]",
        "vmovups\tymm2, ymmword ptr [rdi + 0x20]",
        "vmovlps\txmm1, xmm2, qword ptr [rdx]",
        "vmovups\tymmword ptr [rsi], ymm1",
        "movhps\tqword ptr [rsi + 0x20], xmm2",
        "ret",
    ], """int main(void) {
    unsigned long long s[8] = {0xaaaa, 0xbbbb, 0xcccc, 0xdddd, 0x1111, 0x2222, 0x3333, 0x4444};
    unsigned long long in = 0x9999, out[5];
    f((AVTXContext*)s, out, &in, 0);
    printf("%llx %llx %llx %llx %llx\\n", out[0], out[1], out[2], out[3], out[4]);
}""")
    # vmovlps: memory to the low half, the high half from xmm2, 255:128 cleared.
    assert out == ["9999", "2222", "0", "0", "2222"]
