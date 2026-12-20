from importlib import import_module
from typing import TYPE_CHECKING

from .controller import KoheronController
from .version import __version__

if TYPE_CHECKING:
    from .alpha250 import Alpha250
    from .koheron import (
        ConnectionError,
        KoheronClient,
        command,
        connect,
        instrument_logs_bookmark,
        instrument_status,
        logs_bookmark,
        run_instrument,
        stream_instrument_logs,
        stream_logs,
        upload_instrument,
    )

__all__ = [
    "Alpha250",
    "ConnectionError",
    "KoheronClient",
    "KoheronController",
    "__version__",
    "command",
    "connect",
    "instrument_logs_bookmark",
    "instrument_status",
    "logs_bookmark",
    "run_instrument",
    "stream_instrument_logs",
    "stream_logs",
    "upload_instrument",
]


def __dir__() -> list[str]:
    """Include the deferred SDK exports in interactive completion."""
    return sorted(set(globals()).union(__all__))


if not TYPE_CHECKING:
    def __getattr__(name: str) -> object:
        """Load the FPGA SDK only when one of its exports is requested."""
        if name in {"alpha250", "koheron"}:
            return import_module(f".{name}", __name__)
        if name not in __all__:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
        module = ".alpha250" if name == "Alpha250" else ".koheron"
        value = getattr(import_module(module, __name__), name)
        globals()[name] = value
        return value
