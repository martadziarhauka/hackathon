"""
Zatwierdzanie decyzji przez operatora.

Agent ACP podmienia funkcję zatwierdzania na session/request_permission (okno w IDE).
W trybie terminalowym operator odpowiada t/n. W skryptach demo można włączyć
automatyczne zatwierdzanie zmienną środowiskową KOORDYNATOR_AUTO_APPROVE=1.
"""
import contextlib
import os
import sys
import threading
from typing import Callable, Iterator

_local = threading.local()


def set_approver(fn: Callable[[str, str], bool] | None) -> None:
    _local.approver = fn


@contextlib.contextmanager
def scoped_approver(fn: Callable[[str, str], bool]) -> Iterator[None]:
    """Bezpieczne wątkowo ustawienie funkcji zatwierdzania na czas jednej operacji (bez mutacji os.environ)."""
    prev = getattr(_local, "approver", None)
    _local.approver = fn
    try:
        yield
    finally:
        _local.approver = prev


def request_approval(title: str, details: str) -> bool:
    approver = getattr(_local, "approver", None)
    if approver is not None:
        return bool(approver(title, details))
    if os.environ.get("KOORDYNATOR_AUTO_APPROVE") == "1":
        return True
    if sys.stdin.isatty():
        print(f"\n=== {title} ===\n{details}\n", file=sys.stderr)
        while True:
            ans = input("Zatwierdzić? [t = tak / n = nie]: ").strip().lower()
            if ans in ("t", "tak", "y", "yes", "ok", "д", "да", "1"):
                return True
            if ans in ("n", "nie", "no", "н", "нет", "0"):
                return False
            print("Wpisz t (zatwierdź) albo n (odrzuć).", file=sys.stderr)
    return False
