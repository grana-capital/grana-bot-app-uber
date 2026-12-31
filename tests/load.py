"""Loads the repository root as a package, the way Hermes does, whatever the folder is called."""
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# grana_kit comes with the Grana Bot machine. Outside it, the tests use the copy in tests/kit/.
_BOT = os.environ.get("GRANA_BOT", "")
sys.path.append(os.path.join(_BOT, "fly", "dist", "lib") if _BOT else os.path.join(ROOT, "tests", "kit"))


def plugin():
    spec = importlib.util.spec_from_file_location("app_uber", ROOT + "/__init__.py", submodule_search_locations=[ROOT])
    mod = sys.modules["app_uber"] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
