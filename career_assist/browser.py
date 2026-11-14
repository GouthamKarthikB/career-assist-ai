"""Persistent Chrome profile used for sites that need a logged-in session.

You log in manually once (`python -m career_assist login`); cookies are kept in browser_profile/
(git-ignored). The tool never sees or stores your passwords.
"""
from __future__ import annotations

from contextlib import contextmanager

from .config import ROOT

PROFILE_DIR = ROOT / "browser_profile"

LOGIN_PAGES = {
    "linkedin": "https://www.linkedin.com/login",
    "naukri": "https://www.naukri.com/nlogin/login",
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


def login(sites: list[str]) -> None:
    with browser_context() as ctx:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        for i, site in enumerate(sites):
            tab = page if i == 0 else ctx.new_page()
            tab.goto(LOGIN_PAGES[site], wait_until="domcontentloaded")
        input(f"Log in to {', '.join(sites)} in the Chrome window, then press Enter here to save the session...")
    print("Session saved to browser_profile/.")
