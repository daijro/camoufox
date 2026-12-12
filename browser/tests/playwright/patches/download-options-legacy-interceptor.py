r"""
Browser.setDownloadOptions accepts Playwright's legacyInterceptor, and the
download it configures still lands on disk (#1103).

Playwright 1.65 sends downloadOptions.legacyInterceptor with every context.
Juggler checks parameters against the protocol schema and rejects unknown ones,
so a browser whose schema lacked the field failed every launch at its first
page: "Found property <root>.downloadOptions.legacyInterceptor ... which is not
described in this scheme".

The driver's Playwright ceiling decides which client CI installs, and a client
older than 1.65 never sends the field. So the guard speaks Juggler over the
pipe itself: it sets the download options with the field, false and then true,
on a context each, navigates a page of that context to an attachment, and
checks that the download is reported finished and that the file is in the
directory the options named.

    python browser/tests/playwright/patches/download-options-legacy-interceptor.py
"""

import fcntl
import http.server
import json
import os
import select
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import resolve_binary  # noqa: E402

BODY = b"camoufox download guard\n"
DEADLINE = 60


class _Attachment(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Disposition", 'attachment; filename="guard.txt"')
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()
        self.wfile.write(BODY)


class Juggler:
    """Juggler on the browser's pipe: it reads fd 3 and writes fd 4, one JSON
    message per NUL-terminated frame."""

    def __init__(self, binary: Path, profile: str):
        browser_reads, self._write = os.pipe()
        self._read, browser_writes = os.pipe()
        # Above 4, so neither dup2 below closes the other's source.
        high = [fcntl.fcntl(fd, fcntl.F_DUPFD, 10) for fd in (browser_reads, browser_writes)]

        def wire():
            os.dup2(high[0], 3)
            os.dup2(high[1], 4)

        self.process = subprocess.Popen(
            [str(binary), "-no-remote", "-headless", "-profile", profile, "-juggler-pipe", "about:blank"],
            preexec_fn=wire, pass_fds=(3, 4), start_new_session=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for fd in (browser_reads, browser_writes, *high):
            os.close(fd)
        self._buffer = b""
        self._next_id = 0
        self.events = []

    def _message(self, deadline: float) -> dict:
        while b"\0" not in self._buffer:
            if not select.select([self._read], [], [], max(0, deadline - time.monotonic()))[0]:
                raise TimeoutError("the browser sent nothing in time")
            chunk = os.read(self._read, 65536)
            if not chunk:
                raise ConnectionError("the browser closed the pipe")
            self._buffer += chunk
        frame, self._buffer = self._buffer.split(b"\0", 1)
        return json.loads(frame)

    def call(self, method: str, params: dict, session: str = "") -> dict:
        self._next_id += 1
        message = {"id": self._next_id, "method": method, "params": params}
        if session:
            message["sessionId"] = session
        os.write(self._write, json.dumps(message).encode() + b"\0")
        deadline = time.monotonic() + DEADLINE
        while True:
            reply = self._message(deadline)
            if reply.get("id") != self._next_id:
                self.events.append(reply)
                continue
            if "error" in reply:
                raise RuntimeError(f"{method}: {reply['error'].get('message', reply['error'])}")
            return reply.get("result", {})

    def event(self, method: str, match=lambda params: True, session: str = "") -> dict:
        deadline = time.monotonic() + DEADLINE
        while True:
            for message in self.events:
                if (message.get("method") == method and message.get("sessionId", "") == session
                        and match(message.get("params", {}))):
                    self.events.remove(message)
                    return message
            self.events.append(self._message(deadline))

    def close(self) -> None:
        # The whole group, so no content process outlives the guard.
        os.killpg(self.process.pid, signal.SIGKILL)
        self.process.wait()
        os.close(self._read)
        os.close(self._write)


def download(juggler: Juggler, url: str, legacy: bool, directory: str) -> str:
    """One download in a context of its own; "" or what went wrong."""
    context = juggler.call("Browser.createBrowserContext", {})["browserContextId"]
    juggler.call("Browser.setDownloadOptions", {"browserContextId": context, "downloadOptions": {
        "behavior": "saveToDisk", "downloadsDir": directory, "legacyInterceptor": legacy}})
    target = juggler.call("Browser.newPage", {"browserContextId": context})["targetId"]
    attached = juggler.event("Browser.attachedToTarget", lambda p: p["targetInfo"]["targetId"] == target)
    session = attached["params"]["sessionId"]
    main_frame = juggler.event("Page.frameAttached", lambda p: "parentFrameId" not in p, session)
    frame = main_frame["params"]["frameId"]
    juggler.call("Page.navigate", {"frameId": frame, "url": url}, session)
    created = juggler.event("Browser.downloadCreated", lambda p: p["pageTargetId"] == target)["params"]
    finished = juggler.event("Browser.downloadFinished", lambda p: p["uuid"] == created["uuid"])["params"]
    if finished.get("error") or finished.get("canceled"):
        return f"the download did not finish: {finished}"
    saved = Path(directory) / created["uuid"]
    if not saved.is_file() or saved.read_bytes() != BODY:
        return f"{saved} does not hold the served file"
    return ""


def main() -> int:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Attachment)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/guard.txt"
    failures = []
    with tempfile.TemporaryDirectory() as profile, tempfile.TemporaryDirectory() as downloads:
        juggler = Juggler(resolve_binary(), profile)
        try:
            juggler.call("Browser.enable", {"attachToDefaultContext": False})
            for legacy in (False, True):
                directory = os.path.join(downloads, str(legacy).lower())
                os.mkdir(directory)
                try:
                    problem = download(juggler, url, legacy, directory)
                except (RuntimeError, TimeoutError) as error:
                    problem = str(error).splitlines()[-1]
                print(f"  legacyInterceptor={str(legacy).lower():5s}: {problem or 'downloaded'}")
                if problem:
                    failures.append(f"legacyInterceptor={str(legacy).lower()}: {problem}")
        finally:
            juggler.close()
    server.shutdown()
    for failure in failures:
        print(f"FAIL: {failure}")
    if not failures:
        print("PASS: setDownloadOptions accepts legacyInterceptor and the download lands on disk")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
