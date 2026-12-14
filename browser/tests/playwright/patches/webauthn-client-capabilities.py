"""
An identity's WebAuthn client capabilities are its OS's, not the host's.

Stock compiles six keys of `PublicKeyCredential.getClientCapabilities()` from
the platform (dom/webauthn/PublicKeyCredential.cpp): `extension:largeBlob`,
`hybridTransport`, `passkeyPlatformAuthenticator` and
`userVerifyingPlatformAuthenticator` are true on Windows and macOS and false on
Linux, and `extension:credentialProtectionPolicy` and
`extension:enforceCredentialProtectionPolicy` are false on macOS only. Any page
reads them in one call with no prompt (daijro/camoufox#1124).

webauthn-client-capabilities.patch answers them from the OS the page's context
presents. What PASS means: each OS's identity gives every key stock gives there.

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

PLATFORM_AUTHENTICATOR_KEYS = (
    "extension:largeBlob",
    "hybridTransport",
    "passkeyPlatformAuthenticator",
    "userVerifyingPlatformAuthenticator",
)
CREDENTIAL_PROTECTION_KEYS = (
    "extension:credentialProtectionPolicy",
    "extension:enforceCredentialProtectionPolicy",
)

# The same on every desktop OS. conditionalGet follows
# security.webauthn.enable_conditional_mediation, true by default.
COMMON = {
    "conditionalCreate": False,
    "conditionalGet": True,
    "extension:appid": True,
    "extension:credProps": True,
    "extension:hmacCreateSecret": True,
    "extension:minPinLength": True,
    "extension:prf": True,
    "relatedOrigins": True,
    "signalAllAcceptedCredentials": False,
    "signalCurrentUserDetails": False,
    "signalUnknownCredential": False,
}


def stock(os_name):
    """Every key as stock Firefox answers it on `os_name`."""
    return {**COMMON,
            **dict.fromkeys(PLATFORM_AUTHENTICATOR_KEYS, os_name != "linux"),
            **dict.fromkeys(CREDENTIAL_PROTECTION_KEYS, os_name != "macos")}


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
    from camoucat.async_api import AsyncCamoucat

    async with AsyncCamoucat(headless=True, os=os_name, executable_path=str(binary),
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
        for os_name in ("windows", "macos", "linux"):
            got, want = asyncio.run(probe(binary, os_name, port)), stock(os_name)
            print(f"{os_name}: {got}")
            failures += [f"{os_name}: {key} is {got.get(key)}, stock answers {want.get(key)}"
                         for key in sorted(got.keys() | want.keys()) if got.get(key) != want.get(key)]
    finally:
        server.shutdown()
    for failure in failures:
        print("FAIL", failure)
    print("FAIL" if failures else "PASS")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
