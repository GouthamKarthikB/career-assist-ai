# Career Assist AI

An AI-powered career assistant that analyses job descriptions (JDs) against a candidate's verified
profile, computes an **explainable match score**, and generates **tailored, ATS-friendly resumes**,
without fabricating experience.

Built with Python, the Google Gemini API, Pydantic structured outputs, Jinja2, Playwright, BeautifulSoup, SQLite and Streamlit.

## Key ideas

- **Single source of truth.** The candidate maintains one *master profile* (YAML) containing every true fact.
- **Grounded generation.** The LLM may only *select, reorder and rephrase* profile content. A validation
  layer drops skills that are not in the profile and reverts any bullet that introduces technologies
  absent from the original. Every correction is logged in an audit trail.
- **Explainable scoring.** Score = 70% required-skill coverage + 15% nice-to-have coverage
  + 15% experience fit. It is deterministic and computed from the LLM's skill extraction.
- **Filters.** Minimum salary and a company exclusion list.
- **Listing discovery + tracker.** Public listings are collected from LinkedIn and Naukri, cheaply
  pre-filtered (exclusion list, title relevance and exclusions, disclosed salary, experience range), de-duplicated across
  sources and stored in SQLite, then scored. Requests are rate-limited and searches rotate across runs.

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
pip install -r requirements.txt
playwright install chromium
copy .env.example .env          # then add your GEMINI_API_KEY
```

Create your private files (git-ignored):

```bash
mkdir private
copy data\sample_profile.yaml private\profile.yaml
copy config\settings.example.yaml private\settings.yaml
```

## Usage

```bash
python -m career_assist analyze jd.txt            # score a JD
python -m career_assist tailor jd.txt             # tailored resume -> output/<date>_<company>_<role>/
python -m career_assist base-resume               # render the untailored master resume
python -m career_assist check-company "Name"      # exclusion-list check
python -m pytest                                  # offline tests
```

### Listing discovery and tracker

```bash
python -m career_assist login                     # one-time: log in in the Chrome window (auto-detected)
python -m career_assist discover                  # search, pre-filter, store, fetch descriptions
python -m career_assist discover --source linkedin --max-queries 3
python -m career_assist score --limit 20          # Gemini analysis + match score -> shortlisted/skipped
python -m career_assist jobs --status shortlisted # review queue (highest score first)
python -m career_assist show 42 --full            # one listing with its analysis and description
python -m career_assist set-status 42 approved    # refused for companies on the exclusion list
python -m career_assist stats
```

- LinkedIn listings are read from the public (logged-out) job pages, so the logged-in account is not used.
- Naukri is read through a persistent Chrome profile (`browser_profile/`, git-ignored) that you log in to once.
  Keep the window visible; if Naukri shows a challenge, solve it in that window.
- The tracker lives in `private/tracker.db`. Status flow:
  `new -> shortlisted | skipped | blocked | duplicate -> approved -> applied -> interviewing | offer | rejected`.
- Tunables (searches per run, delays, posted-within days, title exclusions) are under `discovery:` and
  `search:` in the settings file.

### Review dashboard

```bash
python -m career_assist dashboard                 # opens http://localhost:8501
```

- Review queue sorted by match score, with filters (status, source, track, score, text search).
- Per listing: matched / missing skills, role summary, salary, experience, Easy Apply vs company site,
  full description, notes.
- Actions: approve, skip, mark applied, any other status; approve/apply are refused for excluded companies.
- One-click grounded resume tailoring with PDF download (guardrail corrections are shown).
- Score pending listings with Gemini from the sidebar; activity log of every status change.
- Nothing is submitted from the dashboard - approval only queues a listing for the next step.

### Automated applications and autopilot

```bash
copy confignswers.example.yaml privatenswers.yaml
python -m career_assist apply --dry-run --limit 3     # fill forms + screenshots, submit nothing
python -m career_assist apply --submit                # apply to approved jobs (daily cap applies)
python -m career_assist autopilot                     # discover -> score -> auto-approve -> tailor -> apply -> report
python -m career_assist schedule install             # hourly checks 09-22h, runs when the last run is 6+ h old
python -m career_assist schedule status | remove
```

- **Auto-approval:** shortlisted listings scoring at least `apply.auto_approve_min_score` are approved.
- **Truthful answers only:** form questions are answered from the profile, `candidate:` settings and
  `private/answers.yaml`. A required question that can't be answered from those facts is never guessed;
  the listing moves to `needs_review` and the question is saved to `private/answers_pending.yaml`.
- **Generic form engine:** fields are discovered with their labels (inputs, selects, radio groups,
  checkboxes, file uploads) and filled from the answer bank; the tailored resume is uploaded.
- **Safety:** exclusion list re-checked before every application, daily cap, random pauses, stop on
  security checks / logout / repeated errors, `apply.auto_submit: false` = dry run.
- Every run writes a report to `output/reports/`; screenshots go to `output/apply_screens/`.

## Roadmap

- [x] Phase 1: JD analysis, match scoring, grounded resume tailoring, PDF export
- [x] Phase 2: listing discovery (LinkedIn, Naukri) and tracker (SQLite)
- [x] Phase 3: review dashboard (Streamlit)
- [x] Phase 4: automated applications (LinkedIn Easy Apply, Naukri) with autopilot
- [ ] Phase 4b: company-site forms (Greenhouse, Lever, Workday, generic)
- [ ] Phase 5: outreach message drafting
- [ ] Phase 6: analytics (daily scheduling is done)
