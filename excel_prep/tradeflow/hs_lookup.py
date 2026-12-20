from __future__ import annotations

import io
import re
import zipfile
import time
from dataclasses import dataclass
from typing import Callable

from core.browser import browser_session

from .config import CONFIG, LOGIN_REQUIRED, SEARCH_REQUIRED, missing_settings

Progress = Callable[[int, int, str], None]
HS_CODE = re.compile(r"\d[\d.\s]{5,}\d")


class TradeflowError(Exception):
    def __init__(self, message: str, capture: "Capture | None" = None):
        super().__init__(message)
        self.screenshot = capture.screenshot if capture else None
        self.debug_zip = capture.debug_zip if capture else None


@dataclass
class HsLookup:
    style: str
    hs_code: str | None = None
    note: str = ""
    screenshot: bytes | None = None
    page_html: str | None = None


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
    with browser_session(timeout_ms=CONFIG["timeout_ms"]) as page:
        try:
            _login(page, username, password)
        except PlaywrightError as exc:
            raise TradeflowError(f"Could not log in to Tradeflow: {exc.message.splitlines()[0]}",
                                 _snap(page)) from exc
        try:
            return _lookup_all(page, unique, say)
        finally:
            _logout(page)


def _lookup_all(page, unique: list[str], say: Progress) -> dict[str, HsLookup]:
    from playwright.sync_api import Error as PlaywrightError

    results: dict[str, HsLookup] = {}
    missing = missing_settings(SEARCH_REQUIRED)
    if missing:
        raise TradeflowError("Logged in to Tradeflow but these search settings are empty in "
                             "excel_prep/tradeflow/config.py: " + ", ".join(missing), _snap(page))
    try:
        _open_product_centre(page)
    except PlaywrightError as exc:
        raise TradeflowError(f"Could not open Product Management Centre: {exc.message.splitlines()[0]}",
                             _snap(page)) from exc
    for i, style in enumerate(unique):
        say(i, len(unique), style)
        for attempt in range(1 + CONFIG["retries"]):
            if attempt:  # not found the first time, start again from Centre Home
                _go_to_centre_home(page)
                page.wait_for_timeout(1500)
            try:
                result = _search(page, style)
            except PlaywrightError as exc:
                result = HsLookup(style, note=f"Tradeflow error: {exc.message.splitlines()[0]}")
            except TradeflowError as exc:  # one style failing doesn't stop the others
                result = HsLookup(style, note=str(exc))
            result.screenshot = _page_shot(page)
            if result.hs_code or "different style" in result.note or "No HS code filled" in result.note:
                break
        results[style] = result
        if i < len(unique) - 1:
            _go_to_centre_home(page)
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
    force_clicks, last_force_click = 0, 0.0
    settle = CONFIG["login_settle_ms"] / 1000

    deadline = time.monotonic() + CONFIG["timeout_ms"] / 1000
    try:
        while time.monotonic() < deadline:
            try:
                if error_box is not None and error_box.is_visible():
                    raise TradeflowError(error_box.inner_text().strip() or wrong)
                if force_button is not None and force_button.is_visible():
                    if time.monotonic() - last_force_click > CONFIG["force_login_retry_ms"] / 1000:
                        if force_clicks >= CONFIG["force_login_max_clicks"]:
                            raise TradeflowError("Tradeflow keeps showing 'Another session is currently "
                                                 "active' so clicking 'Log in Now' didn't work.", _snap(page))
                        page_loads.clear()
                        force_button.click(no_wait_after=True)
                        force_clicks += 1
                        last_force_click = time.monotonic()
                elif page_loads:
                    page.wait_for_load_state("domcontentloaded")
                    if logged_in is not None and logged_in.is_visible():
                        return
                    if password_box.is_visible():
                        raise TradeflowError(wrong, _snap(page))
                    if logged_in is None:
                        page.wait_for_timeout(int(settle * 1000))
                        if not (force_button is not None and force_button.is_visible()) \
                                and not password_box.is_visible():
                            return
            except TradeflowError:
                raise
            except Exception:
                pass
            page.wait_for_timeout(250)
    finally:
        page.remove_listener("domcontentloaded", on_load)
    raise TradeflowError("Tradeflow login didn't complete in time, check your ID and password.", _snap(page))


def _logout(page) -> None:
    text = CONFIG["logout_text"]
    if not text:
        return
    for frame in list(_frames(page)):
        try:
            link = frame.get_by_text(text, exact=True).first
            if link.count() and link.is_visible():
                link.click(timeout=5_000)
                page.wait_for_timeout(1_500)
                return
        except Exception:
            pass

def _frames(page):
    for tab in page.context.pages:
        yield from tab.frames


def _wait_for_frame(page, selector: str, timeout_ms: int, what: str, visible: bool = False):
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        for frame in list(_frames(page)):
            try:
                found = frame.locator(selector).first
                if found.count() and (not visible or found.is_visible()):
                    return frame
            except Exception:
                pass
        page.wait_for_timeout(250)
    raise TradeflowError(f"Couldn't find {what} on Tradeflow.", _snap(page))


def _open_product_centre(page):
    timeout = CONFIG["search_timeout_ms"]
    org_selector = CONFIG["org_select_selector"]
    frame = _wait_for_frame(page, org_selector, timeout, "the organisation list (Gap Inc / …)")
    org = frame.locator(org_selector).first
    option = org.locator("option", has_text=CONFIG["org_label"]).first
    if not option.count():
        raise TradeflowError(f"'{CONFIG['org_label']}' isn't in Tradeflow's organisation list.", _snap(page))
    wanted = option.get_attribute("value")
    if org.input_value() != wanted:
        org.evaluate("el => el.setAttribute('data-tf-old', '1')")
        org.select_option(value=wanted, force=True)
        _wait_for_org(page, org_selector, wanted, timeout)

    label = CONFIG["product_centre_text"]
    frame = _wait_for_frame(page, f"text={label}", timeout, f"the '{label}' button")
    frame.get_by_text(label, exact=True).first.click()
    _wait_for_frame(page, CONFIG["search_box_selector"], timeout,
                    "the style search box after opening Product Management Centre", visible=True)


def _wait_for_org(page, selector: str, wanted: str, timeout_ms: int) -> None:
    fresh = f"{selector}:not([data-tf-old])"
    deadline = time.monotonic() + timeout_ms / 1000
    while time.monotonic() < deadline:
        for frame in list(_frames(page)):
            try:
                org = frame.locator(fresh).first
                if org.count() and org.input_value() == wanted:
                    return
            except Exception:
                pass
        page.wait_for_timeout(250)
    for frame in list(_frames(page)):
        try:
            if frame.locator(selector).first.input_value() == wanted:
                return
        except Exception:
            pass
    raise TradeflowError(f"Couldn't switch the organisation to {CONFIG['org_label']}.", _snap(page))


def _search_box_visible(page) -> bool:
    for frame in list(_frames(page)):
        try:
            if frame.locator(CONFIG["search_box_selector"]).first.is_visible():
                return True
        except Exception:
            pass
    return False


def _go_to_centre_home(page) -> None:
    """Click "Centre Home" and wait until the style search box is showing again."""
    selector = CONFIG["centre_home_selector"]
    if not selector:
        return
    try:
        frame = _wait_for_frame(page, selector, CONFIG["search_timeout_ms"], "the 'Centre Home' link")
        frame.locator(selector).first.click()
        _wait_for_frame(page, CONFIG["search_box_selector"], CONFIG["search_timeout_ms"],
                        "the style search box after clicking Centre Home", visible=True)
    except Exception:
        pass


_MARK_OLD = """sel => { window.__tfOld = true;
    document.querySelectorAll(sel).forEach(e => e.setAttribute('data-tf-old', '1')); }"""


def _mark_old(page) -> None:
    for frame in list(_frames(page)):
        try:
            frame.evaluate(_MARK_OLD, CONFIG["hs_code_span_selector"])
        except Exception:
            pass


def _search(page, style: str) -> HsLookup:
    _mark_old(page)
    if not _search_box_visible(page):
        _go_to_centre_home(page)
    frame = _wait_for_frame(page, CONFIG["search_box_selector"], CONFIG["search_timeout_ms"],
                            "the style search box", visible=True)
    box = frame.locator(CONFIG["search_box_selector"]).first
    box.click()
    box.press("Control+A")
    box.press("Backspace")
    box.press_sequentially(style, delay=CONFIG["typing_delay_ms"])
    box.press("Enter")

    found = _wait_for_result(page, style, allow_list=True)
    if found and found[0] == "list":
        _mark_old(page)
        found[1].click()
        found = _wait_for_result(page, style, allow_list=False)
    if not found:
        return HsLookup(style, note="Not found on Tradeflow (no HS code on the result page)")
    if found[0] == "timeout":
        return HsLookup(style, note="Tradeflow didn't load a result for this Style#")
    _, span, f = found
    result = _read_hs_code(style, span)
    result.page_html = _html(f)
    if CONFIG["check_style_on_page"] and not _shows_style(f, style):
        result.note = ("Tradeflow showed a different style's page — HS code "
                       f"{result.hs_code or ''} NOT used. See the screenshot.")
        result.hs_code = None
    return result


def _style_link(frame, style: str):
    pattern = re.compile(rf"^\s*0*{re.escape(style.lstrip('0'))}\s*$")
    link = frame.locator("a").filter(has_text=pattern).first
    return link if link.count() and link.is_visible() else None


def _wait_for_result(page, style: str, allow_list: bool):
    fresh = f"{CONFIG['hs_code_span_selector']}:not([data-tf-old])"
    wait_after_load = CONFIG["result_wait_ms"] / 1000
    loaded_at = None
    deadline = time.monotonic() + CONFIG["search_timeout_ms"] / 1000
    while time.monotonic() < deadline:
        new_frames = []
        for f in list(_frames(page)):
            try:
                span = f.locator(fresh).first
                if span.count():
                    return ("span", span, f)
                if not f.evaluate("() => window.__tfOld === true"):
                    new_frames.append(f)
            except Exception:
                pass
        if new_frames and all(_finished(f) for f in new_frames):
            loaded_at = loaded_at or time.monotonic()
            waited = time.monotonic() - loaded_at
            if allow_list and waited > min(2.0, wait_after_load):
                for f in new_frames:
                    try:
                        link = _style_link(f, style)
                        if link is not None:
                            return ("list", link)
                    except Exception:
                        pass
            if waited > wait_after_load:
                return None
        page.wait_for_timeout(250)
    return ("timeout",)


def _finished(frame) -> bool:
    try:
        return frame.evaluate("() => document.readyState") == "complete"
    except Exception:
        return False


def _shows_style(frame, style: str) -> bool:
    try:
        text = frame.locator("body").inner_text()
    except Exception:
        return False
    return re.search(rf"(?<!\d)0*{re.escape(style.lstrip('0'))}(?!\d)", text) is not None


def _html(frame) -> str | None:
    try:
        return frame.content()
    except Exception:
        return None


def _read_hs_code(style: str, span) -> HsLookup:
    raw = ""
    if CONFIG["hs_code_value_selector"]:
        hidden = span.locator(CONFIG["hs_code_value_selector"]).first
        if hidden.count():
            raw = hidden.get_attribute("value") or ""
    if not raw.strip():
        raw = span.inner_text()
    match = HS_CODE.search(raw)
    if not match:
        return HsLookup(style, note=f"No HS code filled in on Tradeflow ({raw.strip()[:40] or 'empty'})")
    return HsLookup(style, hs_code=re.sub(r"[.\s]", "", match.group())) # remove dots


def _page_shot(page) -> bytes | None:
    try:
        return page.context.pages[-1].screenshot(type="jpeg", quality=70, full_page=True)
    except Exception:
        return None


@dataclass
class Capture:
    screenshot: bytes | None
    debug_zip: bytes | None


def _snap(page) -> Capture:
    try:
        shot = page.screenshot(full_page=True)
    except Exception:
        shot = None
    out = io.BytesIO()
    try:
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
            if shot:
                zf.writestr("screenshot.png", shot)
            index = []
            for t, tab in enumerate(page.context.pages):
                for f, frame in enumerate(tab.frames):
                    name = f"tab{t}_frame{f}.html"
                    index.append(f"{name}  name={frame.name!r}  url={frame.url}")
                    try:
                        zf.writestr(name, frame.content())
                    except Exception as exc:
                        zf.writestr(name, f"<!-- couldn't read: {exc} -->")
            zf.writestr("frames.txt", "\n".join(index))
    except Exception:
        return Capture(shot, None)
    return Capture(shot, out.getvalue())
