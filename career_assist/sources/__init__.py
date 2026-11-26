"""Job listing sources.

Every source turns search results into `JobPosting` objects. Network access and parsing are kept
separate: the parse_* functions are pure (HTML/JSON in, postings out) so they can be tested offline.
"""
from __future__ import annotations

import re
import threading
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from bs4 import BeautifulSoup


class SourceBlocked(RuntimeError):
    """The site is rate-limiting or challenging us - stop using this source for the current run."""


@dataclass
class JobPosting:
    source: str
    external_id: str
    url: str
    title: str
    company: str
    location: str = ""
    posted_at: str = ""
    salary_text: str = ""
    experience_text: str = ""
    description: str = ""
    easy_apply: bool | None = None      # True = apply inside the platform, False = external site
    apply_url: str = ""
    skills: list[str] = field(default_factory=list)
    extra: dict = field(default_factory=dict)


_BLOCK_TAGS = ["p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "section", "tr"]


def html_to_text(html: str | None) -> str:
    """Readable plain text from an HTML fragment: block elements become lines, <li> becomes '- '."""
    soup = BeautifulSoup(html or "", "html.parser")
    for tag in soup.find_all(["button", "script", "style", "icon"]):
        tag.decompose()
    for li in soup.find_all("li"):
        li.insert(0, "- ")
    for tag in soup.find_all(_BLOCK_TAGS):
        tag.append("\n")
    lines = (re.sub(r"[ \t ]+", " ", ln).strip() for ln in soup.get_text().splitlines())
    return "\n".join(ln for ln in lines if ln and ln != "-")


def text_of(node) -> str:
    return re.sub(r"\s+", " ", node.get_text(" ")).strip() if node else ""


def salary_max_lpa(text: str | None) -> float | None:
    """Best-effort upper bound of a salary string in lakhs per annum; None if unknown/undisclosed.

    Handles '12-20 Lacs PA', '15 LPA', '1.2-1.8 Cr', and LinkedIn's '₹1,200,000.00/yr - ₹1,800,000.00/yr'.
    """
    t = (text or "").lower().replace(",", "")
    if not t or "not disclosed" in t or re.search(r"/\s*(mo|month|hr|hour)|per month|monthly", t):
        return None
    nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", t)]
    if not nums:
        return None
    top = max(nums)
    if re.search(r"\bcr|crore", t):
        return top * 100
    if top >= 10_000:                       # absolute rupees
        return round(top / 100_000, 2)
    if re.search(r"lac|lakh|lpa|\bl\b|\dl\b", t):
        return top
    return None


def experience_min_years(text: str | None) -> float | None:
    """Minimum years from strings like '2-5 Yrs', '3+ years', '4 yrs'; None if absent."""
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:-|to|\+|\s*yrs?|\s*years?)", (text or "").lower())
    return float(m.group(1)) if m else None


def read_url(req, timeout: int = 30) -> str:
    """urlopen's timeout is per socket read, so a server that never answers can hang a run for hours
    (seen on an Oracle careers board). This puts a hard wall-clock limit on the whole request."""
    box: dict = {}

    def work():
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                box["text"] = r.read().decode("utf-8", errors="replace")
        except BaseException as e:          # noqa: BLE001 - re-raised in the caller's thread
            box["err"] = e

    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(timeout * 2)
    if t.is_alive():
        raise TimeoutError(f"no answer within {timeout * 2}s from {urllib.parse.urlparse(req.full_url).netloc}")
    if "err" in box:
        raise box["err"]
    return box["text"]
