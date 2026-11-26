"""Answer bank for application forms.

Every answer comes from the master profile, the settings `candidate:` block, or private/answers.yaml.
If a required question can't be answered from those facts, the bank returns None and the application
is NOT submitted - the question is saved to private/answers_pending.yaml so you can add an answer once.
"""
from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field

import yaml

from .config import PRIVATE, experience_years
from .profile_text import profile_as_text

ANSWERS_FILE = PRIVATE / "answers.yaml"
PENDING_FILE = PRIVATE / "answers_pending.yaml"


@dataclass
class Question:
    label: str
    kind: str = "text"          # text | number | tel | email | url | textarea | select | radio | checkbox
    options: list[str] = field(default_factory=list)
    required: bool = False


def load_answers() -> dict:
    if ANSWERS_FILE.exists():
        return yaml.safe_load(ANSWERS_FILE.read_text(encoding="utf-8")) or {}
    return {}


CITIES = ["bangalore", "bengaluru", "hyderabad", "chennai", "pune", "mumbai", "navi mumbai", "delhi",
           "new delhi", "noida", "greater noida", "gurgaon", "gurugram", "kolkata", "ahmedabad", "jaipur",
           "kochi", "cochin", "coimbatore", "indore", "chandigarh", "mysore", "mysuru", "trivandrum",
           "thiruvananthapuram", "bhubaneswar", "lucknow", "nagpur", "vadodara", "visakhapatnam", "mangalore"]
_CITY_ALIASES = {"bengaluru": "bangalore", "gurugram": "gurgaon", "new delhi": "delhi", "cochin": "kochi",
                 "mysuru": "mysore", "thiruvananthapuram": "trivandrum", "navi mumbai": "mumbai",
                 "greater noida": "noida"}


_STATE_OF = {"bangalore": "Karnataka", "mysore": "Karnataka", "mangalore": "Karnataka", "hyderabad": "Telangana",
             "chennai": "Tamil Nadu", "coimbatore": "Tamil Nadu", "pune": "Maharashtra", "mumbai": "Maharashtra",
             "nagpur": "Maharashtra", "delhi": "Delhi", "noida": "Uttar Pradesh", "gurgaon": "Haryana",
             "kolkata": "West Bengal", "ahmedabad": "Gujarat", "kochi": "Kerala", "trivandrum": "Kerala"}


def _city(name: str) -> str:
    n = re.sub(r"\s+", " ", (name or "").lower()).strip()
    return _CITY_ALIASES.get(n, n)


def _norm(s: str) -> str:
    # accents ignored: Workday lists "Karnātaka", our answer is "Karnataka"
    s = "".join(c for c in unicodedata.normalize("NFKD", s or "") if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s.lower()).strip()


def _num(x: float) -> str:
    return f"{x:g}"


def _option_range(text: str, money: bool) -> tuple[float, float] | None:
    t = text.lower().replace(",", "")
    nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", t)]
    if not nums:
        return None
    if money and re.search(r"lakh|lac|lpa|\bl\b|\dl\b", t) and max(nums) < 1000:
        nums = [n * 100_000 for n in nums]
    if money and re.search(r"\bcr|crore", t):
        nums = [n * 10_000_000 for n in nums]
    if re.search(r"above|more than|over|\+|or more|and above|greater", t):
        return nums[0], float("inf")
    if re.search(r"less than|below|under|up ?to|upto|<", t):
        return 0.0, nums[0]
    if len(nums) >= 2:
        return nums[0], nums[1]
    return nums[0], nums[0]


def pick_range(options: list[str], value: float, money: bool = False) -> str | None:
    """The option whose numeric range contains `value` ('8,00,000 to 11,00,000 INR', '1-3 years', '15+ LPA')."""
    ranges = [(o, r) for o in options if (r := _option_range(o, money)) is not None]
    for o, (lo, hi) in ranges:                  # half-open first, so 15 LPA picks "15 to 20", not "11 to 15"
        if lo <= value < hi:
            return o
    for o, (lo, hi) in ranges:
        if lo <= value <= hi:
            return o
    return None


def pick_option(answer: str | list[str], options: list[str]) -> str | None:
    """Choose the option that matches an answer (or the first match from a preference list)."""
    prefs = answer if isinstance(answer, list) else [answer]
    opts = [(o, _norm(o)) for o in options if o and not re.match(r"^(select|choose)\b", _norm(o))]
    for pref in prefs:
        p = _norm(str(pref))
        if not p:
            continue
        for o, n in opts:
            if n == p:
                return o
        for o, n in opts:
            # a bare prefix only for longer answers: "BE" must never pick "Below Upper-Secondary"
            if (len(p) >= 4 and n.startswith(p)) or re.search(rf"(?<![a-z0-9]){re.escape(p)}(?![a-z0-9])", n):
                return o
    return None


class AnswerBank:
    def __init__(self, profile: dict, settings: dict, answers: dict | None = None, use_llm: bool = True):
        self.profile = profile
        self.settings = settings
        self.current_job: dict | None = None     # set by the applier: answers "Applying for" questions
        self.answers = answers if answers is not None else load_answers()
        cand = settings.get("candidate") or {}
        search = settings.get("search") or {}
        contact = profile.get("contact") or {}
        self.years = experience_years(profile)
        self.facts = {
            "current_ctc_lpa": cand.get("current_ctc_lpa"),
            "expected_ctc_lpa": cand.get("expected_ctc_lpa"),
            "notice_period": cand.get("notice_period", "Immediate"),
            "notice_days": 0 if "immediate" in str(cand.get("notice_period", "immediate")).lower() else None,
            "current_city": (contact.get("location") or "").split(",")[0].strip(),
            "preferred_locations": search.get("locations") or [],
            "willing_to_relocate": True,
            "willing_onsite": True,
            "authorized_india": True,
            "needs_sponsorship": False,
            "currently_employed": True,
            "citizenship": None,          # set in private/answers.yaml
            **(self.answers.get("facts") or {}),
        }
        self.custom = self.answers.get("custom") or []
        self.source_text = profile_as_text(profile)
        self._skills_text = self.source_text.lower()
        self.use_llm = use_llm
        self.unanswered: list[str] = []
        self.flags: set[str] = set()       # e.g. location_mismatch - the applier skips such jobs

    # ---- public --------------------------------------------------------------------------------
    def answer(self, q: Question) -> str | None:
        if not re.sub(r"[\s*:?]", "", q.label or ""):      # a question we can't read is never answered
            if q.required:
                self.unanswered.append("(unreadable question)")
            return None
        raw = self._custom(q)
        if raw is None:
            raw = self._rules(q)
        if raw is None and self.use_llm and q.required:   # never spend LLM calls on optional fields
            raw = self._llm(q)
        if raw is None:
            if q.required:
                self.unanswered.append(q.label)
            return None
        if q.options:
            got = pick_option(raw, q.options)
            if got is None and q.required:
                self.unanswered.append(q.label)
            return got
        return str(raw[0] if isinstance(raw, list) else raw)

    def has_skill(self, name: str) -> bool:
        s = _norm(name).strip(" ?.:")
        s = re.sub(r"\b(framework|language|programming|development|the)\b", "", s).strip()
        variants = {s, s.replace(".js", ""), s.replace("js", "").strip(), s.replace(" ", "")}
        return any(v and re.search(rf"(?<![a-z0-9]){re.escape(v)}(?![a-z0-9])", self._skills_text)
                   for v in variants if len(v) >= 2)

    # ---- sources -------------------------------------------------------------------------------
    def _custom(self, q: Question):
        for item in self.custom:
            if re.search(item.get("match", "^$"), q.label, re.I):
                return item.get("answer")
        return None

    def _money(self, lpa, q: Question):
        if lpa in (None, ""):
            return None
        lpa = float(lpa)
        label = _norm(q.label)
        if q.options:                                  # salary bands: pick the band containing the figure
            monthly = bool(re.search(r"month", label))
            band = pick_range(q.options, lpa * 100_000 / (12 if monthly else 1), money=True)
            return band or [_num(lpa)]
        if re.search(r"lakh|lac|lpa|\bl\b", label):
            return _num(lpa)
        if re.search(r"month", label):
            return str(round(lpa * 100_000 / 12))
        return str(round(lpa * 100_000))          # plain number fields expect rupees

    def _city_answer(self):
        city = self.facts.get("current_city") or ""
        if not city:
            return None
        state = self.facts.get("state") or _STATE_OF.get(_city(city), "")
        return [f"{city}, {state}", city] if state else [city]

    def _years(self, q: Question, years: float):
        if q.options:
            return pick_range(q.options, years) or [str(math.floor(years)), _num(years)]
        return str(math.floor(years))     # whole number: many forms reject "1.5"; rounding down stays honest

    def _rules(self, q: Question):  # noqa: C901 - a flat list of rules is the clearest form here
        L = _norm(q.label)
        f = self.facts
        contact = self.profile.get("contact") or {}
        name = (self.profile.get("name") or "").split()
        yes, no = ["Yes"], ["No"]

        # identity / contact
        if re.search(r"first name|given name", L):
            return name[0] if name else None
        if re.search(r"last name|surname|family name", L):
            return " ".join(name[1:]) or None
        if re.search(r"^(full )?name\b|\b(your|full|candidate'?s?|applicant'?s?) name\b", L) and \
           not re.search(r"company|employer|organi[sz]ation|school|college|university|reference|father|mother", L):
            return self.profile.get("name")
        # postal address - only from facts you add to private/answers.yaml (never invented)
        if re.search(r"postal|pin ?code|zip", L):
            return f.get("postal_code") or None
        if re.search(r"\b(state|province|region)\b", L) and len(L) < 40 and \
                not re.search(r"please state|statement|country", L):
            return f.get("state") or None
        if re.search(r"\baddress\b", L) and not re.search(r"e-?mail|ip address", L):
            if re.search(r"line\s*[2-9]", L):          # the whole address goes in line 1; don't repeat it
                return None
            return f.get("address") or None
        # "What was your HP email address?" / "former employee email" - not your personal email
        if re.search(r"e-?mail|^\S+@\S+\.\S+$", L) and not re.search(r"\bwas your\b|previous|former|employee|"
                                                                      r"manager|referr", L):
            return contact.get("email")                     # placeholder like you@example.com too
        if re.search(r"country code|phone country", L):
            return ["India (+91)", "+91", "India"]
        if re.search(r"^country\b|country of residence|which country|current country", L):
            return ["India"]
        if re.search(r"(phone|device) type|type of phone", L):
            return ["Mobile", "Mobile Phone", "Cell", "Cell Phone", "Personal Mobile"]
        if re.search(r"phone|mobile|contact number", L) and not re.search(r"extension|\bext\b", L):
            digits = re.sub(r"\D", "", str(contact.get("phone") or ""))
            return digits[-10:] if len(digits) >= 10 else None
        if re.search(r"linkedin", L) and not re.search(r"how did you", L):
            return contact.get("linkedin") or None
        if re.search(r"github", L):
            return contact.get("github") or None
        if re.search(r"portfolio|website|personal site", L):
            return contact.get("github") or contact.get("linkedin") or None

        # "Have you (previously / ever) been employed by HP?", "Are you a current or former employee of X?"
        # - only Yes if X is one of YOUR employers (checked before the generic "currently employed" rule)
        m = re.search(r"(?:employed\s+(?:by|for|at|with)|worked\s+(?:for|at))\s+([a-z0-9&.\- ]{1,40}?)(?=[?.,*]|\s+(?:before|"
                      r"previously|in the past|or|and|if)\b|$)|(?:current or former|former|ex-?)\s*employee\s+of\s+"
                      r"([a-z0-9&.\- ]{2,40}?)(?=[?.,*]|$)|"
                      r"\b(?:an?\s+)?(?:existing|current|former)\s+([a-z0-9&.\-]{2,30})\s+employee", L)
        if m and (q.kind in ("radio", "select", "checkbox") or q.options):
            from .blocklist import normalize
            key = normalize(m.group(1) or m.group(2) or m.group(3))
            employers = [normalize(e.get("company", "")) for e in self.profile.get("experience") or []]
            mine = key and any(e == key or (min(len(e), len(key)) >= 3 and (e in key or key in e)) for e in employers if e)
            return yes if mine else no
        # compensation & notice
        if re.search(r"expected (ctc|salary|compensation|pay)|salary expectation|desired (salary|pay|ctc|compensation)|"
                     r"salary requirement|minimum (annual |yearly )?(salary|ctc|compensation)|required (salary|ctc)|"
                     r"(salary|ctc|compensation|pay)\b.{0,30}\bexpecting|expecting\b.{0,30}\b(salary|ctc|compensation)", L):
            return self._money(f["expected_ctc_lpa"], q)
        if re.search(r"\bctc\b|salary|compensation|\bpackage\b", L) and not re.search(r"expect|desired|hike", L):
            return self._money(f["current_ctc_lpa"], q)
        # which job ("Applying For", "Position applied for") - the job being applied to
        if self.current_job and re.search(r"applying for|position (applied|you are applying)|role (applied|you are applying)|"
                                          r"^(position|role)\s*\*?$|which (position|role|job)", L):
            # a plain "Job Title" box is YOUR title (work history), never the job you're applying to
            title = str(self.current_job.get("title") or "")
            core = re.split(r"\s[-|(–]\s?|\(|,", title)[0].strip()
            return [title, core] + [w for w in re.findall(r"[A-Za-z+#.]{3,}", core)]
        # a start DATE ("Date Available", "Earliest start date") - only for immediate joiners: today
        if re.search(r"date available|available (start )?date|(earliest |possible )?(start|joining) date|"
                     r"date (you can|of) (join|start)|availability date", L) and f["notice_days"] == 0:
            from datetime import date
            d = date.today()
            if q.kind == "date" or re.search(r"yyyy[-/]mm[-/]dd", L):
                return d.strftime("%Y-%m-%d")
            if re.search(r"mm[-/]dd[-/]yyyy", L):
                return d.strftime("%m/%d/%Y")
            if re.search(r"dd[-/]mm[-/]yyyy", L):
                return d.strftime("%d/%m/%Y" if "/" in L else "%d-%m-%Y")
            return d.strftime("%d %B %Y")                  # unambiguous when no format is shown
        if re.search(r"notice period|how soon can you join|when can you (join|start)|earliest (start|joining)|"
                     r"available to (start|join)|availability to (start|join)", L):
            if q.kind == "number" or re.search(r"\bdays?\b|\bweeks?\b", L):
                return None if f["notice_days"] is None else str(f["notice_days"])
            return [f["notice_period"], "Immediate", "Immediately", "0", "15 days or less", "Less than 15",
                    "15 days"]
        if re.search(r"immediate(ly)? (joiner|join|start)|join immediately|start immediately", L):
            return yes if f["notice_days"] == 0 else no

        # experience
        m = re.search(r"(?:years?.{0,40}?(?:experience|exp|worked).{0,15}?|^(?:exp|experience|yrs of exp)\s*)"
                      r"\b(?:with|in|on|using|of)\s+(.+)$", L)
        if m and not re.search(r"total|overall|professional|work experience\??$", m.group(1)):
            skill = re.sub(r"\(.*?\)|[?*]|\.$", "", m.group(1)).strip()
            # "years in AI/ML Engineer" -> the skill is "AI/ML"; any part present in the profile counts
            skill = re.sub(r"\b(engineer(ing)?|developer|development|role|position|domain|field)\b", "", skill).strip()
            parts = [s.strip() for s in re.split(r"[/,&]| and | or ", skill) if s.strip()]
            known = self.has_skill(skill) or any(self.has_skill(p) for p in parts)
            return self._years(q, self.years if known else 0)
        if re.search(r"(total|overall|relevant|professional|work|years of) (experience|exp)|how many years|"
                     r"\byrs\b.{0,8}\bexp|^(total )?exp(erience)?\b", L):
            return self._years(q, self.years)
        m = re.search(r"(?:experience|knowledge|hands-on|worked|employed|familiar|proficien\w*|expertise)\s+"
                      r"(?:with|in|on|using|for|at)\s+(.+?)\??\*?$", L)
        if m and (q.kind in ("radio", "select", "checkbox") or q.options):
            thing = re.sub(r"\b(in the past|before|previously|earlier|so far|ever)\b|[?*]", "", m.group(1)).strip()
            from .blocklist import normalize
            key = normalize(thing)
            employers = [normalize(e.get("company", "")) for e in self.profile.get("experience") or []]
            if key and any(e == key or (min(len(e), len(key)) >= 3 and (e in key or key in e))
                           for e in employers if e):
                return yes
            return yes if self.has_skill(thing) else no   # an unknown company or skill -> honestly "No"

        # location / work mode
        if re.search(r"\brelocat|\bcommut|\btravel|\breside\b|\bbased in\b|\blocated in\b|\blive in\b|"
                     r"comfortable (working|to work) (from|in|at)", L):
            prefs = {_city(x) for x in f["preferred_locations"]} | {_city(f["current_city"])}
            named = {_city(c) for c in CITIES if re.search(rf"\b{c}\b", L)}
            if named:                                  # a specific city: yes only if it's one of yours
                if named & prefs:
                    return yes
                self.flags.add("location_mismatch")    # honest "No" would just waste the application
                return no
            # "Are you located in US?" / "Do you reside in the European Union?" - a country, not a city
            m = re.search(r"\b(?:located|based|reside|residing|live|living)\s+in\s+(?:the\s+)?([a-z .]{2,30}?)\s*[?*.]*$", L)
            if m and "relocat" not in L:
                place = m.group(1).strip(" .")
                return yes if re.fullmatch(r"india|in|bharat", place) else no
            if "relocat" in L:
                return yes if f["willing_to_relocate"] else no
            if re.search(r"current (city|location)|where are you (based|located)", L):
                return self._city_answer()
            return yes if f["willing_to_relocate"] else no
        if re.fullmatch(r"(current |home )?(city|town)\s*\*?", L.strip()):   # a plain City box: just the city
            return self._city_answer()[-1]
        if re.search(r"current (city|location)|where are you (based|located)|^city\b|^location\b", L):
            return self._city_answer()
        if re.search(r"on-?site|work from office|wfo|hybrid|in-office|office \d+ days", L):
            return yes if f["willing_onsite"] else no

        # date of birth - only from facts, formatted the way the field asks
        if re.search(r"date of birth|\bdob\b|birth ?date|^dd[-/]mm[-/]yyyy$|^mm[-/]dd[-/]yyyy$", L):
            dob = f.get("date_of_birth")
            if not dob:
                return None
            d, m, y = re.split(r"[-/.]", str(dob))
            if q.kind == "date" or re.search(r"yyyy[-/]mm[-/]dd", L):
                return f"{y}-{m}-{d}"
            if re.search(r"mm[-/]dd[-/]yyyy", L):
                return f"{m}/{d}/{y}"
            sep = "/" if "/" in L else "-"
            return f"{d}{sep}{m}{sep}{y}"

        # diversity / EEO sections (long consent paragraphs - checked before keyword rules below)
        prefer_not = ["Prefer not to say", "I don't wish to answer", "I do not wish to answer", "I do not wish",
                      "Decline", "Prefer not"]
        if f.get("gender") and (re.search(r"\bgender\b|\bsex\b", L) or
                                (q.options and re.search(r"equal (employment )?opportunit|monitoring the effectiveness", L)
                                 and any(re.fullmatch(r"(male|female)", _norm(o)) for o in q.options))):
            return [f["gender"]] + prefer_not
        if re.search(r"equal (employment )?opportunit|diversity|\beeo\b|monitoring the effectiveness|"
                     r"gender|race|ethnic|hispanic|latino|disabilit|veteran|pronoun", L):
            return prefer_not

        # skills list ("Skills / Tech Stack", "Key skills") - from the profile's skills section only
        if not q.options and q.kind in ("text", "textarea") and \
                re.search(r"^(key |primary |technical |core )?skills?\s*(/|&|and|,)?\s*(tech(nology|nical)? stack|tools)?\s*\*?$|^tech(nology|nical)? stack", L):
            items = []
            for v in (self.profile.get("skills") or {}).values():
                for x in (v if isinstance(v, list) else str(v).split(",")):
                    x = str(x).strip()
                    if x and x.lower() not in {i.lower() for i in items}:
                        items.append(x)
            if items:
                return ", ".join(items[:15])

        # eligibility
        if re.search(r"\bsponsor|\bvisa\b", L):
            return yes if f["needs_sponsorship"] else no
        if re.search(r"authori[sz]ed|legally (eligible|permitted|allowed)|right to work|work permit", L):
            return yes if f["authorized_india"] else no
        # export-control screens: "citizen or permanent resident of ONE OR MORE of the countries listed: ..."
        if re.search(r"citizen", L) and re.search(r"countries (listed|below)|following countries|the countries are", L) \
                and (q.options or q.kind in ("radio", "select")):
            cit = str(f.get("citizenship") or "")
            if re.search(r"india", cit, re.I):
                return yes if re.search(r"\bindia\b", L) else no
            return None
        if re.search(r"citizen", L):
            return f.get("citizenship")
        if not q.options and re.search(r"^(name of (your )?)?(college|university|institut(e|ion)|school)"
                                       r"(\s*(/|or)\s*(college|university|institute))?\s*(name)?\s*\*?$", L):
            return (self.profile.get("education") or [{}])[0].get("institution") or None
        # field of study / major: the part of your degree after the dash ("B.E. - AI & ML")
        if re.search(r"^(field of study|major|speciali[sz]ation|discipline|branch)\b", L):
            edu = (self.profile.get("education") or [{}])[0].get("degree", "")
            field = re.split(r"\s[-–]\s|\bin\b", edu, maxsplit=1)[-1].strip() if re.search(r"\s[-–]\s|\bin\b", edu) else ""
            if not field:
                return None
            words = re.findall(r"[A-Za-z]+", field)
            return [field, field.replace("&", "and"), " ".join(words[:2])] + \
                (["Artificial Intelligence", "Machine Learning"] if re.search(r"artificial|machine learning", field, re.I) else [])
        if re.search(r"type of degree|which degree|highest (degree|qualification|education)|"
                     r"education(al)? (level|qualification)|^qualification|^degree", L):
            edu = (self.profile.get("education") or [{}])[0].get("degree", "")
            if q.options or q.kind in ("radio", "select"):
                return ["B.E", "BE", "Bachelor of Engineering", "B.Tech", "BTech", "Bachelor's", "Bachelor", "UG", "Under Graduate",
                        "Engineering", "Graduate", "Undergraduate"]
            return edu or None
        # "BE"/"B.E." matched case-sensitively on the original text - lowercase "be" is just a verb
        if re.search(r"\bbachelor|\bb\.?\s?tech\b|\bundergraduate|\bgraduat", L) or \
           re.search(r"\bB\.?\s?E\b", q.label):
            return yes
        if re.search(r"\bmaster|\bm\.?\s?tech\b|\bmba\b|\bph\.?\s?d\b|\bdoctorate", L):
            return no
        if re.search(r"currently (employed|working)", L):
            return yes if f["currently_employed"] else no
        if re.search(r"18 years|over 18|age of 18|at least 18", L):
            return yes
        if re.search(r"background (check|verification)|drug (test|screen)", L):
            return yes
        if re.search(r"english", L):
            return ["Professional", "Fluent", "Full professional", "Advanced", "Yes"]
        if re.search(r"how did you (hear|find|learn)", L):
            return ["LinkedIn", "Job board", "Naukri", "Online"]
        return None

    def _llm(self, q: Question):
        """Last resort: ask Gemini, but only accept confident, profile-grounded answers."""
        from pydantic import BaseModel, Field

        from .llm import generate_structured
        from .tailor import unsupported_terms

        class FormAnswer(BaseModel):
            answer: str = Field(description="The answer, or empty if the facts don't contain it")
            confident: bool = Field(description="True only if the answer follows directly from the facts")

        facts = yaml.safe_dump({k: v for k, v in self.facts.items() if v not in (None, "")}, sort_keys=False)
        prompt = (f"CANDIDATE PROFILE:\n{self.source_text}\n\nFACTS:\n{facts}\n"
                  f"TOTAL EXPERIENCE: {self.years:g} years\n\n"
                  f"FORM QUESTION: {q.label}\nFIELD TYPE: {q.kind}\n"
                  + (f"OPTIONS: {q.options}\n" if q.options else ""))
        system = ("You fill a job application form for the candidate. Answer ONLY from the profile and facts. "
                  "Never invent experience, skills, numbers, employers or personal details. If the facts do not "
                  "answer the question, return an empty answer with confident=false. If options are given, the "
                  "answer must be exactly one of them. For short free-text questions (e.g. 'why are you "
                  "interested'), you may write 1-2 honest sentences using only the profile summary and skills.")
        try:
            res = generate_structured(prompt, FormAnswer, system=system, temperature=0)
        except Exception:
            return None
        ans = (res.answer or "").strip()
        if not res.confident or not ans or unsupported_terms(ans, self.source_text):
            return None
        return ans


def save_pending(questions: list[str], job_label: str) -> None:
    """Append unanswerable questions to private/answers_pending.yaml (deduplicated)."""
    if not questions:
        return
    data = {}
    if PENDING_FILE.exists():
        data = yaml.safe_load(PENDING_FILE.read_text(encoding="utf-8")) or {}
    items = data.setdefault("questions", [])
    known = {i["question"] for i in items}
    for q in questions:
        if q not in known:
            items.append({"question": q, "first_seen": job_label})
            known.add(q)
    PENDING_FILE.parent.mkdir(parents=True, exist_ok=True)
    PENDING_FILE.write_text(
        "# Questions the bot could not answer from your profile. Add an answer for each under `custom:`\n"
        "# in private/answers.yaml, e.g.:  - {match: 'shift', answer: 'Yes'}\n"
        + yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
