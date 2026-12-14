from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Callable

from core.browser import browser_session

from .config import CONFIG, LOGIN_REQUIRED, SEARCH_REQUIRED, missing_settings

Progress = Callable[[int, int, str], None]
HS_CODE = re.compile(r"\d[\d.\s]{5,}\d")


class TradeflowError(Exception):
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
    missing = missing_settings(LOGIN_REQUIRED)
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
        if missing_settings(SEARCH_REQUIRED):
            raise TradeflowError(
                "Logged in to Tradeflow successfully!",
                _snap(page),
            )
        for i, style in enumerate(unique):
            say(i, len(unique), style)
            try:
                results[style] = _search(page, style)
            except PlaywrightError as exc:
                results[style] = HsLookup(style, note=f"Tradeflow error: {exc.message.splitlines()[0]}")
        say(len(unique), len(unique), "")
    return results


def _login(page, username: str, password: str) -> None:
    wrong = "Tradeflow rejected the ID or password."
    page.goto(CONFIG["login_url"])
    page.fill(CONFIG["username_selector"], username)
    page.fill(CONFIG["password_selector"], password)

    password_box = page.locator(CONFIG["password_selector"]).first
    force_button = page.locator(CONFIG["force_login_selector"]).first if CONFIG["force_login_selector"] else None
    logged_in = page.locator(CONFIG["logged_in_selector"]).first if CONFIG["logged_in_selector"] else None
    error_box = page.locator(CONFIG["error_selector"]).first if CONFIG["error_selector"] else None

    page_loads: list[int] = []
    on_load = lambda _: page_loads.append(1)
    page.on("domcontentloaded", on_load)
    page.click(CONFIG["submit_selector"])
    forced = False

    deadline = time.monotonic() + CONFIG["timeout_ms"] / 1000
    try:
        while time.monotonic() < deadline:
            try:
                if error_box is not None and error_box.is_visible():
                    raise TradeflowError(error_box.inner_text().strip() or wrong)
                if force_button is not None and not forced and force_button.is_visible():
                    page_loads.clear()
                    force_button.click()
                    forced = True
                elif page_loads:
                    page.wait_for_load_state("domcontentloaded")
                    if logged_in is not None and logged_in.is_visible():
                        return
                    if force_button is not None and not forced and force_button.is_visible():
                        continue  # the "Log in Now"
                    if password_box.is_visible():
                        raise TradeflowError(wrong, _snap(page))  # back on the login form
                    if logged_in is None:
                        return
            except TradeflowError:
                raise
            except Exception:
                pass
            page.wait_for_timeout(250)
    finally:
        page.remove_listener("domcontentloaded", on_load)
    raise TradeflowError("Tradeflow login didn't complete in time, check your ID and password.", _snap(page))


def _search(page, style: str) -> HsLookup:
    if CONFIG["search_url"]:
        page.goto(CONFIG["search_url"])
    box = page.locator(CONFIG["search_box_selector"]).first
    box.fill(style)
    if CONFIG["search_button_selector"]:
        page.click(CONFIG["search_button_selector"])
    else:
        box.press("Enter")

    found = page.locator(CONFIG["hs_code_selector"]).first
    empty = page.locator(CONFIG["no_result_selector"]).first if CONFIG["no_result_selector"] else None
    target = found.or_(empty) if empty is not None else found
    try:
        target.wait_for(state="visible", timeout=CONFIG["search_timeout_ms"])
    except Exception:
        return HsLookup(style, note="No result on Tradeflow")
    if empty is not None and empty.is_visible():
        return HsLookup(style, note="Not found on Tradeflow")

    match = HS_CODE.search(found.inner_text())
    if not match:
        return HsLookup(style, note=f"Couldn't read an HS code from: {found.inner_text().strip()[:60]}")
    return HsLookup(style, hs_code=re.sub(r"[.\s]", "", match.group()))


def _snap(page) -> bytes | None:
    try:
        return page.screenshot(full_page=True)
    except Exception:
        return None
