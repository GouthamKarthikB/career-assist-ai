"""Render the tailored resume to HTML and PDF (via headless Chromium)."""
from __future__ import annotations

import calendar
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .config import TEMPLATES


def _fmt_month(value) -> str:
    s = str(value)
    if s.lower() == "present":
        return "Present"
    parts = s.split("-")
    if len(parts) >= 2 and parts[1].isdigit():
        return f"{calendar.month_abbr[int(parts[1])]} {parts[0]}"
    return s


_env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(["html"]))
_env.filters["fmt_month"] = _fmt_month


def render_html(resume: dict) -> str:
    return _env.get_template("resume.html").render(r=resume)


def _pdf_pages(path: Path) -> int:
    import re
    m = re.findall(rb"/Count (\d+)", path.read_bytes())
    return max((int(x) for x in m), default=1)


def html_to_pdf(html: str, out_path: Path, one_page: bool = True) -> None:
    """Print to A4. With one_page, shrink the print scale a little at a time (down to 80%) until it fits."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.set_content(html, wait_until="load")
        for scale in ((1.0, 0.96, 0.92, 0.88, 0.84, 0.8) if one_page else (1.0,)):
            page.pdf(path=str(out_path), format="A4", print_background=True, prefer_css_page_size=True, scale=scale)
            if _pdf_pages(out_path) == 1:
                break
        browser.close()
