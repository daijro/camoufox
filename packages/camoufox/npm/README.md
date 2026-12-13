# Camoufox is now Camoucat

**Install `camoucat` instead of `camoufox`:**

```sh
npm uninstall camoufox
npm install camoucat playwright-core
```

Then use `camoucat` where you used `camoufox`:

```js
import { Camoucat } from "camoucat";
```

This package only installs `camoucat` and keeps `import "camoufox"` and the
`camoufox` command working, with a warning.

Documentation and source: [daijro/camoucat](https://github.com/daijro/camoucat)
