import builtins
import sys
from types import ModuleType
from typing import Any, NoReturn


def resetquit(builtins: ModuleType) -> None:
    """Redefine builtins 'quit' and 'exit' not so close stdin"""

    def __call__(self: object, code: Any | None = None) -> NoReturn:
        raise SystemExit(code)

    __call__.__name__ = "FakeQuitCall"
    builtins.quit.__class__.__call__ = __call__


def monkeypatch_quit() -> None:
    if "site" in sys.modules:
        resetquit(builtins)
