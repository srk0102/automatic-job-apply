"""
Job discovery from the Greenhouse and Ashby board APIs.

Both return clean JSON with real posting timestamps, so there is no HTML
scraping and no rate limiting to fight. ~4,400 jobs arrive in about a second.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

from . import core
from .ashby_api import list_jobs as ashby_list
from .greenhouse_api import list_jobs as gh_list

BOARDS = {
    "greenhouse": [
        "anthropic", "scaleai", "databricks", "figma", "vercel", "stripe",
        "airbnb", "rampnetwork", "gusto", "mercury", "brex", "carta",
        "marqeta", "lattice",
    ],
    "ashby": [
        "openai", "cohere", "perplexity", "cursor", "runway", "modal",
        "baseten", "fireworks", "prefect", "cognition", "notion", "linear",
        "astronomer", "pinecone",
    ],
}

CACHE = core.DATA / "jobs.json"


def application_url(url: str, platform: str) -> str:
    """
    The URL that actually holds the form.

    Ashby and the older Greenhouse boards serve only a description at the job
    link; the form lives at /application. Getting this wrong means zero fields
    and a wasted visit, so it is applied at fetch time, once.
    """
    clean = (url or "").split("?")[0].rstrip("/")
    if clean.endswith(("/application", "/apply")):
        return clean
    if "job-boards.greenhouse.io" in clean:
        return clean                      # form is inline on the new boards
    if "ashbyhq.com" in clean or "boards.greenhouse.io" in clean:
        return clean + "/application"
    if "lever.co" in clean:
        return clean + "/apply"
    return clean


def _norm(raw: dict, platform: str, slug: str) -> dict | None:
    company = slug.replace("-", " ").title()
    fallback = ""
    if platform == "greenhouse":
        url = raw.get("absolute_url") or ""
        if "greenhouse.io" not in url:      # some boards front it with their own domain
            url = f"https://job-boards.greenhouse.io/{slug}/jobs/{raw.get('id','')}"
        # Databricks and friends bounce the job link to their own careers site,
        # where the form sits behind an "Apply now" button. Greenhouse always
        # serves the raw form at this embed address, so keep it as a way in.
        if raw.get("id"):
            fallback = ("https://job-boards.greenhouse.io/embed/job_app"
                        f"?for={slug}&token={raw['id']}")
        posted = raw.get("first_published") or raw.get("updated_at")
        loc = (raw.get("location") or {}).get("name", "")
    else:
        url = raw.get("applyUrl") or raw.get("jobUrl") or ""
        posted = raw.get("publishedAt")
        loc = raw.get("location") or raw.get("locationName") or ""
    if not url or not raw.get("title"):
        return None
    return {
        "platform": platform,
        "company": company,
        "title": raw.get("title", ""),
        "location": loc,
        "url": application_url(url, platform),
        "fallback": fallback,
        "posted_at": posted or "",
    }


async def _one(platform: str, slug: str) -> list:
    raw = await (gh_list(slug) if platform == "greenhouse" else ashby_list(slug))
    return [j for j in (_norm(r, platform, slug) for r in raw) if j]


def boards_for(who=None) -> dict:
    """
    Which boards to fetch. A profile may name its own in profile.json:

        "boards": {"greenhouse": ["stripe", "figma"], "ashby": ["openai"]}

    Without that it gets the shared list.
    """
    if who is not None:
        own = who.data.get("boards")
        if isinstance(own, dict) and own:
            return own
    return BOARDS


def _all_boards(people: list) -> dict:
    """The union across everyone, so one fetch serves every profile."""
    if not people:
        return BOARDS
    out: dict = {}
    for who in people:
        for platform, slugs in boards_for(who).items():
            out.setdefault(platform, [])
            for s in slugs:
                if s not in out[platform]:
                    out[platform].append(s)
    return out or BOARDS


async def _fetch_all(boards: dict = None) -> list:
    tasks, labels = [], []
    for platform, slugs in (boards or BOARDS).items():
        for slug in slugs:
            tasks.append(_one(platform, slug))
            labels.append(f"{platform}/{slug}")
    out, seen = [], set()
    for label, res in zip(labels, await asyncio.gather(*tasks, return_exceptions=True)):
        if not isinstance(res, list):
            continue                        # one dead board must not stop the rest
        for j in res:
            if j["url"] not in seen:
                seen.add(j["url"])
                out.append(j)
    return out


def matches(job: dict, p: dict) -> bool:
    title = (job.get("title") or "").lower()
    roles = [r.lower() for r in p.get("target_roles", [])]
    bad   = [b.lower() for b in p.get("blacklist_title_words", [])]
    if roles and not any(r in title for r in roles):
        return False
    return not any(b in title for b in bad)


def _age_days(posted: str) -> float:
    try:
        t = datetime.fromisoformat(posted.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - t).total_seconds() / 86400
    except Exception:
        return 999.0


def fetch(max_age_days: int = 7) -> list:
    """
    Fetch every board once, newest first, and cache to data/jobs.json.

    Deliberately unfiltered: several people share one fetch, and they want
    different roles. Filtering happens per person in for_person().
    """
    jobs = asyncio.run(_fetch_all(_all_boards(core.people())))
    for j in jobs:
        j["age_days"] = round(_age_days(j["posted_at"]), 1)
    fresh = [j for j in jobs if j["age_days"] <= max_age_days]
    fresh.sort(key=lambda j: j["age_days"])

    try:
        CACHE.write_text(json.dumps(fresh, indent=1))
    except Exception:
        pass
    return fresh


def for_person(who) -> list:
    """The cached jobs matching this person's roles, from their own boards."""
    slugs = {s.lower() for slugs in boards_for(who).values() for s in slugs}
    out = []
    for j in cached():
        if not matches(j, who.data):
            continue
        if slugs and j["company"].replace(" ", "").lower() not in slugs:
            continue
        out.append(j)
    return out


def cached() -> list:
    try:
        return json.loads(CACHE.read_text())
    except Exception:
        return []
