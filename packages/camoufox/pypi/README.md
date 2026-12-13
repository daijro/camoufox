# Camoufox is now Camoucat

**Install `camoucat` instead of `camoufox`:**

```sh
pip uninstall camoufox
pip install -U "camoucat[geoip]"
```

Then use `camoucat` where you used `camoufox`:

```python
from camoucat.sync_api import Camoucat

with Camoucat() as browser:
    page = browser.new_page()
    page.goto("https://example.com")
```

This package only installs `camoucat` and keeps `import camoufox` and the
`camoufox` command working, with a warning. Upgrading it does not upgrade a
`camoucat` you already have; `pip install -U camoucat` does.

Documentation and source: [daijro/camoucat](https://github.com/daijro/camoucat)
