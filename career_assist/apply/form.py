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
    if (el.placeholder) return txt(el.placeholder);
    let p = el.parentElement;
    for (let i = 0; i < 4 && p; i++, p = p.parentElement) {
      const t = txt(p.innerText); if (t && t.length < 300) return t;
    }
    return '';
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
      const legend = fs ? txt((fs.querySelector('legend') || fs).innerText) : labelOf(el);
      const id = prefix + (idx++); const options = [];
      group.forEach((r, j) => {
        r.setAttribute('data-ca', id + '-' + j);
        const l = labelFor(r) || r.closest('label');
        options.push(txt(l ? l.innerText : r.value));
      });
      out.push({id, type, label: legend, options,
                required: required || group.some(r => r.required) || !!(fs && fs.querySelector('[aria-required="true"]')),
                value: group.some(r => r.checked) ? 'checked' : ''});
      continue;
    }
    if (type === 'checkbox' && !(vis(el) || (labelFor(el) && vis(labelFor(el))))) continue;
    const id = prefix + (idx++); el.setAttribute('data-ca', id);
    const f = {id, type, label: labelOf(el), required, options: [],
               value: type === 'checkbox' ? (el.checked ? 'checked' : '') : (el.value || ''),
               combobox: el.getAttribute('role') === 'combobox' || !!el.getAttribute('aria-autocomplete')};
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
              uncheck: re.Pattern | None = None) -> list[str]:
    """Fill every empty field in `container`. Returns the labels of required fields left unanswered."""
    if not hasattr(container, "element_handle"):      # a Page was passed
        container = container.locator("body")
    fields = container.evaluate(_COLLECT_JS, f"ca{step}_")
    missing: list[str] = []
    for f in fields:
        loc = container.locator(f'[data-ca="{f["id"]}"]')
        kind, label = f["type"], f["label"] or ""
        try:
            if kind == "file":
                if resume_pdf and (_RESUME.search(label) or "pdf" in f.get("accept", "") or not f.get("accept")):
                    loc.set_input_files(resume_pdf)
                continue
            if kind == "checkbox":
                if uncheck and uncheck.search(label) and f["value"]:
                    loc.uncheck(force=True)
                elif not f["value"] and (f["required"] or _CONSENT.search(label)) and not (uncheck and uncheck.search(label)):
                    loc.check(force=True)
                continue
            if f["value"]:
                continue                          # pre-filled by the site (e.g. email, phone)
            q = Question(label=label, kind=_kind(kind), options=f["options"], required=bool(f["required"]))
            ans = bank.answer(q)
            if ans is None:
                if f["required"]:
                    missing.append(label)
                continue
            if kind == "select":
                loc.select_option(label=ans)
            elif kind == "radio":
                i = f["options"].index(ans)
                container.locator(f'[data-ca="{f["id"]}-{i}"]').check(force=True)
            else:
                loc.fill(ans)
                if f.get("combobox"):
                    loc.page.wait_for_timeout(1200)
                    loc.press("ArrowDown")
                    loc.press("Enter")
        except Exception as e:  # a single odd widget shouldn't crash the run
            if f["required"]:
                missing.append(f"{label} (fill error: {str(e).splitlines()[0][:80]})")
    return missing


def _kind(t: str) -> str:
    return {"select": "select", "radio": "radio", "textarea": "textarea", "number": "number",
            "tel": "tel", "email": "email", "url": "url", "checkbox": "checkbox"}.get(t, "text")
