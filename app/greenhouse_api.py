"""
greenhouse_api.py — Greenhouse Job Board API client
======================================================
Pure HTTP. No browser. No Playwright.

Greenhouse's public Job Board API:
  GET  /v1/boards/{token}/jobs           — list all jobs
  GET  /v1/boards/{token}/jobs/{id}      — job detail + questions
  POST /v1/boards/{token}/jobs/{id}/applications — submit application
"""

import re
import httpx
from typing import Optional


BASE = "https://boards-api.greenhouse.io/v1/boards"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
    "Accept": "application/json",
}


async def list_jobs(board_token: str) -> list[dict]:
    """Fetch all jobs for a company board. Returns list of job dicts."""
    url = f"{BASE}/{board_token}/jobs?content=true"
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.get(url, headers=HEADERS)
        r.raise_for_status()
        data = r.json()
        return data.get("jobs", [])


async def get_job(board_token: str, job_id: str) -> dict:
    """
    Fetch a single job with its application form questions.
    Returns the full job dict including 'questions' array.
    """
    url = f"{BASE}/{board_token}/jobs/{job_id}"
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.get(url, headers=HEADERS)
        r.raise_for_status()
        return r.json()


def extract_questions(job: dict) -> list[dict]:
    """
    Parse the questions array from a Greenhouse job response.
    Returns normalized list:
      [{id, label, required, type, options}]

    Greenhouse question types:
      input_text, input_file, textarea, multi_value_single_select,
      multi_value_multi_select, boolean (yes/no)
    """
    questions = []
    for q in job.get("questions", []):
        label = q.get("label", "").strip()
        qid   = q.get("name") or q.get("id") or label  # e.g. "question_12345678"

        fields = q.get("fields", [])
        if not fields:
            continue

        field = fields[0]
        ftype = field.get("type", "input_text")

        options = []
        if "values" in field:
            options = [v.get("label", v.get("value", "")) for v in field["values"] if v.get("label") or v.get("value")]

        questions.append({
            "id":       qid,
            "label":    label,
            "required": q.get("required", False),
            "type":     ftype,
            "options":  options,
        })

    return questions


async def submit_application(
    board_token: str,
    job_id: str,
    profile: dict,
    answers: dict,       # { question_id: answer_string }
    resume_bytes: bytes,
    resume_filename: str = "resume.pdf",
    cover_letter: Optional[str] = None,
) -> dict:
    """
    Submit a job application to Greenhouse via their public Job Board API.
    No browser. No session needed.

    profile keys: first_name, last_name, email, phone, linkedin_url
    answers: { "question_XXXXXXXX": "answer text" }
    """
    url = f"{BASE}/{board_token}/jobs/{job_id}/applications"

    # Build multipart form data
    files = [("resume", (resume_filename, resume_bytes, "application/pdf"))]
    data  = {
        "first_name":       profile.get("first_name", ""),
        "last_name":        profile.get("last_name", ""),
        "email":            profile.get("email", ""),
        "phone":            profile.get("phone", ""),
        "website":          profile.get("linkedin_url", ""),
        "linkedin_profile": profile.get("linkedin_url", ""),
    }

    if cover_letter:
        files.append(("cover_letter", ("cover_letter.txt", cover_letter.encode(), "text/plain")))

    # Add custom question answers
    for qid, answer in answers.items():
        data[qid] = answer

    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post(
            url,
            data=data,
            files=files,
            headers={
                "User-Agent": HEADERS["User-Agent"],
                "Origin": "https://boards.greenhouse.io",
                "Referer": f"https://boards.greenhouse.io/{board_token}/jobs/{job_id}",
            }
        )

    if r.status_code in (200, 201):
        return {"success": True, "status_code": r.status_code}
    else:
        return {"success": False, "status_code": r.status_code, "body": r.text[:500]}


def parse_board_token_from_url(url: str) -> tuple[str, str]:
    """
    Extract board_token and job_id from a Greenhouse URL.
    Supports:
      https://boards.greenhouse.io/{token}/jobs/{id}
      https://job-boards.greenhouse.io/{token}/jobs/{id}
    Returns (board_token, job_id)
    """
    m = re.search(r"greenhouse\.io/([^/]+)/jobs/(\d+)", url)
    if m:
        return m.group(1), m.group(2)
    raise ValueError(f"Cannot parse Greenhouse URL: {url}")
