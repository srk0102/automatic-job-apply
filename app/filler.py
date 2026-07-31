"""
Form filling in YOUR default Chrome profile.

Runs your Chrome, signed in as you, with your cookies and your IP — but against
a small working copy of the profile rather than the live one. Chrome
single-instance-locks its own directory, and on macOS driving it directly does
not produce a usable session at all, so we copy the few files that carry the
session and leave your real profile alone. You can keep browsing while it runs.

After submitting, the page is re-read. If the form is still there we find which
fields the site complained about, answer those, and submit again. "Clicked
submit" is not the same as "applied".
"""

from __future__ import annotations

import os
import platform
import shutil
from pathlib import Path

from playwright.sync_api import sync_playwright

from . import core

MAX_ATTEMPTS = 3          # initial submit + 2 correction rounds


WORK_PROFILE = core.DATA / "chrome-profile"   # used when no person is given

# Just the files that carry a logged-in session. Copying the whole profile means
# gigabytes and minutes; copying these means a few MB and under a second, and it
# leaves the real profile untouched so Chrome can stay open while we work.
SESSION_FILES = [
    "Local State",                       # top level: the cookie-encryption key
    "Default/Cookies",
    "Default/Network/Cookies",           # where newer Chrome actually keeps them
    "Default/Login Data",
    "Default/Login Data For Account",
    "Default/Web Data",                  # saved addresses and autofill
    "Default/Preferences",
    "Default/Secure Preferences",
]


def chrome_user_data() -> Path:
    """Your real Chrome profile directory."""
    system = platform.system()
    if system == "Windows":
        return Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "User Data"
    if system == "Darwin":
        return Path.home() / "Library" / "Application Support" / "Google" / "Chrome"
    return Path.home() / ".config" / "google-chrome"


def ensure_profile(who=None) -> Path:
    """
    Refresh the working profile from yours, then hand back its path.

    Your cookies decrypt here because the key lives in your login keychain and
    this runs as you, on your machine. Refreshed every run so a session you
    renewed in Chrome this morning is the one we use.
    """
    src = chrome_user_data()
    dest = who.chrome_dir if who is not None else WORK_PROFILE
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "Default" / "Network").mkdir(parents=True, exist_ok=True)

    for rel in SESSION_FILES:
        s = src / rel
        if not s.is_file():
            continue
        try:
            shutil.copy2(s, dest / rel)
        except Exception:
            pass                      # a locked file is not worth failing over
    return dest


# ── reading the form ──────────────────────────────────────────────────────────

_READ_FIELDS = """
() => {
  const lm = {};
  document.querySelectorAll('label').forEach(l => {
    const f = l.getAttribute('for'); if (f) lm[f] = (l.innerText||'').trim();
  });
  const label = (el) => (lm[el.id] || el.getAttribute('aria-label')
                        || el.getAttribute('placeholder') || el.name || '')
                        .replace(/\\s+/g,' ').replace(/\\*/g,'').trim();
  const clean = (t) => (t||'').replace(/\\s+/g,' ').replace(/\\*/g,'').trim();

  // The QUESTION a radio/checkbox group asks — never one of its own answers.
  // Reading the nearest text block made a country group come back labelled
  // "Australia", which no rule could answer, so a required field stayed blank.
  const groupLabel = (els) => {
    const el = els[0];
    const answers = new Set(els.map(e =>
      clean(lm[e.id] || e.value || e.innerText).toLowerCase()).filter(Boolean));
    const usable = (t) => t && t.length > 6 && t.length < 300
                       && !answers.has(t.toLowerCase());

    const fs = el.closest('fieldset');
    if (fs) {
      const lg = fs.querySelector('legend');
      if (lg && !/hidden/i.test(lg.className) && usable(clean(lg.innerText)))
        return clean(lg.innerText);
    }
    const grp = el.closest('[role=group], [role=radiogroup]');
    if (grp) {
      const al = grp.getAttribute('aria-label');
      if (usable(clean(al))) return clean(al);
      const by = grp.getAttribute('aria-labelledby');
      const n2 = by && document.getElementById(by);
      if (n2 && usable(clean(n2.innerText))) return clean(n2.innerText);
    }
    // A label/legend that belongs to the container rather than to one input.
    let n = el.parentElement;
    for (let i=0; i<7 && n; i++) {
      for (const lb of n.querySelectorAll(
             ':scope > label, :scope > legend, :scope > .label, :scope > div > label')) {
        const t = clean(lb.innerText);
        if (usable(t)) return t;
      }
      n = n.parentElement;
    }
    // Last resort: container text with the answer wording removed.
    n = el.parentElement;
    for (let i=0; i<7 && n; i++) {
      let t = clean(n.innerText);
      for (const a of answers) {
        if (a) t = t.split(a).join(' ');
      }
      t = clean(t).replace(/\\s*\\bYes\\b\\s*\\bNo\\b\\s*$/i,'').trim();
      if (t.length > 8 && t.length < 300) return t;
      n = n.parentElement;
    }
    return '';
  };
  // "Is this already answered?" — the retry pass depends on getting this right.
  // A react-select keeps its visible input EMPTY after you choose something
  // (the choice becomes a chip plus a hidden input), so reading .value alone
  // reports every dropdown as blank and the retry refills the whole form.
  const filled = (el) => {
    if (el.type === 'file') {
      if (el.files && el.files.length > 0) return true;
      const box = el.closest('div');
      return box ? /\\.(pdf|docx?|txt)\\b/i.test(box.innerText || '') : false;
    }
    if (el.value && String(el.value).trim()) return true;
    let n = el;
    for (let i = 0; i < 6 && n; i++) {
      if (n.querySelector && n.querySelector(
            '[class*=single-value], [class*=singleValue],' +
            '[class*=multi-value], [class*=multiValue]')) return true;
      if (n.querySelectorAll) {
        for (const h of n.querySelectorAll('input[type=hidden]'))
          if (h.value && String(h.value).trim() && h.value !== '0') return true;
      }
      n = n.parentElement;
    }
    return false;
  };

  const out = [], seen = new Set();

  document.querySelectorAll('input:not([type=hidden]), textarea, select').forEach(el => {
    if (el.type === 'checkbox' || el.type === 'radio') return;
    if (!el.offsetParent && el.type !== 'file') return;
    const key = el.id || el.name; if (!key || seen.has(key)) return;
    seen.add(key);
    out.push({
      kind: 'field', key, label: label(el) || (el.type==='file' ? 'Resume' : ''),
      type: el.tagName === 'SELECT' ? 'select' : (el.type || 'text'),
      required: el.required || el.getAttribute('aria-required') === 'true',
      invalid: el.getAttribute('aria-invalid') === 'true',
      done: filled(el),
      combo: el.getAttribute('role') === 'combobox'
          || !!el.getAttribute('aria-controls')
          || el.getAttribute('aria-haspopup') === 'true',
      // The dial-code picker inside the phone fieldset. It is labelled
      // "Country*", so it looks like an address field and gets answered
      // "United States" — but typing "+1" into the phone box sets it for us.
      phoneCountry: !!el.closest('fieldset.phone-input, [class*=phone-input]')
                    && el.type !== 'tel',
      options: el.tagName === 'SELECT'
        ? [...el.options].map(o => o.text.trim()).filter(Boolean) : [],
    });
  });

  // checkbox/radio sharing a name are ONE question, not N
  const byName = new Map();
  document.querySelectorAll('input[type=checkbox], input[type=radio]').forEach(el => {
    if (!el.offsetParent) return;
    const n = (el.getAttribute('name') || el.id || '').replace(/\\[\\]$/,'');
    if (!n) return;
    if (!byName.has(n)) byName.set(n, []);
    byName.get(n).push(el);
  });
  let gi = 0;
  byName.forEach((els) => {
    const lb = groupLabel(els) || label(els[0]); if (!lb) return;
    els.forEach((e,i) => e.setAttribute('data-jb', 'g'+gi+'-'+i));
    out.push({ kind:'group', key:'g'+gi, label: lb, type: els[0].type,
               done: els.some(e => e.checked),
               options: els.map(e => label(e) || e.value) });
    gi++;
  });

  // Ashby renders yes/no as <button> pairs — invisible to the selectors above
  const bg = new Map();
  document.querySelectorAll('button').forEach(b => {
    const t = (b.innerText||'').trim().toLowerCase();
    if ((t!=='yes' && t!=='no') || !b.offsetParent) return;
    if (!bg.has(b.parentElement)) bg.set(b.parentElement, []);
    bg.get(b.parentElement).push(b);
  });
  bg.forEach((btns) => {
    if (btns.length < 2) return;
    const lb = groupLabel(btns); if (!lb) return;
    btns.forEach((b,i) => b.setAttribute('data-jb', 'g'+gi+'-'+i));
    const chosen = btns.some(b => b.getAttribute('aria-pressed') === 'true'
                              || /selected|active/i.test(b.className));
    out.push({ kind:'buttons', key:'g'+gi, label: lb, type:'buttons',
               done: chosen, options: btns.map(b => b.innerText.trim()) });
    gi++;
  });

  return out;
}
"""

# Whatever the site is complaining about, with the field it belongs to.
_READ_ERRORS = """
() => {
  const lm = {};
  document.querySelectorAll('label').forEach(l => {
    const f = l.getAttribute('for'); if (f) lm[f] = (l.innerText||'').trim();
  });
  const out = [];
  document.querySelectorAll('[aria-invalid=true]').forEach(el => {
    const lb = (lm[el.id] || el.getAttribute('aria-label') || el.name || '')
                 .replace(/\\*/g,'').trim();
    if (lb) out.push(lb);
  });
  document.querySelectorAll('[role=alert], [class*=error], [class*=Error]').forEach(el => {
    if (!el.offsetParent) return;
    const t = (el.innerText||'').replace(/\\s+/g,' ').trim();
    if (t && t.length < 200) out.push(t);
  });
  return [...new Set(out)].slice(0, 10);
}
"""


def _sel(key: str) -> str:
    # Attribute form, never "#id" — Greenhouse gives EEO fields numeric ids and
    # "#605" is a CSS syntax error, which silently broke every one of them.
    return f'[id="{key}"]'


def _fill_one(page, f: dict, who, company: str, title: str) -> tuple:
    """Returns (ok, description)."""
    label, opts = f["label"], f.get("options") or []

    if f.get("type") == "file":
        if not who.resume.exists():
            return False, "resume file missing"
        # Target this input by id. Always using the first file input on the page
        # meant a retry re-uploaded onto the wrong control and attached twice.
        loc = page.locator(_sel(f["key"]))
        if loc.count() == 0:
            loc = page.locator('input[type=file]')
        loc.first.set_input_files(str(who.resume))
        return True, f"{label[:46] or 'Resume'} = {who.resume.name}"

    # Comboboxes decide their own answer after reading the open menu, so they
    # must not be short-circuited by the "no answer" check below.
    if f.get("combo"):
        ok, chosen = fill_combo_field(page, _sel(f["key"]), who, label, company, title)
        if ok:
            return True, f"{label[:46]} = {str(chosen)[:34]}"
        return False, f"dropdown did not take ({str(chosen)[:22]})"

    ans = who.answer(label, opts, company, title)
    if not ans:
        return False, "no answer"

    if f["kind"] in ("group", "buttons"):
        idx = core.best_option(ans, opts)
        if idx < 0:
            return False, f"no option matched '{ans[:24]}'"
        page.locator(f'[data-jb="{f["key"]}-{idx}"]').first.click(timeout=5000)
        return True, f"{label[:46]} = {opts[idx]}"

    if f["type"] == "select":
        idx = core.best_option(ans, opts)
        if idx < 0:
            return False, f"no option matched '{ans[:24]}'"
        page.locator(_sel(f["key"])).first.select_option(label=opts[idx], timeout=5000)
        return True, f"{label[:46]} = {opts[idx]}"

    page.locator(_sel(f["key"])).first.fill(str(ans), timeout=5000)
    return True, f"{label[:46]} = {str(ans)[:34]}"


def fill(page, job: dict, who, only_blank: bool = True) -> dict:
    """
    Fill what is still empty and leave the rest alone.

    Never rewrite a field that already has a value: Chrome may have autofilled
    it, the site may have restored a draft, or we may have set it on a previous
    pass. Retyping a good answer only risks breaking it.
    """
    fields = page.evaluate(_READ_FIELDS)
    company, title = job.get("company", ""), job.get("title", "")
    filled, skipped = [], []

    for f in fields:
        if not f["label"] or f.get("phoneCountry"):
            continue
        if only_blank and f.get("done"):
            continue
        try:
            ok, desc = _fill_one(page, f, who, company, title)
            (filled if ok else skipped).append(desc if ok else f"{f['label'][:46]} ({desc})")
        except Exception as e:
            skipped.append(f"{f['label'][:46]} ({str(e)[:30]})")

    return {"filled": filled, "skipped": skipped}


# Greenhouse's location menu uses none of role=listbox/role=option, so matching
# only on those found zero choices and silently left the field empty.
# :visible matters — the phone widget keeps a hidden 245-country list in the
# DOM at all times, and an unfiltered [role=option] match hit that instead of
# the menu we had just opened.
_MENU = ('[role=listbox]:visible, [class*="__menu"]:visible, '
         '[class*="menu-list"]:visible, ul[id*="listbox"]:visible')
_OPTION = ('[role=option]:visible, [class*="__option"]:visible, '
           '[class*="-option"]:visible, li:visible')


def _open_options(page):
    """The visible option list, whatever the widget calls it."""
    for scope in (_MENU, None):
        base = page.locator(scope).last if scope else page
        try:
            if scope and base.count() == 0:
                continue
            opts = base.locator(_OPTION) if scope else page.locator(_OPTION)
            n = opts.count()
            if 0 < n < 400:
                return opts
        except Exception:
            continue
    return None


# Shared by the "is it answered?" scan and the post-click check, so both agree.
#
# react-select keeps the typed input empty and shows the choice in a sibling
# .select__single-value. closest('[class*=elect]') lands on
# .select__input-container, which does NOT contain that node — so every
# committed dropdown read back as empty and got reported as failed. Climb
# instead of guessing one ancestor.
_COMMITTED_JS = """
  (el) => {
    if (el.value && String(el.value).trim()) return true;
    let n = el;
    for (let i = 0; i < 6 && n; i++) {
      if (n.querySelector && n.querySelector(
            '[class*=single-value], [class*=singleValue],' +
            '[class*=multi-value], [class*=multiValue]')) return true;
      if (n.querySelectorAll) {
        for (const h of n.querySelectorAll('input[type=hidden]'))
          if (h.value && String(h.value).trim() && h.value !== '0') return true;
      }
      n = n.parentElement;
    }
    return false;
  }
"""


def _combo_has_value(page, sel: str) -> bool:
    """Did the widget actually commit a choice? Reported, never assumed."""
    try:
        return page.locator(sel).first.evaluate(_COMMITTED_JS)
    except Exception:
        return False


def _read_menu(page, sel: str):
    """Open the dropdown and report the choices it actually offers."""
    try:
        el = page.locator(sel).first
        el.scroll_into_view_if_needed(timeout=4000)
        el.click(timeout=5000)
        for _ in range(6):
            page.wait_for_timeout(300)
            opts = _open_options(page)
            if opts:
                return opts, [t.strip() for t in opts.all_inner_texts()]
    except Exception:
        pass
    return None, []


def fill_combo_field(page, sel: str, who, label: str, company: str, title: str) -> tuple:
    """
    Choose from a dropdown by reading its options first.

    Guessing an answer and typing it filtered the menu to nothing whenever the
    site's wording differed from ours — Gusto's veteran question never took,
    because we typed a phrase it does not offer. So: open, read the real
    choices, answer against those, then click. Long lists (245 countries, live
    location search) still need typing to narrow, and fall back to that.
    """
    opts, texts = _read_menu(page, sel)

    if opts and 0 < len(texts) <= 80:
        real = [t for t in texts if t and not t.lower().startswith("select")]
        ans = who.answer(label, real, company, title)
        idx = core.best_option(ans, texts) if ans else -1
        if idx >= 0:
            try:
                opts.nth(idx).click(timeout=5000)
                page.wait_for_timeout(300)
                if _combo_has_value(page, sel):
                    return True, texts[idx]
            except Exception:
                pass

    # Long list, or nothing matched: type to narrow it down.
    value = who.answer(label, [], company, title)
    if not value:
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
        return False, "no answer"
    return (_fill_combo(page, sel, value), str(value))


def _fill_combo(page, sel: str, value: str) -> bool:
    """
    react-select and async autocompletes: typing alone is discarded on blur, an
    option must be clicked. Ashby's Location fetches options over the network,
    so we type, wait for the menu, then pick.
    """
    try:
        el = page.locator(sel).first
        el.scroll_into_view_if_needed(timeout=4000)
        el.click(timeout=5000)

        # Type the city only — "Santa Clara, California" as one string returns
        # no suggestions on boards that match against the city alone.
        query = str(value).split(",")[0].strip()
        try:
            el.fill("")
        except Exception:
            pass
        el.press_sequentially(query, delay=70)

        opts = None
        for _ in range(16):                 # up to ~8s for a network-backed menu
            page.wait_for_timeout(500)
            opts = _open_options(page)
            if opts:
                break
        if not opts:
            # No menu we can read. react-select still highlights its top filtered
            # match, and Enter commits it — this is what rescues Greenhouse's
            # Country field, whose menu matches none of our selectors.
            page.keyboard.press("ArrowDown")
            page.wait_for_timeout(400)
            page.keyboard.press("Enter")
            page.wait_for_timeout(300)
            return _combo_has_value(page, sel)

        texts = [t.strip() for t in opts.all_inner_texts()]
        idx = core.pick_location(value, texts) if "," in str(value) else -1
        if idx < 0:
            idx = core.best_option(value, texts)
        if idx < 0:
            idx = core.best_option(query, texts)
        if idx < 0:
            # The menu is already filtered by what we typed, so the first live
            # suggestion is the site's own best match for it.
            visible = [i for i, t in enumerate(texts) if t]
            if not visible:
                page.keyboard.press("Escape")
                return False
            idx = visible[0]

        opts.nth(idx).click(timeout=5000)
        page.wait_for_timeout(300)
        if _combo_has_value(page, sel):
            return True
        page.keyboard.press("Enter")          # some widgets need the commit
        page.wait_for_timeout(250)
        return _combo_has_value(page, sel)
    except Exception:
        return False


# ── verdict ───────────────────────────────────────────────────────────────────

SUCCESS = ("thank you for applying", "thanks for applying", "application received",
           "successfully submitted", "application was successfully submitted",
           "we have received your application", "we'll be in touch",
           "your application has been submitted", "application complete")
SPAM    = ("flagged as possible spam", "verification code", "are you a robot",
           "verify you are human", "too many requests")


def verdict(page) -> tuple:
    """
    What the page itself says, plus whether the form is still on screen.

    Absence of an error is NOT success — assuming that produced 18 "applied"
    rows that never generated a confirmation email.
    """
    body = (page.inner_text("body") or "").lower()
    if any(s in body for s in SPAM):
        return "blocked", "site flagged the submission", []
    if any(s in body for s in SUCCESS):
        return "applied", "site confirmed submission", []

    errors = page.evaluate(_READ_ERRORS)
    still_there = page.locator("input:not([type=hidden]):visible, textarea:visible").count() > 0
    if still_there:
        return "incomplete", "; ".join(errors)[:220] or "form still on page", errors
    return "unverified", "form gone but no confirmation text", errors


# ── apply ─────────────────────────────────────────────────────────────────────

def has_form(page) -> bool:
    """
    A real application form, not a careers page that happens to have a search box.

    Databricks' job link redirects to its own site, whose nav inputs satisfied a
    plain "any input exists" check — so we looked at a marketing page and
    reported no fields.
    """
    try:
        if page.locator('input[type=file]').count() > 0:
            return True
        return page.locator(
            'input[type=email], input[name*=email], input[id*=email], '
            'input[id*=first_name], input[name*=first_name]').count() > 0
    except Exception:
        return False


def _reach_form(page, job: dict) -> bool:
    """Get to the form: direct, then via an Apply button, then via the embed."""
    try:
        page.goto(job["url"], wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(2500)
    except Exception:
        pass
    if has_form(page):
        return True

    # Company careers pages put the form behind "Apply" / "Apply now".
    for name in ("Apply now", "Apply for this job", "Apply"):
        try:
            btn = page.get_by_role("link", name=name, exact=False)
            if btn.count() == 0:
                btn = page.get_by_role("button", name=name, exact=False)
            if btn.count():
                btn.first.click(timeout=6000)
                page.wait_for_timeout(3500)
                if has_form(page):
                    return True
        except Exception:
            continue

    if job.get("fallback"):
        try:
            page.goto(job["fallback"], wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(2500)
            return has_form(page)
        except Exception:
            return False
    return False


def apply_to(job: dict, who=None, submit: bool = True, headless: bool = False) -> dict:
    if not chrome_user_data().exists():
        return {"status": "failed", "reason": f"no Chrome at {chrome_user_data()}",
                "filled": [], "skipped": []}
    user_dir = ensure_profile(who)

    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(user_dir),          # YOUR profile, not a copy
            channel="chrome",
            headless=headless,
            # persistent contexts default to a disabled sandbox, which makes
            # Chrome show an "unsupported command-line flag" banner and lowers
            # its own defences. Keep the sandbox on.
            chromium_sandbox=True,
            ignore_default_args=["--no-sandbox", "--disable-extensions",
                                 "--disable-component-extensions-with-background-pages",
                                 "--enable-automation"],
            args=["--profile-directory=Default",
                  "--disable-blink-features=AutomationControlled",
                  "--no-first-run", "--no-default-browser-check",
                  "--disable-session-crashed-bubble"],
            viewport={"width": 1440, "height": 900},
        )
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        all_filled, all_skipped = [], []
        try:
            if not _reach_form(page, job):
                return {"status": "failed", "reason": "no application form found",
                        "filled": [], "skipped": []}

            res = fill(page, job, who)
            all_filled += res["filled"]
            all_skipped += res["skipped"]

            if not submit:
                return {"status": "unverified", "reason": "filled, not submitted",
                        "filled": all_filled, "skipped": all_skipped}

            for attempt in range(1, MAX_ATTEMPTS + 1):
                page.wait_for_timeout(700)
                btn = page.get_by_role("button", name="Submit", exact=False)
                if btn.count() == 0:
                    btn = page.locator('button[type=submit], input[type=submit]')
                if btn.count() == 0:
                    return {"status": "failed", "reason": "no submit button",
                            "filled": all_filled, "skipped": all_skipped}
                btn.first.click(timeout=8000)
                page.wait_for_timeout(5000)

                status, reason, errors = verdict(page)
                if status in ("applied", "blocked", "unverified"):
                    return {"status": status, "reason": reason,
                            "filled": all_filled, "skipped": all_skipped,
                            "attempts": attempt}

                # Still on the form: the site told us what is missing. Fill only
                # the blanks and try again rather than reporting a false success.
                if attempt == MAX_ATTEMPTS:
                    return {"status": "rejected", "reason": reason,
                            "filled": all_filled, "skipped": all_skipped,
                            "attempts": attempt}
                again = fill(page, job, who, only_blank=True)
                all_filled += again["filled"]
                all_skipped += again["skipped"]
                if not again["filled"]:
                    return {"status": "rejected",
                            "reason": reason + " (could not fill)",
                            "filled": all_filled, "skipped": all_skipped,
                            "attempts": attempt}
        except Exception as e:
            return {"status": "failed", "reason": str(e)[:160],
                    "filled": all_filled, "skipped": all_skipped}
        finally:
            # A picture of the final page beats guessing why something failed.
            try:
                shots = core.DATA / "shots"
                shots.mkdir(exist_ok=True)
                name = f"{who.name}-{job.get('company','job')}-{job.get('title','')[:20]}".replace("/", "-")
                page.screenshot(path=str(shots / f"{name}.png"), full_page=True)
            except Exception:
                pass
            try:
                ctx.close()
            except Exception:
                pass
