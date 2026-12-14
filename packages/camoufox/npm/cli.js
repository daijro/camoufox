#!/usr/bin/env node
import "./renamed.js";
// Node prints a warning on the next tick, after a short command has exited.
// Awaited here and not in renamed.js, or require("camoufox") would fail.
await new Promise(setImmediate);
// camoucat exports its package.json but not its command, which sits beside it.
await import(new URL("cli.js", import.meta.resolve("camoucat/package.json")));
