"""Persistent Chrome profile used for sites that need a logged-in session.

You log in manually once (`python -m career_assist login`); cookies are kept in browser_profile/
(git-ignored). The tool never sees or stores your passwords.
"""
from __future__ import annotations

import re
import time
from contextlib import contextmanager

from .config import ROOT

PROFILE_DIR = ROOT / "browser_profile"

LOGIN_PAGES = {
    "linkedin": "https://www.linkedin.com/login",
    "naukri": "https://www.naukri.com/nlogin/login",
    "hirist": "https://www.hirist.tech/login",
    "instahyre": "https://www.instahyre.com/login/",
}


@contextmanager
def browser_context(headless: bool = False):
    """A visible, real-Chrome window with the persistent profile (falls back to bundled Chromium)."""
    from playwright.sync_api import Error as PWError
    from playwright.sync_api import sync_playwright

    PROFILE_DIR.mkdir(exist_ok=True)
    with sync_playwright() as p:
        kwargs = dict(user_data_dir=str(PROFILE_DIR), headless=headless, viewport=None, locale="en-IN")
        try:
            ctx = p.chromium.launch_persistent_context(channel="chrome", **kwargs)
        except PWError:
            ctx = p.chromium.launch_persistent_context(**kwargs)
        try:
            yield ctx
        finally:
            ctx.close()


def login(sites: list[str], timeout_min: int = 15) -> None:
    """Open the login pages and wait until every site is logged in (detected automatically)."""
    with browser_context() as ctx:
        status = logged_in(ctx)
        todo = [s for s in sites if not status.get(s)]
        for s in sites:
            if s not in todo:
                print(f"[{s}] already logged in")
        if not todo:
            return
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        for i, site in enumerate(todo):
            tab = page if i == 0 else ctx.new_page()
            tab.goto(LOGIN_PAGES[site], wait_until="domcontentloaded")
        print(f"Log in to {', '.join(todo)} in the Chrome window (OTP/captcha are fine). "
              f"This finishes by itself once you're logged in (timeout {timeout_min} min).", flush=True)
        deadline = time.time() + timeout_min * 60
        while todo and time.time() < deadline:
            time.sleep(3)
            try:
                status = logged_in(ctx)
            except Exception:            # window closed by the user
                break
            for s in [s for s in todo if status.get(s)]:
                print(f"[{s}] logged in ✓", flush=True)
                todo.remove(s)
        if todo:
            print(f"Not logged in: {', '.join(todo)} - run login again.")
            return
        time.sleep(3)                    # let the sites finish writing cookies
    print("Session saved to browser_profile/.")


def logged_in(ctx) -> dict[str, bool]:
    """Detect a logged-in session from each site's auth cookie / post-login page."""
    cookies = ctx.cookies()
    names = {c["name"] for c in cookies}
    urls = [p.url for p in ctx.pages]
    return {
        "linkedin": "li_at" in names,
        # nauk_at is a short-lived token re-issued from the long-lived refresh cookie nauk_rt
        "naukri": bool({"nauk_at", "nauk_rt"} & names) or any("naukri.com/mnjuser" in u for u in urls),
        "hirist": _hirist_logged_in(ctx, urls),
        "instahyre": any(c["name"] == "sessionid" and "instahyre" in c.get("domain", "") for c in cookies)
                     or any(re.search(r"instahyre\.com/candidate/", u) for u in urls),
    }


def _hirist_logged_in(ctx, urls) -> bool:
    if any(re.search(r"hirist\.tech/(jobfeed|profile|applied-jobs)", u) for u in urls):
        return True
    if not any("hirist" in c.get("domain", "") for c in ctx.cookies()):
        return False
    try:                       # the API answers 401 to anonymous visitors
        r = ctx.request.get("https://gladiator.hirist.tech/auth/validate", timeout=10_000,
                            headers={"Origin": "https://www.hirist.tech", "Referer": "https://www.hirist.tech/"})
        return r.status == 200
    except Exception:
        return False
