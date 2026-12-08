r"""
A redirect is followed when the server resets its HTTP/2 stream with NO_ERROR
in place of ending it (#1173).

Some balancers answer a large upload with the response headers alone (HEADERS
with END_HEADERS and no END_STREAM) and then RST_STREAM(NO_ERROR). Yandex
Cloud's sign-in check does for any POST body over about 63 KB, which is what a
Linux identity with speech-dispatcher's voices posts there. Chromium ends such
a stream as an empty response (SpdyStream::OnClose) and follows the redirect.
Firefox failed it with NS_ERROR_NET_INTERRUPT while the headers were still on
their way to the channel, so the redirect was lost and the page was "The
connection was interrupted".

http2-rst-no-error-after-headers.patch ends a stream reset with NO_ERROR after
a whole header block and before any body as if END_STREAM had come there: an
empty response.

The guard posts an 80 KB form to a local HTTP/2 server that writes each answer
in one piece, as the balancer does, once the request has ended.

What PASS means: a 302 sent whole is followed (the guard's own control); a 302
followed by RST_STREAM(NO_ERROR) is followed; and the rest is stock Firefox's:
RST_STREAM(NO_ERROR) with no headers and a 302 followed by RST_STREAM(CANCEL)
fail the load with NS_ERROR_NET_INTERRUPT, and a 200 reset with NO_ERROR after
some of its body fails it with NS_ERROR_NET_PARTIAL_TRANSFER. In every case
the server receives the form once: no answer makes the browser post it again.

    python browser/tests/playwright/patches/http2-reset-after-headers.py
"""

import http.server
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import launch_kwargs  # noqa: E402

PREFACE = b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n"
DATA, HEADERS, RST_STREAM, SETTINGS, PING, GOAWAY, WINDOW_UPDATE, CONTINUATION = 0, 1, 3, 4, 6, 7, 8, 9
END_STREAM, ACK, END_HEADERS = 0x1, 0x1, 0x4
NO_ERROR, CANCEL = 0, 8
WINDOW = 1 << 20  # the whole body fits the stream's and the connection's window
BODY = 80_000

# case: (the frames after the request, how the load is to fail; None: the redirect is followed)
CASES = {
    "302 with END_STREAM": (lambda found, ok: [(HEADERS, END_HEADERS | END_STREAM, found)], None),
    "302, then RST_STREAM(NO_ERROR)": (
        lambda found, ok: [(HEADERS, END_HEADERS, found), (RST_STREAM, 0, struct.pack(">I", NO_ERROR))], None),
    "RST_STREAM(NO_ERROR), no headers": (
        lambda found, ok: [(RST_STREAM, 0, struct.pack(">I", NO_ERROR))], "NS_ERROR_NET_INTERRUPT"),
    "302, then RST_STREAM(CANCEL)": (
        lambda found, ok: [(HEADERS, END_HEADERS, found), (RST_STREAM, 0, struct.pack(">I", CANCEL))],
        "NS_ERROR_NET_INTERRUPT"),
    "200, 10 bytes of DATA, then RST_STREAM(NO_ERROR)": (
        lambda found, ok: [(HEADERS, END_HEADERS, ok), (DATA, 0, b"<p>ten</p>"),
                           (RST_STREAM, 0, struct.pack(">I", NO_ERROR))], "NS_ERROR_NET_PARTIAL_TRANSFER"),
}


def frame(kind, flags, stream, payload=b""):
    return len(payload).to_bytes(3, "big") + bytes([kind, flags]) + struct.pack(">I", stream) + payload


def literal(name, value):
    """One HPACK field: a literal never indexed, neither string Huffman-coded."""
    return b"\x00" + bytes([len(name)]) + name + bytes([len(value)]) + value


def read(conn, size):
    data = b""
    while len(data) < size:
        chunk = conn.recv(size - len(data))
        if not chunk:
            raise EOFError
        data += chunk
    return data


class ResetServer:
    """HTTP/2 over TLS, one answer: every request gets `answer`'s frames in one write once it has ended. `bodies`
    holds each request's body size."""

    def __init__(self, tls, answer, location):
        self.answer, self.bodies = answer, []
        self.found = literal(b":status", b"302") + literal(b"location", location.encode())
        self.ok = b"\x88" + literal(b"content-type", b"text/html")  # :status 200 is the static table's entry 8
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.port = self.sock.getsockname()[1]
        self.tls = tls
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            raw, _ = self.sock.accept()
            threading.Thread(target=self._serve, args=(raw,), daemon=True).start()

    def _serve(self, conn):
        try:
            conn = self.tls.wrap_socket(conn, server_side=True)
            if read(conn, len(PREFACE)) != PREFACE:
                return
            conn.sendall(frame(SETTINGS, 0, 0, struct.pack(">HI", 4, WINDOW))
                         + frame(WINDOW_UPDATE, 0, 0, struct.pack(">I", WINDOW)))
            sizes, ending = {}, set()
            while True:
                head = read(conn, 9)
                length, kind, flags = int.from_bytes(head[:3], "big"), head[3], head[4]
                stream = int.from_bytes(head[5:], "big") & 0x7FFFFFFF
                read(conn, length)
                if kind == SETTINGS and not flags & ACK:
                    conn.sendall(frame(SETTINGS, ACK, 0))
                elif kind == PING and not flags & ACK:
                    conn.sendall(frame(PING, ACK, 0, bytes(8)))
                elif kind == GOAWAY:
                    return
                elif kind in (DATA, HEADERS, CONTINUATION):
                    if kind == DATA:
                        sizes[stream] = sizes.get(stream, 0) + length
                    if kind != CONTINUATION and flags & END_STREAM:
                        ending.add(stream)
                    # A request ends with END_STREAM, and after HEADERS only once its header block has ended too.
                    if stream in ending and (kind == DATA or flags & END_HEADERS):
                        ending.discard(stream)
                        self.bodies.append(sizes.pop(stream, 0))
                        conn.sendall(b"".join(frame(k, f, stream, p) for k, f, p in self.answer(self.found, self.ok)))
        except (OSError, EOFError):
            pass
        finally:
            conn.close()


class Pages(http.server.BaseHTTPRequestHandler):
    """/form?<port> posts BODY bytes to the HTTP/2 server on that port; any other path is where it redirects to."""

    def do_GET(self):
        path, _, port = self.path.partition("?")
        body = "<!doctype html><title>landed</title>"
        if path == "/form":
            body = (f'<!doctype html><form method="post" action="https://127.0.0.1:{port}/">'
                    f'<input type="hidden" name="field" value="{"A" * BODY}"></form>')
        body = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def post(context, base, port):
    """Submit the form to `port` from a page of its own: (whether the page landed where the redirect leads, how the
    POST failed). Both ends are waited for: the landing page, or the browser's error page at the form's address with
    the failure reported. The error page arrives after the failure, so a page shared by the cases would have it cut
    into the next case's first load."""
    page = context.new_page()
    failures = []
    page.on("requestfailed", lambda request: request.method == "POST" and failures.append(request.failure))
    landed, failed = f"{base}/landed", f"https://127.0.0.1:{port}/"
    try:
        page.goto(f"{base}/form?{port}")
        page.evaluate("document.forms[0].submit()")
        deadline = time.monotonic() + 30
        while page.url != landed and not (page.url == failed and failures) and time.monotonic() < deadline:
            page.wait_for_timeout(100)
        return page.url == landed, list(failures)
    finally:
        page.close()


def main() -> int:
    from camoufox.sync_api import Camoufox

    tmp = Path(tempfile.mkdtemp())
    key, cert = tmp / "key.pem", tmp / "cert.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
                    "-out", str(cert), "-days", "1", "-subj", "/CN=127.0.0.1",
                    "-addext", "subjectAltName=IP:127.0.0.1"], check=True, capture_output=True)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    tls.set_alpn_protocols(["h2"])
    pages = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pages)
    threading.Thread(target=pages.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{pages.server_port}"
    servers = {case: ResetServer(tls, answer, f"{base}/landed") for case, (answer, _) in CASES.items()}

    results = {}
    with Camoufox(**launch_kwargs(i_know_what_im_doing=True)) as browser:
        context = browser.new_context(ignore_https_errors=True)
        for case, server in servers.items():
            results[case] = post(context, base, server.port)
        context.close()

    failed = False
    for case, (landed, failures) in results.items():
        failure = CASES[case][1]
        # The form, sent whole and never a second time. A request without a body is the browser asking for the icon
        # of a document it was given.
        posts = [size for size in servers[case].bodies if size]
        once = len(posts) == 1 and posts[0] > BODY
        ok = once and (landed and not failures if failure is None else not landed and failures == [failure])
        failed |= not ok
        print(f"  {case}: form posts={posts}, redirect followed={landed}, failures={failures}; "
              f"expected {'followed' if failure is None else failure}{'' if ok else '  <-- wrong'}")
    print("FAIL" if failed else "PASS")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
