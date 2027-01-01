"""Loads the repository root as a package, the way Hermes does, whatever the folder is called."""
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# grana_kit comes from the SDK: run the tests with `app testar`. With GRANA_BOT, the copy of that code also works.
if os.environ.get("GRANA_BOT"):
    sys.path.append(os.path.join(os.environ["GRANA_BOT"], "fly", "dist", "lib"))


def plugin():
    spec = importlib.util.spec_from_file_location("app_uber", ROOT + "/__init__.py", submodule_search_locations=[ROOT])
    mod = sys.modules["app_uber"] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
