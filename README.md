# Career Assist AI

An AI-powered career assistant that analyses job descriptions (JDs) against a candidate's verified
profile, computes an **explainable match score**, and generates **tailored, ATS-friendly resumes**,
without fabricating experience.

Built with Python, the Google Gemini API, Pydantic structured outputs, Jinja2 and Playwright (PDF rendering).

## Key ideas

- **Single source of truth.** The candidate maintains one *master profile* (YAML) containing every true fact.
- **Grounded generation.** The LLM may only *select, reorder and rephrase* profile content. A validation
  layer drops skills that are not in the profile and reverts any bullet that introduces technologies
  absent from the original. Every correction is logged in an audit trail.
- **Explainable scoring.** Score = 70% required-skill coverage + 15% nice-to-have coverage
  + 15% experience fit. It is deterministic and computed from the LLM's skill extraction.
- **Filters.** Minimum salary and a company exclusion list.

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

## Roadmap

- [x] Phase 1: JD analysis, match scoring, grounded resume tailoring, PDF export
- [ ] Phase 2: listing discovery and application tracker (SQLite)
- [ ] Phase 3: review dashboard (Streamlit)
- [ ] Phase 4: assisted application workflow
- [ ] Phase 5: outreach message drafting
- [ ] Phase 6: scheduling and analytics
