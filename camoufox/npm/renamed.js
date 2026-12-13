process.emitWarning(
  "Camoufox is now Camoucat. Install the `camoucat` package and use it where you used `camoufox`: " +
    "npm uninstall camoufox && npm install camoucat",
  "DeprecationWarning",
  "CAMOUFOX_RENAMED",
);
// Node prints a warning on the next tick, after a short command has exited.
await new Promise(setImmediate);
