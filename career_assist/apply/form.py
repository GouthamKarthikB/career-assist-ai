"""Generic form filling for any page: discover fields with their labels, answer them from the bank.

Works on a container (a dialog, a form, the page body). Fields are tagged with data-ca attributes so
they can be addressed reliably even when the site uses generated class names.
"""
from __future__ import annotations

import re

from ..answers import AnswerBank, Question

_COLLECT_JS = r"""
(root, prefix) => {
  const doc = root.ownerDocument || document;
  const vis = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  const txt = s => (s || '').replace(/\s+/g, ' ').trim();
  const labelFor = el => el.id ? doc.querySelector(`label[for="${CSS.escape(el.id)}"]`) : null;
  const labelOf = el => {
    if (el.getAttribute('aria-label')) return txt(el.getAttribute('aria-label'));
    const lb = el.getAttribute('aria-labelledby');
    if (lb) {
      const t = lb.split(/\s+/).map(id => doc.getElementById(id)).filter(Boolean).map(n => n.innerText).join(' ');
      if (txt(t)) return txt(t);
    }
    const l = labelFor(el); if (l && txt(l.innerText)) return txt(l.innerText);
    const l2 = el.closest('label'); if (l2 && txt(l2.innerText)) return txt(l2.innerText);
    const up = aboveLabel(el); if (up) return up;      // unlinked <label>/text right above the box
    if (el.placeholder) return txt(el.placeholder);
    let p = el.parentElement;
    for (let i = 0; i < 4 && p; i++, p = p.parentElement) {
      const t = txt(p.innerText); if (t && t.length < 300) return t;
    }
    return '';
  };
  // A short caption directly above a field that isn't linked with for= (e.g. <label>Full Name</label><input>):
  // only inside a wrapper that holds this one field, so a section heading is never taken as the label.
  const FIELDS = 'input:not([type=hidden]), select, textarea';
  const aboveLabel = el => {
    let p = el;
    for (let i = 0; i < 3 && p && p !== root; i++, p = p.parentElement) {
      if (i && p.querySelectorAll(FIELDS).length > 1) break;
      for (let s = p.previousElementSibling; s; s = s.previousElementSibling) {
        if (s.querySelector && s.querySelector(FIELDS)) break;
        const t = txt(s.innerText);
        if (t) { if (t.length <= 100) return t; break; }
      }
    }
    return '';
  };
  // Text of the nearest preceding sibling block (question shown as a <p> above a radio group).
  const prevText = n => {
    let p = n;
    for (let i = 0; i < 3 && p && p !== root; i++, p = p.parentElement) {
      for (let s = p.previousElementSibling; s; s = s.previousElementSibling) {
        const t = txt(s.innerText); if (t) return t;
      }
    }
    return '';
  };
  // Visible text of one option: its <label>, else the closest small text block around it.
  const optText = r => {
    const l = labelFor(r) || r.closest('label');
    const t = l ? txt(l.innerText) : ''; if (t) return t;
    let p = r.parentElement;
    for (let i = 0; i < 4 && p; i++, p = p.parentElement) {
      const tt = txt(p.innerText); if (tt && tt.length < 80) return tt;
    }
    return txt(r.value);
  };
  const out = []; let idx = 0; const seen = new Set();
  for (const el of root.querySelectorAll('input, select, textarea')) {
    const type = el.tagName === 'SELECT' ? 'select' : el.tagName === 'TEXTAREA' ? 'textarea'
               : (el.getAttribute('type') || 'text').toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset', 'search'].includes(type)) continue;
    if (type !== 'file' && type !== 'radio' && type !== 'checkbox' && !vis(el)) continue;
    const required = el.required || el.getAttribute('aria-required') === 'true';
    if (type === 'radio') {
      const fs = el.closest('fieldset');
      const key = el.name || (fs && (fs.id || fs.innerText.slice(0, 80))) || ('r' + idx);
      if (seen.has(key)) continue; seen.add(key);
      const group = el.name ? [...root.querySelectorAll(`input[type=radio][name="${CSS.escape(el.name)}"]`)] : [el];
      if (!group.some(r => vis(r) || (labelFor(r) && vis(labelFor(r))))) continue;
      const lg = fs && fs.querySelector('legend');
      const aria = txt(el.getAttribute('aria-label'));
      const before = prevText(fs || el);
      // question: <legend>, else the text block above the group, else the inputs' aria-label
      let legend = lg ? txt(lg.innerText) : '';
      if (!legend && before && (!aria || before.replace(/\*\s*$/, '').trim().startsWith(aria.slice(0, 25)))) legend = before;
      if (!legend) legend = aria || (fs ? txt(fs.innerText) : labelOf(el));
      const id = prefix + (idx++); const options = [];
      group.forEach((r, j) => {
        r.setAttribute('data-ca', id + '-' + j);
        const l = labelFor(r) || r.closest('label');
        if (l) l.setAttribute('data-ca-label', id + '-' + j);
        options.push(optText(r));
      });
      out.push({id, type, label: legend, options, checked: group.findIndex(r => r.checked),
                required: required || group.some(r => r.required) || /\*\s*$/.test(legend)
                          || !!(fs && fs.querySelector('[aria-required="true"]')),
                value: group.some(r => r.checked) ? 'checked' : ''});
      continue;
    }
    if (type === 'checkbox' && !(vis(el) || (labelFor(el) && vis(labelFor(el))))) continue;
    const id = prefix + (idx++); el.setAttribute('data-ca', id);
    const lab = labelFor(el) || el.closest('label'); if (lab) lab.setAttribute('data-ca-label', id);
    const label = labelOf(el);
    const above = prevText(el);
    const starred = /\*\s*$/.test(label) ||
      (/\*\s*$/.test(above) && label && above.replace(/\*\s*$/, '').trim().startsWith(label.slice(0, 25)));
    const f = {id, type, label, required: required || starred, options: [],
               value: type === 'checkbox' ? (el.checked ? 'checked' : '') : (el.value || ''),
               combobox: el.getAttribute('role') === 'combobox' || !!el.getAttribute('aria-autocomplete'),
               hint: el.placeholder || ''};
    if (type === 'select') {
      f.options = [...el.options].map(o => txt(o.text));
      const sel = el.options[el.selectedIndex];
      if (!sel || !sel.value || /^(select|choose)/i.test(txt(sel.text))) f.value = '';
    }
    if (type === 'file') f.accept = el.accept || '';
    out.push(f);
  }
  return out;
}
"""

_CONSENT = re.compile(r"agree|terms|consent|acknowledge|privacy|confirm that|certify", re.I)
_RESUME = re.compile(r"resume|cv|curriculum", re.I)


def fill_form(container, bank: AnswerBank, resume_pdf: str | None = None, step: int = 0,
              uncheck: re.Pattern | None = None, refill: bool = False, skip_within: str | None = None) -> list[str]:
    """Fill every empty field in `container`. Returns the labels of required fields left unanswered.
    `skip_within`: CSS selector of sections filled elsewhere (Workday work history) - never touched here."""
    if not hasattr(container, "element_handle"):      # a Page was passed
        container = container.locator("body")
    missing: list[str] = []
    handled: set = set()
    # Re-read the form before every action: React forms re-render after each change, which drops
    # the data-ca markers (and can reveal follow-up questions).
    for rnd in range(120):
        fields = container.evaluate(_COLLECT_JS, f"ca{step}_{rnd}_")
        f = next((x for x in fields if _key(x) not in handled), None)
        if f is None:
            break
        handled.add(_key(f))
        loc = container.locator(f'[data-ca="{f["id"]}"]')
        kind, label = f["type"], f["label"] or ""
        try:
            if skip_within and container.evaluate(
                    "(r, [id, s]) => { const e = r.querySelector(`[data-ca=\"${id}\"]`); return !!(e && e.closest(s)); }",
                    [f["id"], skip_within]):
                continue
            if kind == "file":
                if resume_pdf and (_RESUME.search(label) or "pdf" in f.get("accept", "") or not f.get("accept")):
                    loc.set_input_files(resume_pdf)
                continue
            if kind == "checkbox":
                if uncheck and uncheck.search(label) and f["value"]:
                    _choose(container, f, False, f"ca{step}_{rnd}")
                elif not f["value"] and (f["required"] or _CONSENT.search(label)) and not (uncheck and uncheck.search(label)):
                    _choose(container, f, True, f"ca{step}_{rnd}")
                continue
            if f["value"]:
                # pre-filled by the site (email, phone) - or a saved draft (Workday): with refill, any
                # field our own rules can answer is corrected; never the LLM, never fields we can't answer
                if refill and kind in ("text", "textarea", "number", "tel", "email", "url") and not f.get("combobox"):
                    llm, bank.use_llm = bank.use_llm, False
                    try:
                        want = bank.answer(Question(label=label, kind=_kind(kind), options=[], required=False))
                    finally:
                        bank.use_llm = llm
                    if want and want.strip() != str(f["value"]).strip():
                        loc.fill(want)
                    elif want is None and not f["required"] and re.search(r"address line\s*[2-9]", label, re.I) \
                            and str(f["value"]).strip() == str(bank.facts.get("address") or "").strip():
                        loc.fill("")                  # an older draft repeated the whole address here
                continue
            hint = f.get("hint") or ""
            qlabel = label
            if hint and hint not in label and re.search(r"(dd|mm|yy).*(dd|mm|yy)", hint, re.I):
                qlabel = f"{label} ({hint})"         # date format shown only as placeholder (mm/dd/yyyy)
            q = Question(label=qlabel, kind=_kind(kind), options=f["options"], required=bool(f["required"]))
            ans = bank.answer(q)
            if ans is None:
                if f["required"]:
                    missing.append(label)
                continue
            if kind == "select":
                loc.select_option(label=ans)
            elif kind == "radio":
                _choose(container, f, f["options"].index(ans), f"ca{step}_{rnd}")
            elif f.get("combobox"):
                _pick_suggestion(loc, ans)
            else:
                loc.fill(ans)
        except Exception as e:  # a single odd widget shouldn't crash the run
            if f["required"]:
                missing.append(f"{label} (fill error: {str(e).splitlines()[0][:80]})")
    return missing


def _pick_suggestion(loc, answer: str) -> None:
    """Autocomplete fields: click the suggestion that matches the answer (not just the first one -
    typing "India" must not pick "British Indian Ocean Territory")."""
    from ..answers import pick_option

    page = loc.page
    sel = ('[role="option"], [id*="-option-"], [class*="select__option"], [class*="option" i][class*="menu" i], '
           'li[class*="suggestion" i], [class*="autocomplete" i] li')

    def options():
        for _ in range(6):                       # suggestions may load from the server
            page.wait_for_timeout(500)
            ctrl = loc.get_attribute("aria-controls") or loc.get_attribute("aria-owns")
            scope = page.locator(f'[id="{ctrl}"]').locator('[role="option"], li') if ctrl else page.locator(sel)
            opts = []
            for o in scope.all()[:400]:          # pages can hold hundreds of hidden options (country lists)
                try:
                    if o.is_visible() and o.inner_text().strip():
                        opts.append(o)
                except Exception:
                    continue
                if len(opts) >= 40:
                    break
            if opts:
                return opts
        return []

    def type_(text: str) -> None:               # real key presses: many widgets ignore programmatic fill
        loc.click()
        loc.fill("")
        loc.press_sequentially(text, delay=60)

    type_(answer)
    opts = options()
    if not opts:                                 # long answer filtered everything out: retry with first word
        type_(answer.split()[0].strip("(),"))
        opts = options()
    if not opts:
        loc.fill("")                             # never fall back to "first suggestion" - it picked the wrong state
        raise RuntimeError("no suggestions for autocomplete field")
    texts = [o.inner_text().strip() for o in opts]
    choice = pick_option([answer, answer.split()[0].strip("(),")], texts)
    if choice is None:
        if len(opts) == 1:
            choice = texts[0]
        else:
            raise RuntimeError(f"no matching suggestion for '{answer}'")
    opts[texts.index(choice)].click()
    page.wait_for_timeout(500)


def _key(f: dict) -> tuple:
    return (f["type"], f["label"], tuple(f.get("options") or ()))


def _state(field: dict, want) -> bool:
    if field["type"] == "radio":
        return field.get("checked", -1) == want
    return bool(field["value"]) == want


def _choose(container, field: dict, want, prefix: str) -> None:
    """Select radio option `want` (index) or set a checkbox to `want` (bool), like a person would.

    Clicks the visible label first (many sites hide the real <input>), then the input, then a forced
    check. React-style forms replace the elements after each click (new ids, our markers gone), so
    success is verified by re-reading the form and looking the question up again by its label.
    """
    def fresh(n: int) -> dict | None:
        for f in container.evaluate(_COLLECT_JS, f"{prefix}_v{n}_"):
            if f["type"] == field["type"] and f["label"] == field["label"]:
                return f
        return None

    cur = field
    for n, attempt in enumerate(("label", "input", "force")):
        if n:
            cur = fresh(n)
            if cur is None:
                raise RuntimeError("field disappeared")
        if n and _state(cur, want):
            return
        ca = f'{cur["id"]}-{want}' if field["type"] == "radio" else cur["id"]
        box = container.locator(f'[data-ca="{ca}"]')
        label = container.locator(f'[data-ca-label="{ca}"]')
        try:
            if attempt == "label" and label.count() and label.first.is_visible():
                label.first.click(timeout=3000)
            elif attempt == "input" and box.is_visible():
                box.click(timeout=3000)
            elif attempt == "force":
                box.check(force=True, timeout=3000) if want is not False else box.uncheck(force=True, timeout=3000)
        except Exception:
            pass
        container.page.wait_for_timeout(500)
        if want is True:
            _accept_terms_popup(container.page)
    final = fresh(9)
    if final is None or not _state(final, want):
        raise RuntimeError("option did not stay selected")


_AGREE = re.compile(r"^\s*(i\s+)?(agree|accept)(\s+(all|terms))?(\s*(&|and)\s*continue)?\s*$", re.I)


def _accept_terms_popup(page) -> bool:
    """Some consent boxes open a Terms & Conditions popup and only tick once its AGREE button is
    clicked (EXL). Click that button if one is showing.

    The button may be a plain <div>/<span>, and may stay disabled until the terms are scrolled to the
    end - so scroll every scrollable box to the bottom first, then look for it by role, then by text."""
    try:
        page.evaluate("""() => { for (const e of document.querySelectorAll('*')) {
            if (e.scrollHeight > e.clientHeight + 20 && /(auto|scroll)/.test(getComputedStyle(e).overflowY))
                e.scrollTop = e.scrollHeight; } }""")
        page.wait_for_timeout(600)
    except Exception:
        pass
    candidates = [page.get_by_role("button", name=_AGREE), page.get_by_role("link", name=_AGREE),
                  page.get_by_text(_AGREE)]
    for loc in candidates:
        try:
            for i in range(min(loc.count(), 5)):
                b = loc.nth(i)
                if not b.is_visible():
                    continue
                b.scroll_into_view_if_needed(timeout=3000)
                try:
                    b.click(timeout=3000)
                except Exception:
                    try:
                        b.click(force=True, timeout=3000)
                    except Exception:
                        b.evaluate("e => e.click()")
                page.wait_for_timeout(800)
                return True
        except Exception:
            continue
    return False


def _kind(t: str) -> str:
    return {"select": "select", "radio": "radio", "textarea": "textarea", "number": "number",
            "tel": "tel", "email": "email", "url": "url", "checkbox": "checkbox", "date": "date"}.get(t, "text")
