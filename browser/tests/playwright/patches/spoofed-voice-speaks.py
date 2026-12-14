"""
Verify speechSynthesis.speak() on a spoofed voice behaves like a real voice.

A spoofed voice has no speech engine behind it. voice-spoofing.patch used to fire
an `error` event for it unless `voices:fakeCompletion` was set, and even then it
fired `start` and `end` in the same instant. A real voice never errors on a plain
utterance, and its `end` arrives after the text has been spoken. Both were tells.

The host's own speech backend must not matter either. On a Linux host where
speech-dispatcher cannot start, Firefox broadcasts a voices error, and every
page used to error its queued utterances. A spoofed Windows identity's voices
do not depend on the host's daemon, so the guard runs with it unreachable.

What PASS means:
    * the page sees spoofed voices at all (so the check is not vacuous);
    * speaking six words (25 characters) on one fires `start`, then `end`, and
      no `error`; a Windows identity's voice fires a `sentence` boundary and a
      `word` boundary at each word's start in between, as SAPI does
      (windows/SapiService.cpp; stock Firefox 158 on Windows 11 fires `boundary`
      for a one-word utterance). A Mac identity's
      fires `word` boundaries only, as AVSpeechSynthesizer does, its older
      voices with the punctuation apart. A Linux identity's fires none, as
      speech-dispatcher's;
    * `end` arrives about as long after `start` as the text takes to say at
      ~150 words per minute (about 1.8s here), not in the same tick.

    python browser/tests/playwright/patches/spoofed-voice-speaks.py
"""

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import resolve_binary  # noqa: E402

TEXT = "aaa bbb cc dd eee ffff"  # 22 chars at 12.5 chars/s = 1.76s; words at 0,4,8,11,14,18
PROBE = """async ([text, uri]) => {
  let voices = speechSynthesis.getVoices();
  if (!voices.length) {
    await new Promise(r => { speechSynthesis.onvoiceschanged = r; setTimeout(r, 3000); });
    voices = speechSynthesis.getVoices();
  }
  if (!voices.length) return {voices: 0};
  const u = new SpeechSynthesisUtterance(text);
  u.voice = uri ? voices.find(v => v.voiceURI.startsWith(uri)) : voices[0];
  if (!u.voice) return {voices: voices.length, events: [], missing: uri};
  const events = [];
  const t0 = performance.now();
  const done = new Promise(resolve => {
    for (const type of ['start', 'end', 'error', 'boundary']) {
      u.addEventListener(type, (e) => {
        events.push([type === 'boundary' ? `${e.name}@${e.charIndex}+${e.charLength}` : type, Math.round(performance.now() - t0)]);
        if (type === 'end' || type === 'error') resolve();
      });
    }
    setTimeout(resolve, 25000);
  });
  speechSynthesis.speak(u);
  await done;
  return {voices: voices.length, events};
}"""


async def speak(claimed, text=TEXT, uri=None):
    from camoucat.async_api import AsyncCamoucat

    # An unreachable speech-dispatcher socket: the host backend fails to start,
    # as it does on a machine without the daemon.
    env = {**os.environ, "SPEECHD_ADDRESS": "unix_socket:/nonexistent/speechd.sock"}
    async with AsyncCamoucat(headless=True, os=claimed, env=env, i_know_what_im_doing=True,
                             executable_path=str(resolve_binary())) as browser:
        page = await browser.new_page()
        await page.goto("about:blank")
        return await page.evaluate(PROBE, [text, uri])


WINDOWS_BOUNDARIES = ["sentence@0+22", "word@0+3", "word@4+3", "word@8+2", "word@11+2", "word@14+3", "word@18+4"]
# Stock Firefox 158 on Windows 11 (Microsoft David, rate 1): sentences end at . ! ?, a word's
# charLength leaves out trailing punctuation, and "3.14" is four spoken words at one index.
STOCK_TEXT = "don't stop-now, 3.14 ok. Fine"
STOCK_BOUNDARIES = ["sentence@0+24", "word@0+5", "word@6+8", "word@16+4", "word@16+4", "word@16+4", "word@16+4",
                    "word@21+2", "sentence@25+4", "word@25+4"]
# Stock Firefox 159 on Windows 11 (2026-12-14): a sentence ends after its closing quote or bracket, a word starts
# after the opening one, and the period of a title or an abbreviation is part of the word.
WINDOWS_CASES = {
    'He said "done." Next one.': ["sentence@0+15", "word@0+2", "word@3+4", "word@9+4",
                                  "sentence@16+9", "word@16+4", "word@21+3"],
    "It is (really.) Next one.": ["sentence@0+15", "word@0+2", "word@3+2", "word@7+6",
                                  "sentence@16+9", "word@16+4", "word@21+3"],
    "\u201cDone.\u201d Next one.": ["sentence@0+7", "word@1+4", "sentence@8+9", "word@8+4", "word@13+3"],
    "Dr. Smith is in. Next one.": ["sentence@0+16", "word@0+3", "word@4+5", "word@10+2", "word@13+2",
                                   "sentence@17+9", "word@17+4", "word@22+3"],
    "See Jan. Now go.": ["sentence@0+8", "word@0+3", "word@4+4", "sentence@9+7", "word@9+3", "word@13+2"],
    "See Inc. Now go.": ["sentence@0+8", "word@0+3", "word@4+3", "sentence@9+7", "word@9+3", "word@13+2"],
    "See Inc. now go.": ["sentence@0+16", "word@0+3", "word@4+4", "word@9+3", "word@13+2"],
    "I saw the Dr.": ["sentence@0+13", "word@0+1", "word@2+3", "word@6+3", "word@10+2"],
    "The U.S. Now go.": ["sentence@0+8", "word@0+3", "word@4+4", "sentence@9+7", "word@9+3", "word@13+2"],
}
# Seconds from the first to the second word boundary after a pause, on the same Firefox: a comma counts
# inside its quotes too, and a closing parenthesis's pause takes its place.
WINDOWS_PAUSES = {'He said "hello," then left.': ("word@9+5", "word@17+4", 0.85),
                  "See (one,) two three.": ("word@5+3", "word@11+3", 0.75)}
# Stock Firefox 159 on a Mac mini (macOS 26, rate 1): Samantha, and Fred of the older voices. No "sentence";
# `end` carries the last boundary's charIndex.
MAC_TEXT = 'Hello world. This is a test, stop-now, "quoted" (paren) 3.14 and 1,234 costs $5.50! Really?'
MAC_BOUNDARIES = ["word@0+5", "word@6+6", "word@13+4", "word@18+2", "word@21+1", "word@23+5", "word@29+9",
                  "word@39+8", "word@48+7", "word@56+4", "word@61+3", "word@65+5", "word@71+5", "word@77+6",
                  "word@84+7"]
MAC_CLASSIC_BOUNDARIES = ["word@0+5", "word@6+5", "word@11+1", "word@13+4", "word@18+2", "word@21+1",
                          "word@23+4", "word@27+1", "word@29+4", "word@34+3", "word@37+1", "word@40+6",
                          "word@48+1", "word@49+5", "word@54+1", "word@56+1", "word@57+1", "word@58+1",
                          "word@59+1", "word@61+3", "word@65+1", "word@66+1", "word@67+1", "word@68+1",
                          "word@69+1", "word@71+5", "word@78+1", "word@77+1", "word@79+1", "word@80+2",
                          "word@82+1", "word@84+6", "word@90+1"]
MAC_VOICES = {"urn:moz-tts:osx:com.apple.voice.": MAC_BOUNDARIES, "urn:moz-tts:osx:com.apple.speech.synthesis.voice.": MAC_CLASSIC_BOUNDARIES}


async def main() -> int:
    failures = []
    for claimed, between in (("windows", WINDOWS_BOUNDARIES), ("linux", [])):
        got = await speak(claimed)
        print(f"  {claimed:8} {got}")
        if not got["voices"]:
            failures.append(f"claiming {claimed}: the page sees no voices, so nothing was tested")
            continue
        kinds = [kind for kind, _ in got["events"]]
        if kinds != ["start", *between, "end"]:
            failures.append(f"claiming {claimed}: expected {['start', *between, 'end']}, got {kinds}")
            continue
        spoken = got["events"][-1][1] - got["events"][0][1]
        if not 1500 <= spoken <= 4000:
            failures.append(f"claiming {claimed}: end came {spoken}ms after start, expected about 1800ms")
    got = await speak("windows", STOCK_TEXT)
    print(f"  windows  {got}")
    kinds = [kind for kind, _ in got.get("events", [])]
    if kinds != ["start", *STOCK_BOUNDARIES, "end"]:
        failures.append(f"claiming windows, {STOCK_TEXT!r}: expected {['start', *STOCK_BOUNDARIES, 'end']}, got {kinds}")
    elif got["events"][0][1] < 50:
        failures.append(f"claiming windows: start came {got['events'][0][1]}ms after speak(), SAPI's comes ~100ms later")
    for text, boundaries in WINDOWS_CASES.items():
        kinds = [kind for kind, _ in (await speak("windows", text)).get("events", [])]
        print(f"  windows  {text!r}: {kinds}")
        if kinds != ["start", *boundaries, "end"]:
            failures.append(f"claiming windows, {text!r}: expected {['start', *boundaries, 'end']}, got {kinds}")
    # Nothing to say: every event is due at once. A voice that schedules one 0 ms ahead loses it and all after it,
    # which a busy machine also did to ordinary text.
    for claimed, uri in (("windows", None), ("linux", None), ("macos", next(iter(MAC_VOICES)))):
        kinds = [kind for kind, _ in (await speak(claimed, "", uri)).get("events", [])]
        print(f"  {claimed:8} '': {kinds}")
        if kinds != ["start", "end"]:
            failures.append(f"claiming {claimed}, empty text: expected ['start', 'end'], got {kinds}")
    for text, (word, following, stock) in WINDOWS_PAUSES.items():
        at = dict((await speak("windows", text)).get("events", []))
        gap = (at.get(following, 0) - at.get(word, 0)) / 1000
        print(f"  windows  {text!r}: {gap:.2f} s from {word} to {following}, stock {stock}")
        if abs(gap - stock) > 0.2:
            failures.append(f"claiming windows, {text!r}: {gap:.2f} s from {word} to {following}, stock {stock}")
    for uri, boundaries in MAC_VOICES.items():
        got = await speak("macos", MAC_TEXT, uri)
        print(f"  macos    {got}")
        if got.get("missing"):
            failures.append(f"claiming macos: no voice starts with {uri}, so it was not tested")
            continue
        kinds = [kind for kind, _ in got["events"]]
        if kinds != ["start", *boundaries, "end"]:
            failures.append(f"claiming macos, {uri}: expected {['start', *boundaries, 'end']}, got {kinds}")
        elif not 8000 <= got["events"][-1][1] <= 16000:  # stock: 10.7 s (Samantha), 12.8 s (Fred)
            failures.append(f"claiming macos, {uri}: end came after {got['events'][-1][1]} ms, stock's after 11-13 s")
    for failure in failures:
        print(f"  FAIL: {failure}")
    if failures:
        return 1
    print("  PASS: start, each OS's own word boundaries, then end about 1.8s later, no error")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
