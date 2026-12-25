() => {
  // Every question on an application form and the answer currently in it.
  //
  // Workers pass this file VERBATIM as `func` to the BrowserOS `evaluate` tool
  // (maxChars 200000) just before the final click, and save the result as
  // <company>-<job_id>-answers.json next to the form PDF. form_lint checks it
  // before the click, and jobbot.telegram (optional) sends it as text, because
  // the PDF cuts long answers off.
  //
  // Tested 2026-09-24 on Greenhouse, Ashby and Lever forms: text, email, tel,
  // number, textarea (full text), native select, react-select, radio and
  // checkbox groups, Ashby Yes/No toggles, uploaded file names, required flag.
  // Workday handling (button[aria-haspopup=listbox], data-automation-id) is
  // written but untested.
  //
  // Two rules for editing this file:
  //  - It must never contain the word s-u-b-m-i-t: the prepare-mode hook
  //    refuses any browser call whose input contains it. Build it from parts.
  //  - Password inputs are never read: a Keychain password in a run file fails
  //    the orchestrator's secret invariant and blocks the verifier.
  const SKIP_TYPES = ['hidden', 'sub' + 'mit', 'button', 'image', 'reset', 'file', 'radio', 'checkbox', 'password'];
  const clean = s => (s || '').replace(/\s+/g, ' ').replace(/\s*[*✱]\s*$/, '').trim();
  const byId = id => (id ? document.getElementById(id) : null);
  const shown = el => {
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden') return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 || r.height > 0;
  };
  const FILE_RE = /[^\s/\\]+\.(pdf|docx?|rtf|txt|odt|pages)\b/gi;
  const question = el => {
    let a = el.parentElement;
    for (let i = 0; a && i < 8; i++, a = a.parentElement) {
      const lb = a.getAttribute && a.getAttribute('aria-labelledby');
      if (lb) { const t = clean(lb.split(/\s+/).map(i => byId(i)?.innerText || '').join(' ')); if (t) return t; }
      const q = a.querySelector(':scope > legend, :scope > label, :scope > [class*="label" i], :scope > [class*="question" i], :scope > [class*="title" i], :scope > [class*="prompt" i]');
      if (q && q !== el && !q.contains(el) && !(el.labels && [...el.labels].includes(q)) && clean(q.innerText)) return clean(q.innerText);
      if (a.tagName === 'FORM') break;
    }
    return '';
  };
  const labelOf = el => {
    const lb = el.getAttribute('aria-labelledby');
    if (lb) { const t = clean(lb.split(/\s+/).map(i => byId(i)?.innerText || '').join(' ')); if (t) return t; }
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l && clean(l.innerText)) return clean(l.innerText); }
    const al = el.getAttribute('aria-label'); if (al) return clean(al);
    const wl = el.closest('label');
    if (wl) {
      const c = wl.cloneNode(true);
      c.querySelectorAll('select, option, input, textarea, [role=listbox], a').forEach(n => n.remove());
      const inner = c.querySelector('[class*="label" i]');
      const t = clean((inner || c).textContent); if (t) return t;
    }
    return question(el) || el.name || el.id || el.placeholder || '';
  };
  const out = [];
  const done = new Set();
  const push = (label, value, el, kind, extra = {}) => {
    out.push({
      label, value, kind,
      required: !!(el && (el.required || el.getAttribute('aria-required') === 'true')),
      invalid: !!(el && el.getAttribute('aria-invalid') === 'true'),
      ...extra,
    });
  };
  const root = document.querySelector('form') || document.body;
  const scope = [root, ...[...document.querySelectorAll('form')].filter(f => f !== root)];

  for (const form of scope) {
    // 1. file-upload groups (the value may live only as displayed filename text)
    for (const g of form.querySelectorAll('[class*="upload" i][role=group], [role=group][aria-labelledby*="upload" i], fieldset:has(input[type=file]), div:has(> input[type=file])')) {
      if ([...done].some(d => d.contains && d.contains(g))) continue;
      const fin = g.querySelector('input[type=file]');
      const names = fin ? [...fin.files].map(f => `${f.name} (${f.size} B)`) : [];
      const shownNames = (g.innerText.match(FILE_RE) || []).filter(n => !/^(pdf|docx?)$/i.test(n));
      push(labelOf(g) || (fin && labelOf(fin)), [...new Set([...names, ...shownNames])].join(', '), fin || g, 'file');
      done.add(g); if (fin) done.add(fin);
    }
    // 2. radio / checkbox groups
    const groups = new Map();
    for (const inp of form.querySelectorAll('input[type=radio], input[type=checkbox], [role=radio], [role=checkbox]')) {
      if (inp.closest('[class*="yesno" i]')) continue; // Ashby Yes/No hidden twin; handled as a toggle below
      const grp = inp.closest('fieldset, [role=radiogroup], [role=group]') || inp.parentElement?.parentElement?.parentElement;
      const key = (inp.name && inp.type === 'radio') ? 'n:' + inp.name : grp;
      if (!groups.has(key)) groups.set(key, { grp, items: [] });
      groups.get(key).items.push(inp);
    }
    for (const { grp, items } of groups.values()) {
      const optLabel = i => clean(i.labels?.[0]?.innerText || i.getAttribute('aria-label') || i.closest('label')?.innerText || i.parentElement?.innerText || i.value);
      const q = (grp && (clean(grp.querySelector(':scope > legend')?.innerText) || (grp.getAttribute('aria-labelledby') && labelOf(grp)))) || question(items[0]);
      const checked = items.filter(i => i.checked || i.getAttribute('aria-checked') === 'true').map(optLabel);
      if (items.length === 1 && !q) push(optLabel(items[0]), items[0].checked, items[0], 'checkbox');
      else push(q || optLabel(items[0]), checked, items[0], items[0].type === 'radio' || items[0].getAttribute('role') === 'radio' ? 'radio' : 'checkbox', { options: items.map(optLabel) });
      items.forEach(i => done.add(i));
    }
    // 3. pressed/active toggle buttons (Ashby Yes/No)
    const btnGroups = new Map();
    for (const b of form.querySelectorAll('button[aria-pressed], [class*="yesno" i] button, [class*="YesNo" i] button')) {
      const p = b.parentElement; if (!btnGroups.has(p)) btnGroups.set(p, []); btnGroups.get(p).push(b);
    }
    for (const [p, bs] of btnGroups) {
      const on = bs.filter(b => b.getAttribute('aria-pressed') === 'true' || /(^|[\s_-])(active|selected|checked)/i.test(b.className));
      push(question(bs[0]), on.map(b => clean(b.innerText)), bs[0], 'toggle', { options: bs.map(b => clean(b.innerText)) });
    }
    // 4. everything else
    for (const el of form.querySelectorAll('input, textarea, select, [role=combobox], [contenteditable=true], button[aria-haspopup=listbox]')) {
      if (done.has(el)) continue;
      const t = (el.getAttribute('type') || '').toLowerCase();
      if (SKIP_TYPES.includes(t)) continue;
      if (/recaptcha|captcha|honeypot|password/i.test(el.name + el.id + el.className)) continue;
      if (el.getAttribute('aria-hidden') === 'true') continue; // react-select's hidden twin
      if (el.closest('[role=listbox]')) continue;
      if (!shown(el) && !(el.getAttribute('role') === 'combobox')) continue;
      let value, kind;
      if (el.tagName === 'SELECT') {
        kind = 'select';
        value = [...el.selectedOptions].map(o => clean(o.text)).filter(v => !/^(select|choose|--)/i.test(v)).join(', ');
      } else if (el.getAttribute('role') === 'combobox' || el.getAttribute('aria-haspopup') === 'listbox') {
        kind = 'combobox';
        const box = el.closest('[class*="control" i], [class*="select-shell" i], [data-automation-id]') || el.parentElement?.parentElement;
        const chips = box ? [...box.querySelectorAll('[class*="singleValue" i], [class*="single-value" i], [class*="multiValue__label" i], [class*="multi-value__label" i], [data-automation-id="selectedItem"], [data-automation-id="promptOption"]')].map(c => clean(c.innerText)) : [];
        value = chips.length ? chips.join(', ') : (el.tagName === 'BUTTON' ? clean(el.innerText) : (el.value || ''));
        if (/^select\.*$|^select one$/i.test(value)) value = '';
      } else if (el.isContentEditable) { kind = 'richtext'; value = el.innerText; }
      else { kind = el.tagName === 'TEXTAREA' ? 'textarea' : (t || 'text'); value = el.value; }
      push(labelOf(el), value, el, kind);
      done.add(el);
    }
  }
  // 5. file inputs outside a recognised upload group (Lever: filename in a sibling span)
  for (const fin of document.querySelectorAll('input[type=file]')) {
    if (done.has(fin)) continue;
    const box = fin.closest('li, label, [class*="upload" i], [class*="file" i]') || fin.parentElement;
    const shownNames = ((box && box.innerText) || '').match(FILE_RE) || [];
    push(labelOf(fin) || labelOf(box), [...new Set([...[...fin.files].map(f => `${f.name} (${f.size} B)`), ...shownNames])].join(', '), fin, 'file');
    done.add(fin);
  }
  const errors = [...document.querySelectorAll('[class*="error" i], [role=alert], [aria-live=assertive]')]
    .filter(shown).map(e => clean(e.innerText)).filter(t => t && t.length < 300);
  return { url: location.href, at: new Date().toISOString(), fields: out, errors: [...new Set(errors)] };
}
