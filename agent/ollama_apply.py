"""Experimental: let a local open-source model (Ollama) fill a job application in a browser.

Runs in its own venv (.venv-agent, browser-use) so it can't break the main bot. Nothing leaves this laptop:
the model runs locally through Ollama. By default it NEVER submits - it fills the form, stops, and reports
every field it filled so a human (or the main bot) can check the answers first.

    .venv-agent\\Scripts\\python agent\\ollama_apply.py <job url> [--model qwen3:4b] [--submit]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sys
import os
from pathlib import Path

import yaml

os.environ.setdefault("ANONYMIZED_TELEMETRY", "false")   # never send visited URLs or results anywhere
from browser_use import Agent, Browser, ChatOpenAI  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from career_assist.profile_text import profile_as_text  # noqa: E402  (pure function, no heavy deps)

RULES = """Rules you must follow:
- Use ONLY the facts below. Never invent experience, numbers, skills, dates or answers.
- If a REQUIRED question can't be answered from the facts, stop and report it as UNANSWERED.
- Skip optional fields you have no fact for.
- If the page is not a job application for this role (sales/contact/demo form, a different job, a login
  wall, a captcha), stop and report why.
- Upload the resume file when there is a resume/CV field.
"""


def facts_text() -> str:
    profile = yaml.safe_load((ROOT / "private/profile.yaml").read_text(encoding="utf-8"))
    answers = yaml.safe_load((ROOT / "private/answers.yaml").read_text(encoding="utf-8")) or {}
    settings = yaml.safe_load((ROOT / "private/settings.yaml").read_text(encoding="utf-8")) or {}
    cand = settings.get("candidate") or {}
    extra = [f"{k}: {v}" for k, v in (answers.get("facts") or {}).items()]
    extra += [f"{k}: {v}" for k, v in cand.items()]
    extra += [f"Question matching /{c['match']}/ -> {c['answer']}" for c in answers.get("custom") or []]
    return profile_as_text(profile) + "\n\nOther facts:\n" + "\n".join(extra)


async def run(url: str, model: str, submit: bool, max_steps: int) -> dict:
    # any OpenAI-compatible server: local Ollama by default, or a hosted open-source model via AGENT_BASE_URL/AGENT_API_KEY
    llm = ChatOpenAI(model=model, base_url=os.getenv("AGENT_BASE_URL", "http://localhost:11434/v1"),
                     api_key=os.getenv("AGENT_API_KEY", "ollama"), temperature=0)
    resume = str(ROOT / "output/base/resume.pdf")
    final = ("Then click the final Submit button." if submit else
             "Do NOT click Submit / Apply / Send at the end. Stop when every field is filled.")
    task = (f"Open {url} and fill in the job application form for this candidate. {final}\n"
            "At the end, reply with a JSON list of every field you filled: [{\"field\": ..., \"value\": ...}] "
            "plus any UNANSWERED required questions.\n\n" + RULES + "\nCandidate facts:\n" + facts_text())
    browser = Browser("chromium", headless=False, user_data_dir=str(ROOT / "private/agent_profile"))
    ws = ROOT / "private/agent_workspace"           # only the resume is put here for upload
    ws.mkdir(parents=True, exist_ok=True)
    shutil.copy(resume, ws / "resume.pdf")
    task += f"\n\nResume file to upload: {ws / 'resume.pdf'}"
    agent = Agent(task=task, llm=llm, browser=browser, workspace=str(ws), judge=False)
    hist = await agent.run(max_steps=max_steps)
    return {"done": hist.is_done(), "success": hist.is_successful(), "result": hist.final_result(),
            "steps": len(hist.history), "errors": [e for e in hist.errors() if e]}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("--model", default="qwen3:4b")
    ap.add_argument("--submit", action="store_true", help="actually submit (default: fill only)")
    ap.add_argument("--max-steps", type=int, default=40)
    a = ap.parse_args()
    print(json.dumps(asyncio.run(run(a.url, a.model, a.submit, a.max_steps)), indent=2, default=str))


if __name__ == "__main__":
    main()
