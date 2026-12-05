"""
Zatwierdzanie decyzji przez operatora.

Agent ACP podmienia funkcję zatwierdzania na session/request_permission (okno w IDE).
W trybie terminalowym operator odpowiada t/n. W skryptach demo można włączyć
automatyczne zatwierdzanie zmienną środowiskową KOORDYNATOR_AUTO_APPROVE=1.
"""
import os
import sys
from typing import Callable

_approver: Callable[[str, str], bool] | None = None


def set_approver(fn: Callable[[str, str], bool] | None) -> None:
    global _approver
    _approver = fn


def request_approval(title: str, details: str) -> bool:
    if _approver is not None:
        return bool(_approver(title, details))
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
