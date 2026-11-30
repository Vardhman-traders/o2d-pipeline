"""Give freed memory back to the operating system.

Python and glibc keep memory they have freed for reuse, so a process that has handled a big photo or built a batch of PDFs stays large.
On a small instance (Render's 512 MB) that adds up until the instance is killed. `trim()` collects garbage and asks glibc to return the
free pages; it is a no-op where malloc_trim does not exist (Windows, macOS, musl) and never raises.
"""
import ctypes
import gc

_malloc_trim = None
try:
    _malloc_trim = ctypes.CDLL("libc.so.6").malloc_trim
except (OSError, AttributeError):
    pass


def trim() -> None:
    try:
        gc.collect()
        if _malloc_trim:
            _malloc_trim(0)
    except Exception:
        pass
