from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Callable

from core.browser import browser_session

Progress = Callable[[int, int, str], None]
HS_CODE = re.compile(r"\d[\d.\s]{5,}\d")


class TradeflowError(Exception):
    """Login failed, or a Tradeflow page didn't look as expected."""

    def __init__(self, message: str, screenshot: bytes | None = None):
        super().__init__(message)
        self.screenshot = screenshot


@dataclass
class HsLookup:
    style: str
    hs_code: str | None = None
    note: str = ""


def fetch_hs_codes(username: str, password: str, styles: list[str], progress: Progress | None = None) -> dict[str, HsLookup]:
    if not username or not password:
        raise TradeflowError("Please enter both Tradeflow ID and password.")
    missing = missing_settings()
    if missing:
        raise TradeflowError(
            "Tradeflow isn't set up yet. "
            "excel_prep/tradeflow/config.py: " + ", ".join(missing)
        )

    from playwright.sync_api import Error as PlaywrightError

    say = progress or (lambda done, total, style: None)
    unique = list(dict.fromkeys(s for s in styles if s))
    results: dict[str, HsLookup] = {}
    with browser_session(timeout_ms=CONFIG["timeout_ms"]) as page:
        try:
            _login(page, username, password)
        except PlaywrightError as exc:
            raise TradeflowError(f"Could not log in to Tradeflow: {exc.message.splitlines()[0]}",
                                 _snap(page)) from exc
        for i, style in enumerate(unique):
            say(i, len(unique), style)
            try:
                results[style] = _search(page, style)
            except PlaywrightError as exc:
                results[style] = HsLookup(style, note=f"Tradeflow error: {exc.message.splitlines()[0]}")
        say(len(unique), len(unique), "")
    return results

def _snap(page) -> bytes | None:
    try:
        return page.screenshot(full_page=True)
    except Exception:
        return None
