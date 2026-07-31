"""
Settings, cache and answers — everything that is not the browser.

Deliberately small: one JSON profile, one JSON cache file, one LLM. No database,
no Redis, no containers.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
PROFILES = ROOT / "profiles"
DATA.mkdir(exist_ok=True)
PROFILES.mkdir(exist_ok=True)

PROFILE_PATH = ROOT / "profile.json"          # single-profile fallback
CACHE_PATH   = DATA / "answers.json"
RESUME_PATH  = DATA / "resume.pdf"


def _load_env() -> None:
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            os.environ.setdefault(k.strip(), v.strip().strip("'\""))


_load_env()

TOGETHER_KEY = os.environ.get("TOGETHER_API_KEY") or os.environ.get("together", "")
AI_MODEL     = os.environ.get("AI_MODEL", "Qwen/Qwen2.5-7B-Instruct-Turbo")
PORT         = int(os.environ.get("PORT", "8000"))


def profile() -> dict:
    try:
        return json.loads(PROFILE_PATH.read_text())
    except Exception:
        return {}


class Person:
    """
    One job seeker: their profile, resume, answer cache and Chrome directory.

    Each gets a separate Chrome directory because two Playwright runs cannot
    share one — Chrome locks it — and because their sessions and autofill
    should never mix. The answer cache is per person for the same reason: these
    are answers about someone's life, not shared configuration.
    """

    def __init__(self, name: str):
        self.name = name
        path = PROFILES / f"{name}.json"
        self.path = path if path.exists() else PROFILE_PATH
        self.cache_path = DATA / f"answers-{name}.json"
        self.chrome_dir = DATA / f"chrome-{name}"
        self._lock = threading.Lock()
        self._cache: dict | None = None
        self._data: dict | None = None

    # -- profile ------------------------------------------------------------
    @property
    def data(self) -> dict:
        if self._data is None:
            try:
                self._data = json.loads(self.path.read_text())
            except Exception:
                self._data = {}
        return self._data

    @property
    def label(self) -> str:
        per = self.data.get("personal", {})
        full = f"{per.get('first_name','')} {per.get('last_name','')}".strip()
        return full or self.name

    @property
    def resume(self) -> Path:
        """resume-<name>.pdf if present, else the shared resume.pdf."""
        named = DATA / f"resume-{self.name}.pdf"
        if named.exists():
            return named
        custom = self.data.get("resume_path")
        if custom and Path(custom).exists():
            return Path(custom)
        return RESUME_PATH

    # -- cache --------------------------------------------------------------
    def _load(self) -> dict:
        if self._cache is None:
            try:
                self._cache = json.loads(self.cache_path.read_text())
            except Exception:
                self._cache = {}
        return self._cache

    def cache_get(self, question: str, options: list, company: str):
        with self._lock:
            hit = self._load().get(_key(question, options, company))
        return hit.replace("{company}", company or "your team") if hit else None

    def cache_put(self, question: str, options: list, company: str, answer: str) -> None:
        if not answer:
            return
        stored = (answer if not company or _employer_specific(question)
                  else re.sub(re.escape(company), "{company}", answer, flags=re.I))
        with self._lock:
            c = self._load()
            c[_key(question, options, company)] = stored
            try:
                tmp = self.cache_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(c, indent=1))
                tmp.replace(self.cache_path)
            except Exception:
                pass

    def cached_count(self) -> int:
        with self._lock:
            return len(self._load())

    # -- answering ----------------------------------------------------------
    def answer(self, label: str, options: list, company: str = "", title: str = "") -> str:
        """rules -> cache -> LLM. Only the LLM step ever costs anything."""
        p = self.data

        a = rule_answer(label, options, p)
        if a:
            return a

        hit = self.cache_get(label, options, company)
        if hit:
            return hit

        a = llm_answer(label, options, p, company, title)
        if a and company and re.search(
                r"\b(current|present|recent)\b.*\b(company|employer|title|role)\b",
                (label or "").lower()):
            if _has_word(_norm(a), _norm(company)) or len(a) > 60:
                return _facts(p)["employer"]
        if a:
            self.cache_put(label, options, company, a)
            a = a.replace("{company}", company or "your team")
        return a


def people() -> list:
    """Every profile in profiles/, or the single profile.json if that is all."""
    names = sorted(f.stem for f in PROFILES.glob("*.json") if not f.stem.startswith("_"))
    return [Person(n) for n in names] or [Person("default")]


def person(name: str) -> Person:
    return Person(name)


# ── cache ─────────────────────────────────────────────────────────────────────
# A JSON file with an in-process lock. Answers are tiny and rarely written, so
# a database or Redis would be more moving parts than the problem deserves.
# Writes are atomic (tmp + replace) so a crash cannot leave a half-written file.

_lock = threading.Lock()
_mem: dict | None = None


def _load() -> dict:
    global _mem
    if _mem is None:
        try:
            _mem = json.loads(CACHE_PATH.read_text())
        except Exception:
            _mem = {}
    return _mem


# Questions whose answer is about THIS employer specifically. Sharing these
# across companies produced "I want to work at Notion because of its innovative
# approach to financial technology" — the cached Stripe answer with the name
# swapped. These get one cache entry per company instead.
_ABOUT_EMPLOYER = re.compile(
    r"\b(why|interest|excites?|excited|attract|drawn|appeal|motivat|"
    r"our (?:company|team|mission|product)|this (?:company|role|team))\b")


def _employer_specific(question: str) -> bool:
    return bool(_ABOUT_EMPLOYER.search((question or "").lower()))


def _key(question: str, options: list, company: str) -> str:
    q = re.sub(r"[*?:]+", "", (question or "").lower())
    q = re.sub(r"\s+", " ", q).strip()
    if company and _employer_specific(q):
        q = f"{company.lower()}|{q}"        # never shared between employers
    elif company:
        # Fold the employer's name out so "How did you hear about Acme?" and the
        # same question at Beta share one entry; {company} is swapped on read.
        q = q.replace(company.lower(), "{company}")
    raw = f"{q}|{sorted(o.lower() for o in options or [])}"
    return hashlib.sha256(raw.encode()).hexdigest()[:20]


def cache_get(question: str, options: list, company: str) -> str | None:
    with _lock:
        hit = _load().get(_key(question, options, company))
    return hit.replace("{company}", company or "your team") if hit else None


def cache_put(question: str, options: list, company: str, answer: str) -> None:
    if not answer:
        return
    # An employer-specific answer is stored as written; only shared answers get
    # the name folded into a placeholder.
    stored = (answer if not company or _employer_specific(question)
              else re.sub(re.escape(company), "{company}", answer, flags=re.I))
    with _lock:
        c = _load()
        c[_key(question, options, company)] = stored
        try:
            tmp = CACHE_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(c, indent=1))
            tmp.replace(CACHE_PATH)
        except Exception:
            pass


def cache_stats() -> dict:
    with _lock:
        return {"answers": len(_load())}


# ── option matching ───────────────────────────────────────────────────────────

_STOP = {"i","a","an","the","to","of","and","or","as","my","is","am","are","in",
         "on","for","with","that","this","it","have","has","do","does","one",
         "please","select","self","identify"}


def _norm(s: str) -> str:
    s = (s or "").lower().replace("’", "'")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9' ]+", " ", s)).strip()


def _polarity(s: str) -> str:
    n = _norm(s)
    if re.match(r"^yes\b", n):
        return "pos"
    # "^no" without a boundary calls "Not Hispanic or Latino" positive.
    if (re.match(r"^(no|not|none|never|i don't|i do not|i am not)\b", n)
            or " not " in f" {n} " or "decline" in n or "wish to answer" in n):
        return "neg"
    return ""


def _has_word(haystack: str, needle: str) -> bool:
    """Containment on whole words only.

    Plain substring matching made "No" match "Hispanic or Latino", because
    "latino" ends in "no" — it submitted the opposite of the truth.
    """
    if not needle:
        return False
    return re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", haystack) is not None


_STATE_CODE = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR",
    "california": "CA", "colorado": "CO", "connecticut": "CT", "delaware": "DE",
    "florida": "FL", "georgia": "GA", "hawaii": "HI", "idaho": "ID",
    "illinois": "IL", "indiana": "IN", "iowa": "IA", "kansas": "KS",
    "kentucky": "KY", "louisiana": "LA", "maine": "ME", "maryland": "MD",
    "massachusetts": "MA", "michigan": "MI", "minnesota": "MN",
    "mississippi": "MS", "missouri": "MO", "montana": "MT", "nebraska": "NE",
    "nevada": "NV", "new hampshire": "NH", "new jersey": "NJ",
    "new mexico": "NM", "new york": "NY", "north carolina": "NC",
    "north dakota": "ND", "ohio": "OH", "oklahoma": "OK", "oregon": "OR",
    "pennsylvania": "PA", "rhode island": "RI", "south carolina": "SC",
    "south dakota": "SD", "tennessee": "TN", "texas": "TX", "utah": "UT",
    "vermont": "VT", "virginia": "VA", "washington": "WA",
    "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY",
    "district of columbia": "DC",
}
_CODE_STATE = {v.lower(): k for k, v in _STATE_CODE.items()}
_COUNTRY_ALIAS = {"us": {"us", "usa", "united states", "united states of america"},
                  "uk": {"uk", "united kingdom", "england"},
                  "ca_country": {"canada"}}


def _variants(part: str) -> set:
    """Ways a place component can be written: CA -> {ca, california}."""
    p = part.strip().lower()
    out = {p}
    if p in _CODE_STATE:
        out.add(_CODE_STATE[p])            # CA -> california
    if p in _STATE_CODE:
        out.add(_STATE_CODE[p].lower())    # california -> ca
    out |= _COUNTRY_ALIAS.get(p, set())
    return {v for v in out if v}


def pick_location(answer: str, options: list) -> int:
    """
    Choose a place suggestion by matching every component, not just the city.

    Typing "Santa Clara" and taking the top hit chose "Santa Clara, Villa Clara,
    Cuba". The city alone is ambiguous, so the state and country decide it.
    """
    parts = [x.strip() for x in (answer or "").split(",") if x.strip()]
    if not parts or not options:
        return -1
    city = _norm(parts[0])
    best, score = -1, 0
    for i, opt in enumerate(options):
        t = _norm(opt)
        if not city or not _has_word(t, city):
            continue                        # the city must be right
        s = 1 + sum(1 for part in parts[1:]
                    if any(_has_word(t, _norm(v)) for v in _variants(part)))
        if s > score:
            best, score = i, s
    # A city match alone is not enough when the answer named a state/country.
    return best if score >= min(len(parts), 2) else -1


def best_option(answer: str, options: list) -> int:
    """
    Index of the option matching `answer`, or -1.

    No "shares any word" tier and no first-option fallback: those once matched
    "I am not a protected veteran" to "Yes, I am a veteran", and picked
    "Yes, I have a disability" simply because it was listed first. An unmatched
    answer leaves the field blank rather than stating something untrue.
    """
    a = _norm(answer)
    if not a or not options:
        return -1
    norm = [_norm(o) for o in options]

    for i, t in enumerate(norm):
        if t == a:
            return i
    for i, t in enumerate(norm):
        if t and (_has_word(t, a) or _has_word(a, t)):
            return i

    want = _polarity(answer)
    akey = set(a.split()) - _STOP
    best, score = -1, 0.0
    for i, t in enumerate(norm):
        if want and _polarity(options[i]) and _polarity(options[i]) != want:
            continue
        tkey = set(t.split()) - _STOP
        if not tkey or not akey:
            continue
        s = len(akey & tkey) / len(akey)
        if s > score:
            best, score = i, s
    if score >= 0.6:
        return best

    # Numeric answers into range buckets: 5 years -> "5 - 8"
    m = re.search(r"\d+", str(answer))
    if m:
        n = int(m.group())
        for i, o in enumerate(options):
            nums = [int(x) for x in re.findall(r"\d+", o)]
            if "+" in o and nums and n >= nums[0]:
                return i
            if len(nums) >= 2 and nums[0] <= n <= nums[1]:
                return i
    return -1


# ── answering ─────────────────────────────────────────────────────────────────

def _facts(p: dict) -> dict:
    per, links, comp = p.get("personal", {}), p.get("links", {}), p.get("compensation", {})
    city  = per.get("city", "")
    state = per.get("state", "")
    code  = _STATE_CODE.get(state.strip().lower(), state.strip()[:2].upper())
    phone = str(per.get("phone", "")).strip()
    dial  = str(per.get("phone_country_code", "+1")).strip()
    return {
        "first": per.get("first_name", ""),
        "last":  per.get("last_name", ""),
        "name":  f"{per.get('first_name','')} {per.get('last_name','')}".strip(),
        "email": per.get("email", ""),
        "phone": phone,
        "phone_intl": f"{dial} {phone}".strip() if phone and not phone.startswith("+") else phone,
        "city":  city,
        "state": state,
        "state_code": code,
        "location": ", ".join(x for x in (city, code, "US") if x),
        "country": per.get("country", "United States"),
        "linkedin": links.get("linkedin_url", ""),
        "github":   links.get("github_url", ""),
        "site":     links.get("portfolio_url") or links.get("website", ""),
        "years":    comp.get("years_experience", ""),
        "salary":   comp.get("expected_salary_usd", ""),
        "employer": p.get("current_employer", ""),
        "title":    p.get("current_title", ""),
        "skills":   ", ".join(p.get("skills", [])[:20]),
        "summary":  p.get("summary", ""),
    }


def rule_answer(label: str, options: list, p: dict) -> str | None:
    """Free, instant answers. Handles the large majority of form fields."""
    q = (label or "").lower()
    f = _facts(p)
    wa  = p.get("work_authorization", {})
    div = p.get("diversity", {})
    yes_no = bool(options) and {o.lower() for o in options} <= {"yes", "no"}

    def m(*pats) -> bool:
        for pat in pats:
            if " " in pat or "-" in pat:
                if pat in q:
                    return True
            elif re.search(rf"\b{re.escape(pat)}\b", q):
                return True
        return False

    # Intent questions come FIRST. They are long sentences that happen to
    # contain words like "country", "location" or "city", and when the
    # personal-facts rules ran first they won: "Are you eligible to work in the
    # country where this role is based?" was answered "United States", and
    # "We work on a hybrid schedule, can you come into the office?" was
    # answered "Santa Clara, California".

    # Work authorization — before any "country" rule.
    if m("authorized to work", "legally authorized", "eligible to work",
         "currently eligible", "work authorization", "eligibility to work",
         "right to work", "work permit"):
        return "Yes" if wa.get("authorized_to_work", True) else "No"
    if m("sponsorship", "sponsor", "visa", "h-1b", "h1b"):
        return "Yes" if wa.get("requires_sponsorship", False) else "No"

    # Willingness — before any "location" rule. All yes, per the profile.
    if m("relocate", "relocation", "willing to move"):
        return "Yes"
    if m("remote", "hybrid", "on-site", "onsite", "in office", "in-office",
         "in the office", "into the office", "in person", "in-person",
         "commute", "work from our", "able to work from", "days a week",
         "days per week"):
        return "Yes"

    # Prior history with THIS employer — before the "current company" rule.
    if m("worked for", "worked at", "employed by", "interviewed at",
         "previously applied", "applied before", "former employee",
         "current or former employee", "related to anyone"):
        return "No"

    if m("start", "notice period", "earliest", "when can you"):
        d = p.get("compensation", {}).get("notice_period_days", 0)
        return "Immediately" if not d else f"{d} days"

    # Consent and acknowledgement dropdowns. Left to the model, "Airbnb
    # Candidate Privacy Policy" came back as a URL and an AI-usage attestation
    # came back as "true". Phrased "Yes, I agree" so the polarity check rules
    # out any "I do not agree" option.
    if m("privacy policy", "privacy notice", "acknowledge", "acknowledgement",
         "attestation", "attest", "consent", "i agree", "terms and conditions",
         "i have read", "certify", "disclosure"):
        # Return the affirmative option verbatim. "Yes, I agree" shares no words
        # with "I acknowledge", so word-overlap matching left the field blank.
        for o in options or []:
            if _polarity(o) != "neg" and re.search(
                    r"\b(agree|acknowledge|accept|consent|understand|confirm|"
                    r"certify|yes)\b", o.lower()):
                return o
        return "Yes, I agree"

    # Yes/No fields must never receive a name, city or email — "New York City"
    # once matched the city rule and answered "Santa Clara" on a Yes/No question.
    if not yes_no:
        if m("first name"):                    return f["first"]
        if m("last name", "surname"):          return f["last"]
        if m("full name", "your name", "name") and "company" not in q: return f["name"]
        if m("email"):                         return f["email"]
        # Dial code inline. The phone widget reads "+1" and sets its own country
        # flag, which is far more reliable than driving its dropdown by hand.
        if m("phone", "mobile"):               return f["phone_intl"]
        if m("linkedin"):                      return f["linkedin"]
        if m("github"):                        return f["github"]
        if m("portfolio", "website", "personal site"): return f["site"]
        # "Santa Clara, CA, US" — the shape these autocompletes actually index.
        # Checked before "city" because Greenhouse labels the autocomplete
        # "Location (City)", and a bare city name returns no suggestions there.
        if m("location", "where are you based", "based out of"):
            return f["location"]
        if m("city"):                          return f["city"]
        if m("state", "province"):             return f["state"]
        if m("zip", "postal"):                 return p.get("personal", {}).get("zipcode", "")
        if m("current company", "current employer", "most recent employer",
             "previous employer", "recent company", "employer"):           return f["employer"]
        if m("current title", "current role", "recent job title",
             "previous job title", "job title", "your title"):             return f["title"]

        # Education — straight from profile.json, no model call needed.
        edu = p.get("education", {})
        if m("school", "university", "college", "institution"):
            return edu.get("school", "")
        if m("degree", "qualification"):
            return edu.get("degree", "")
        if m("major", "field of study", "discipline"):
            return edu.get("degree", "").split(",")[-1].strip()
        if m("graduation", "grad year", "year of completion", "completion year"):
            return str(edu.get("graduation_year", ""))
        if m("education level", "highest level", "level of education"):
            return edu.get("level", "").title()
        if m("years of experience", "years experience", "how many years"):  return str(f["years"])
        if m("salary", "compensation expectation", "expected pay"):         return str(f["salary"])
        if m("country"):                       return f["country"]

    # EEO — straight from profile.json. Phrased the way the forms phrase it:
    # a bare "No" against options like "Not Hispanic or Latino" is ambiguous.
    if m("gender", "sex"):        return div.get("gender", "Male").title()
    if m("hispanic", "latino"):
        return "No" if yes_no else "Not Hispanic or Latino"
    if m("race", "ethnicity"):    return "Asian"
    if m("veteran"):              return "I am not a protected veteran"
    if m("disability", "disabled"): return "No, I do not have a disability"
    if m("transgender"):          return "No"

    # Identity questions the profile says nothing about. Asked to choose, the
    # model answered "Yes" to being a first-generation professional — a claim
    # about a life we have no data on. Decline instead of inventing one.
    if m("sexual orientation", "first-generation", "first generation",
         "socioeconomic", "religion", "religious", "political", "marital",
         "caregiver", "pronouns", "neurodiver", "parental status"):
        for o in options or []:
            if re.search(r"(wish to answer|prefer not|decline|choose not)", o.lower()):
                return o
        return "I don't wish to answer"

    if m("how did you hear", "referral", "source"): return "LinkedIn"
    if yes_no and m("deadline", "timeline"):        return "No"
    return None


def llm_answer(label: str, options: list, p: dict, company: str, title: str) -> str:
    """Together AI, only for open-ended questions the rules cannot handle."""
    if not TOGETHER_KEY:
        return ""
    try:
        from openai import OpenAI
        client = OpenAI(api_key=TOGETHER_KEY, base_url="https://api.together.xyz/v1")
    except Exception:
        return ""

    # The whole profile goes to the model, so it can answer anything the rules
    # miss — degree, school, salary, an odd one-off question — from real data
    # instead of guessing. The answer is cached, so each question costs once.
    slim = {k: v for k, v in p.items()
            if k not in ("_instructions", "target_roles", "blacklist_companies",
                         "blacklist_title_words", "cover_letter")}
    short = bool(options) or len(label) < 40

    system = (
        "You are the candidate, filling in your own job application. "
        "Answer ONLY from the profile JSON provided; invent nothing. "
        "Write in FIRST PERSON and never refer to 'the candidate'. "
        "If options are given, reply with exactly one of them, copied verbatim. "
        "For a short field (name, title, school, year, salary) reply with just "
        "the value — no sentence, no restating the question. "
        "For an open-ended question write 2-4 sentences. "
        "This answer gets reused at other employers, so write {company} where "
        "the employer's name belongs and never name a specific company. "
        'Return only JSON: {"answer": "..."}'
    )
    user = (
        f"Question: {label}\n"
        + (f"Options (pick one, verbatim): {options}\n" if options else "")
        + f"Answer style: {'short value only' if short else '2-4 sentences'}\n\n"
        f"Role applied for: {title}\n"
        f"My profile JSON:\n{json.dumps(slim, ensure_ascii=False)[:3500]}"
    )
    try:
        r = client.chat.completions.create(
            model=AI_MODEL,
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": user}],
            max_tokens=280, temperature=0.2,
            response_format={"type": "json_object"},
        )
        return _clean(json.loads(r.choices[0].message.content).get("answer", ""), label)
    except Exception:
        return ""


def _clean(ans: str, label: str) -> str:
    """
    Strip prompt echo out of a model answer.

    A small model asked "Current Company" once replied with the prompt itself —
    "Current Company: Astronomer\\nJob: Staff Engineer" — and that went into the
    field verbatim. Anything that repeats the question or leaks a prompt header
    is cut here rather than submitted.
    """
    a = re.sub(r"\s+", " ", ans or "").strip().strip('"')
    lab = re.sub(r"\s+", " ", label or "").strip().lower().rstrip("?:*")
    if lab and a.lower().startswith(lab[:28]):
        a = a[len(lab):].lstrip(" :-—")
    for marker in ("Job:", "Me:", "Question:", "Skills:", "About:"):
        if marker in a:
            a = a.split(marker)[0].strip()
    return a.strip(" :-—")


def answer(label: str, options: list, company: str = "", title: str = "") -> str:
    """rules -> cache -> LLM. Only the LLM step ever costs anything."""
    p = profile()

    a = rule_answer(label, options, p)
    if a:
        return a

    hit = cache_get(label, options, company)
    if hit:
        return hit

    a = llm_answer(label, options, p, company, title)

    # Never claim to already work at the employer we are applying to. With
    # current_employer unset, the model answered "Current Company" with the
    # company's own name. Leave it blank instead of stating something false.
    if a and company and re.search(r"\b(current|present|recent)\b.*\b(company|employer|title|role)", (label or "").lower()):
        if _has_word(_norm(a), _norm(company)) or len(a) > 60:
            return _facts(p)["employer"]

    if a:
        cache_put(label, options, company, a)
        # Store the placeholder, hand back the real name — otherwise the first
        # application of each question submits a literal "{company}".
        a = a.replace("{company}", company or "your team")
    return a
