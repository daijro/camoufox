"""This launcher, from camoucore, under its own name.

The launcher lives in https://github.com/CamouBrowser/camoucore; this package
carries none of its code. `import <name>` is camoucore.<name>, and every
`<name>.<module>` is camoucore.<name>.<module>, the same module object, so a
module camoucore adds needs nothing here. The file is camoucore's
browser-ci/src/camou_browser_ci/wrapper-init.py, byte for byte, in every
browser repository (ci/check_no_driver.py checks); change it there.
"""

import importlib
import importlib.abc
import importlib.util
import sys

_IMPL = "camoucore." + __name__
_impl = importlib.import_module(_IMPL)
__all__ = list(_impl.__all__)
globals().update({name: getattr(_impl, name) for name in __all__})


def __getattr__(name):
    return getattr(_impl, name)


class _Alias(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Finds `<name>.<module>` as camoucore's module, never a second copy of it."""

    camoucore_alias = __name__ + "."

    def find_spec(self, fullname, path=None, target=None):
        if not fullname.startswith(self.camoucore_alias):
            return None
        real = _IMPL + "." + fullname[len(self.camoucore_alias):]
        if importlib.util.find_spec(real) is None:
            raise ModuleNotFoundError(
                f"No module named {fullname!r}: {_IMPL} has no such module (a camoucore "
                "core module is imported from camoucore itself)",
                name=fullname,
            )
        return importlib.util.spec_from_loader(fullname, self)

    def create_module(self, spec):
        module = importlib.import_module(_IMPL + "." + spec.name[len(self.camoucore_alias):])
        spec.loader_state = module.__spec__
        return module

    def exec_module(self, module):
        # The import system has just given camoucore's module this alias's spec.
        module.__spec__ = module.__spec__.loader_state


# Last, so a real file in the package (__main__.py) is still found first.
if not any(getattr(f, "camoucore_alias", None) == _Alias.camoucore_alias for f in sys.meta_path):
    sys.meta_path.append(_Alias())
