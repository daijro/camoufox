"""
A Windows identity's WebAuthn client capabilities are Windows', not the host's.

`PublicKeyCredential.getClientCapabilities()` answers four keys from the
build it was compiled for in stock Firefox (`XP_MACOSX` / `XP_WIN` in
dom/webauthn/PublicKeyCredential.cpp): `extension:largeBlob`,
`hybridTransport`, `passkeyPlatformAuthenticator` and
`userVerifyingPlatformAuthenticator` are true there and false on Linux. A
Windows identity on a Linux host therefore read those four as false next to a
Windows user agent, in one call with no prompt or permission
(daijro/camoufox#1124).

webauthn-client-capabilities.patch answers those four keys from the OS the
page's context presents (`NavigatorManager::GetSpoofedOS()`) instead, as
stock on that OS does. The other 13 keys are left as upstream builds them.

What PASS means: with os="windows" the four keys are true; with os="linux"
they are false, so the Windows result cannot pass vacuously; and the other
13 keys are the same in both.

    python browser/tests/playwright/patches/webauthn-client-capabilities.py
"""

import asyncio
import http.server
import socket
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import resolve_binary  # noqa: E402

# The four keys stock answers from its build platform: true on Windows and
# macOS, false on Linux (dom/webauthn/PublicKeyCredential.cpp).
PLATFORM_KEYS = (
    "extension:largeBlob",
    "hybridTransport",
    "passkeyPlatformAuthenticator",
    "userVerifyingPlatformAuthenticator",
)

# The remaining keys, as a Linux build answers them, on either identity:
# conditionalGet follows security.webauthn.enable_conditional_mediation
# (true by default), and the credentialProtectionPolicy pair is true
# everywhere but macOS and Android builds.
OTHER_KEYS = {
    "conditionalCreate": False,
    "conditionalGet": True,
    "extension:appid": True,
    "extension:credProps": True,
    "extension:credentialProtectionPolicy": True,
    "extension:enforceCredentialProtectionPolicy": True,
    "extension:hmacCreateSecret": True,
    "extension:minPinLength": True,
    "extension:prf": True,
    "relatedOrigins": True,
    "signalAllAcceptedCredentials": False,
    "signalCurrentUserDetails": False,
    "signalUnknownCredential": False,
}

PROBE = """async () => {
  if (!isSecureContext || typeof PublicKeyCredential === "undefined") {
    throw new Error("getClientCapabilities needs a secure context");
  }
  return await PublicKeyCredential.getClientCapabilities();
}"""


def serve():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<!doctype html><body></body>")

        def log_message(self, *args):
            pass

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, port


async def probe(binary, os_name, port):
    from camoufox.async_api import AsyncCamoufox

    async with AsyncCamoufox(headless=True, os=os_name, executable_path=str(binary),
                             i_know_what_im_doing=True) as browser:
        page = await browser.new_page()
        # Served from loopback: a potentially trustworthy origin, so
        # PublicKeyCredential is exposed ([SecureContext] in the WebIDL).
        await page.goto(f"http://localhost:{port}/")
        return await page.evaluate(PROBE)


def main():
    binary = resolve_binary()
    server, port = serve()
    failures = []
    try:
        got = {}
        for os_name in ("windows", "linux"):
            got[os_name] = asyncio.run(probe(binary, os_name, port))
    finally:
        server.shutdown()
    for os_name, capabilities in got.items():
        print(f"{os_name}: {capabilities}")
        platform = {key: capabilities.get(key) for key in PLATFORM_KEYS}
        others = {key: capabilities.get(key) for key in OTHER_KEYS}
        expected_platform = os_name == "windows"
        if any(value is not expected_platform for value in platform.values()):
            failures.append(
                f"{os_name}: platform keys {platform}, expected all "
                f"{expected_platform}")
        if others != OTHER_KEYS:
            failures.append(f"{os_name}: other keys {others}, expected {OTHER_KEYS}")
        if set(capabilities) != set(PLATFORM_KEYS) | set(OTHER_KEYS):
            failures.append(f"{os_name}: unexpected key set {sorted(capabilities)}")
    differing = {
        key for key in got["windows"] if got["windows"].get(key) != got["linux"].get(key)
    }
    if differing != set(PLATFORM_KEYS):
        failures.append(f"windows and linux differ in {sorted(differing)}, "
                        f"expected only {sorted(PLATFORM_KEYS)}")
    for failure in failures:
        print("FAIL", failure)
    print("FAIL" if failures else "PASS")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
