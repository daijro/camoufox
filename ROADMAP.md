# Roadmap

What is planned, grouped by area. Every item links to the open issue that
tracks it and to the code or document that shows the gap. There are no dates:
an item ships when its tests prove it. To pick one up, comment on its issue
first.

Browser work is tracked here. Launch options, fingerprints, geoip, the CLI, the
MCP server and humanized input belong to
[camoucore](https://github.com/CamouBrowser/camoucore/issues): link to those
issues rather than describing them here
([humanize.md](docs/humanize.md)).

## In progress

One bullet per item being worked on: what changes and which issue owns it.

## Identity

- **Canvas readback for identities on another OS**: stable, keyed noise instead
  of the random read-back
  ([#1134](https://github.com/daijro/camoucat/issues/1134),
  [per-context-patches.md](docs/per-context-patches.md#known-limitations)).
- **Linux fonts for Firefox 161**: the Ubuntu 24.04 base misses the
  `xfonts-scalable` families
  ([#1148](https://github.com/daijro/camoucat/issues/1148)).

Further gaps recorded in [HOST-PARITY.md](docs/HOST-PARITY.md) (WebGL on host
GPUs, CPU-shaped values such as `hardwareConcurrency`) need an issue before
they can be listed here.

## Automation

Juggler and isolated-world behaviour. A routing or protocol item needs an
issue in this repo; a Playwright-facing one needs a paired issue in camoucore.

## Platforms

Per-OS browser behaviour and rendering. The limits in
[per-context-patches.md](docs/per-context-patches.md) (rasterization, system
colors, shader precision, and the launch-level versus per-context OS split)
are documented, not planned: list a signal here only when there is an issue
and a way to test it.

## Build and CI

Backports listed in
[patch-dependencies.md](browser/patches/patch-dependencies.md#backports) are
removed, not tracked here, when the Firefox version that ships them is
adopted. Release-train changes ([ci/README.md](ci/README.md#releases)) need an
issue before they appear.

## Testing

Coverage gaps that need an issue and a test before they appear here. The
stealth grade reports a letter and a count; individual vectors do not belong
in this file.

## Maintenance

- Verify the gap in the current code, then add one bullet with an issue link
  and a source link.
- Remove a bullet when its code lands and its issue closes; this is not a
  changelog.
- Review at each release cut and Firefox version bump, and when a planning
  discussion is superseded.
- No dates, no target versions, no per-vector stealth detail. One pull request
  per issue, with the documentation change in the same pull request.
