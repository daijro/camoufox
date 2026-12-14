# Frames, processes and the back/forward cache

A driven browser isolates sites and keeps pages in the bfcache, as stock Firefox
does. A page can tell when either is off, so Juggler works with both.

## One set of agents per local root

Firefox gives a cross-site iframe a process of its own. `content/main.js`
therefore starts one `FrameTree` and `PageAgent` per *local root*: the topmost
frame of each part of a page that lives in one process. A page's top frame is
one, and so is every cross-site iframe.

A frame whose document is elsewhere stays in its embedder's `FrameTree` as a
placeholder with no docShell. It keeps its frame id, which comes from its
browsing context and does not change when the frame changes process.

On the browser side each local root has a `SimpleChannel`:

- the page's own, `PageTarget.channel()`;
- one per out-of-process iframe, a `FrameHost` in `PageTarget`.

`PageHandler` merges their events into one page for the driver, and sends each
command to the process that has the execution context or the frame it names.

- A `FrameHost` is bound only once the embedder has reported its frame. The
  iframe's process holds its messages until then, so the driver never hears of
  something in a frame it does not know.
- A frame that moves back into its embedder's process has no channel there. The
  embedder's commit for it is what ends its `FrameHost`.
- Boxes are in the page's viewport. An iframe's process answers in its own, and
  each embedder maps the answer outwards (`mapQuadsFromFrame`).
- Mouse and wheel events go through Firefox's own hit test. Touches and drags
  are dispatched in the process under the pointer (`_hostAtPoint`), keys in the
  one with the focus (`_focusedHost`).
- A drag stays in the process it started in.

## Pages in the bfcache

When a page goes into the bfcache its window, and its window actor, stay alive.
The agents dispose of their channel and `PageAgent` but keep the `FrameTree` and
the execution contexts (`freeze` in `content/main.js`). When the page returns
they connect again with a new channel and report the page from the start: its
frames, a committed navigation, its execution contexts and workers, and its
load events (`thaw`).

Playwright takes a navigation's response from its request, and a page from the
bfcache makes none. `PageNetwork.replayDocument` tells the document's request and
response again, as if they came from the HTTP cache, so `page.go_back()` still
returns a response. Routes are not asked again: nothing is fetched.

A cached page and the one shown in its place have the same main frame id, and
can be in the same process. `FrameTree` therefore looks frames up by browsing
context, never by id alone.

Firefox refuses to cache a page with a request pending. Juggler's scripts for a
worker are kept out of the page's load group so that they are not one
(`debugger-script-load-group.patch`).

Init scripts do not run again. The document is as it was left, and so are the
worlds the driver made in it.

Tests: `driven-cross-site-frames.py` and `driven-bfcache.py` in
`browser/tests/playwright/patches/`.
