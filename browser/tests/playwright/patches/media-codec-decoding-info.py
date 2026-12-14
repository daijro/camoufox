"""
With media:spoof_codecs set, decodingInfo() agrees with canPlayType() (#895).

media-codec-spoofing.patch makes MP4Decoder/MatroskaDecoder answer from the
key instead of the host's codec libraries, so canPlayType() and
MediaSource.isTypeSupported() stop leaking which decoders are installed.
decodingInfo() asks PDMFactorySupport (and, with the codec-support cache
off, a strict decoder creation) instead, so it used to keep answering from
the host: on a decoder-less Linux build it reported H.264, HEVC and AAC
unsupported while canPlayType() said "probably" for the same types. The
patch now answers software decoding support there too, for the codec types
MP4/Matroska already claimed, and only where no real decoder answered.

    python browser/tests/playwright/patches/media-codec-decoding-info.py

PASS: with the key set, canPlayType() is "probably" for avc1, MediaSource
agrees, and decodingInfo() supports the MP4 AVC+AAC and HEVC
configurations; with the key unset the two APIs agree, whatever the host's
own decoders answer. browser/tests/native/test_tribal_rules.py::
test_media_codec_spoofing_answers_decoding_info holds the hook in the patch
itself so that vacuity cannot resurrect the bug silently.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import launch_kwargs  # noqa: E402

PROBE = """async () => {
  const video = (contentType) => ({
    contentType, width: 1280, height: 720, bitrate: 1000000, framerate: 30,
  });
  const decoding = async (config) => {
    try {
      const info = await navigator.mediaCapabilities.decodingInfo(config);
      return info.supported;
    } catch (e) {
      return `error:${e.name}`;
    }
  };
  // One codec per contentType: a container codecs list with a comma is a
  // TypeError in stock validation, before any support answer.
  const avcAac = {
    type: "media-source",
    video: video('video/mp4; codecs="avc1.42E01E"'),
    audio: {contentType: 'audio/mp4; codecs="mp4a.40.2"', bitrate: 128000},
  };
  return {
    canPlayType: document.createElement("video").canPlayType(
        'video/mp4; codecs="avc1.42E01E"'),
    mediaSource: MediaSource.isTypeSupported(
        'video/mp4; codecs="avc1.42E01E"'),
    decodingAvcAac: await decoding(avcAac),
    decodingHevc: await decoding({
      type: "media-source",
      video: video('video/mp4; codecs="hvc1.1.6.L120.90"'),
    }),
  };
}"""


def probe(**kwargs) -> dict:
    from camoucat.sync_api import Camoucat

    with Camoucat(**launch_kwargs(os="windows", **kwargs)) as browser:
        page = browser.new_page()
        page.set_content("<p>x</p>")
        return page.evaluate(PROBE)


def main() -> int:
    failures = []

    spoofed = probe(config={"media:spoof_codecs": True}, i_know_what_im_doing=True)
    print(f"  media:spoof_codecs set: {spoofed}")
    if spoofed["canPlayType"] != "probably":
        failures.append(f"canPlayType(avc1) is {spoofed['canPlayType']!r}, want 'probably'")
    if spoofed["mediaSource"] is not True:
        failures.append(f"MediaSource.isTypeSupported(avc1) is {spoofed['mediaSource']!r}, want True")
    if spoofed["decodingAvcAac"] is not True:
        failures.append(f"decodingInfo(mp4 avc1+aac) is {spoofed['decodingAvcAac']!r}, want supported")
    if spoofed["decodingHevc"] is not True:
        failures.append(f"decodingInfo(mp4 hevc) is {spoofed['decodingHevc']!r}, want supported")

    control = probe()
    print(f"  media:spoof_codecs unset: {control}")
    # Without the key the answer comes from the host's decoders, so a host
    # with H.264/AAC legitimately supports both. Check that the two APIs
    # agree, not a fixed answer.
    can_play = control["canPlayType"] != ""
    decoding = control["decodingAvcAac"]
    if decoding not in (True, False) or can_play != decoding:
        failures.append(
            f"control unset: canPlayType(avc1) is {control['canPlayType']!r}, "
            f"decodingInfo(mp4 avc1+aac) is {decoding!r}; they must agree"
        )

    for failure in failures:
        print(f"FAIL: {failure}")
    if failures:
        return 1
    print("PASS: decodingInfo() agrees with canPlayType() under media:spoof_codecs.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
