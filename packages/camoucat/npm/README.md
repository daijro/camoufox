# camoucat

The Node.js launcher for [Camoucat](https://camoubrowser.com), the anti-detect
Firefox build.

```sh
npm install camoucat playwright-core
npx camoucat fetch
```

```js
import { Camoucat } from "camoucat";
```

This package is the `camoucore/camoucat` launcher from
[camoucore](https://github.com/CamouBrowser/camoucore) under its own name, at
one exact camoucore version, plus the browser release it was tested with
(`camoucat/camoucat_pin/browser-pin.json`). `npx camoucat mcp` serves the
browser over MCP.

Camoucat was called Camoufox. The old `camoufox` package only installs this one
and warns that the name changed.

- Usage and launch options: [camoucore's camoucat docs](https://github.com/CamouBrowser/camoucore/blob/main/typescript/camoucat/docs/README.md)
- MCP server: [docs/mcp.md](https://github.com/CamouBrowser/camoucore/blob/main/typescript/core/docs/mcp.md)
- The browser: [daijro/camoucat](https://github.com/daijro/camoucat)

Launcher bugs and pull requests go to camoucore; browser ones to
daijro/camoucat. This package is MIT licensed (LICENSE); the browser it
downloads is under the Mozilla Public License 2.0.
