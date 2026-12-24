"""Runs as a separate program for `limited.py`: JSON on standard input, JSON on standard output."""

import json
import resource
import sys
from importlib import import_module
from pathlib import Path
from types import ModuleType

from foundation.domain.errors import InvalidInput

MEMORY = 400 * 1024 * 1024


def load(module: str) -> ModuleType:
    """Skip the code of the top package, which would load every product."""
    top = module.split(".")[0]
    folder = Path(__file__).parents[2] / top
    if top not in sys.modules and folder.is_dir():
        package = ModuleType(top)
        package.__path__ = [str(folder)]
        sys.modules[top] = package
    return import_module(module)


def main() -> None:
    (module, _, name), seconds = sys.argv[1].partition(":"), int(sys.argv[2])
    function = getattr(load(module), name)
    resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds))
    if sys.platform == "linux":  # macOS does not support this limit.
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    try:
        result = {"value": function(json.load(sys.stdin.buffer))}
    except InvalidInput as e:
        result = {"refused": e.message}
    except MemoryError:
        sys.exit(1)
    except Exception as e:  # Only the type: the message may quote private input.
        result = {"crash": type(e).__name__}
    json.dump(result, sys.stdout)


if __name__ == "__main__":
    main()
