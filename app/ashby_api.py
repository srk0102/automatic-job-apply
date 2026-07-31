"""
ashby_api.py — Ashby HQ API client
=====================================
Pure HTTP. GraphQL. No browser.

Ashby endpoints:
  GET  https://api.ashbyhq.com/posting-api/job-board/{slug}   — list jobs
  GET  https://api.ashbyhq.com/posting-api/job-board/{slug}/{jobId} — job detail
  POST https://jobs.ashbyhq.com/api/non-user-graphql          — submit application
"""

import re
import json
import httpx
from typing import Optional


POSTING_API = "https://api.ashbyhq.com/posting-api"
GRAPHQL_URL = "https://jobs.ashbyhq.com/api/non-user-graphql"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
    "Accept": "application/json",
}


async def list_jobs(board_slug: str) -> list[dict]:
    """Fetch all jobs for an Ashby company board."""
    url = f"{POSTING_API}/job-board/{board_slug}?includeCompensation=true"
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.get(url, headers=HEADERS)
        r.raise_for_status()
        data = r.json()
        # Ashby API changed key from "jobPostings" to "jobs" in mid-2025
        return data.get("jobs") or data.get("jobPostings") or []


async def get_job(board_slug: str, job_id: str) -> dict:
    """Fetch a single job with its application form definition."""
    url = f"{POSTING_API}/job-board/{board_slug}/{job_id}"
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.get(url, headers=HEADERS)
        r.raise_for_status()
        return r.json()


def extract_questions(job: dict) -> list[dict]:
    """
    Parse Ashby job's applicationFormDefinition into normalized question list.
    Returns: [{id, label, required, type, options}]
    """
    questions = []
    form = job.get("applicationFormDefinition", {})
    sections = form.get("sections", [])

    for section in sections:
        for field_entry in section.get("fieldEntries", []):
            field = field_entry.get("field", {})
            label    = field.get("title", "").strip()
            field_id = field.get("path", field.get("id", label))
            required = field_entry.get("isRequired", False)
            ftype    = field.get("fieldType", "ShortText")

            options = []
            if "selectableValues" in field:
                options = [v.get("label", v.get("value", "")) for v in field["selectableValues"]]

            questions.append({
                "id":       field_id,
                "label":    label,
                "required": required,
                "type":     ftype,   # ShortText, LongText, SingleSelect, MultiSelect, Boolean, File
                "options":  options,
            })

    return questions


async def submit_application(
    job: dict,
    profile: dict,
    answers: dict,       # { field_path: answer }
    resume_bytes: bytes,
    resume_filename: str = "resume.pdf",
    cover_letter: Optional[str] = None,
) -> dict:
    """
    Submit an Ashby job application via GraphQL mutation.
    No browser. No session.
    """
    job_posting_id = job.get("id") or job.get("jobPostingId")
    if not job_posting_id:
        return {"success": False, "error": "No job posting ID"}

    # Build field submissions from profile + answers
    field_submissions = []

    # Standard profile fields mapped to Ashby field paths
    profile_fields = {
        "_systemfield_name":    profile.get("first_name", "") + " " + profile.get("last_name", ""),
        "_systemfield_email":   profile.get("email", ""),
        "_systemfield_phone":   profile.get("phone", ""),
        "_systemfield_website": profile.get("linkedin_url", ""),
        "firstName":            profile.get("first_name", ""),
        "lastName":             profile.get("last_name", ""),
        "email":                profile.get("email", ""),
        "phone":                profile.get("phone", ""),
        "website":              profile.get("linkedin_url", ""),
    }

    for path, value in profile_fields.items():
        if value:
            field_submissions.append({"path": path, "value": value})

    # Custom question answers
    for path, answer in answers.items():
        if answer and not any(f["path"] == path for f in field_submissions):
            field_submissions.append({"path": path, "value": answer})

    # Resume upload first (Ashby needs a separate upload)
    resume_id = await _upload_resume(resume_bytes, resume_filename)
    if resume_id:
        field_submissions.append({"path": "_systemfield_resume", "value": resume_id})

    mutation = """
    mutation SubmitApplication($jobPostingId: String!, $fieldSubmissions: [ApplicationFieldSubmission!]!) {
      submitApplication(
        jobPostingId: $jobPostingId
        fieldSubmissions: $fieldSubmissions
        source: "Job Application"
      ) {
        success
        errors {
          message
          field
        }
      }
    }
    """

    payload = {
        "operationName": "SubmitApplication",
        "query": mutation,
        "variables": {
            "jobPostingId":    job_posting_id,
            "fieldSubmissions": field_submissions,
        }
    }

    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post(
            GRAPHQL_URL,
            json=payload,
            headers={**HEADERS, "Content-Type": "application/json"},
        )

    if r.status_code != 200:
        return {"success": False, "status_code": r.status_code, "body": r.text[:500]}

    data = r.json()
    result = data.get("data", {}).get("submitApplication", {})
    errors = result.get("errors", [])

    if result.get("success"):
        return {"success": True}
    else:
        return {"success": False, "errors": errors}


async def _upload_resume(resume_bytes: bytes, filename: str) -> Optional[str]:
    """Upload resume to Ashby's CDN, return the file ID."""
    try:
        # Ashby upload endpoint (discovered via network inspection)
        upload_url = "https://jobs.ashbyhq.com/api/resume-upload"
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.post(
                upload_url,
                files={"file": (filename, resume_bytes, "application/pdf")},
                headers={"User-Agent": HEADERS["User-Agent"]},
            )
        if r.status_code == 200:
            return r.json().get("fileId") or r.json().get("id")
    except Exception as e:
        print(f"[Ashby] Resume upload failed: {e}")
    return None


def parse_board_slug_from_url(url: str) -> tuple[str, str]:
    """
    Extract (board_slug, job_id) from an Ashby URL.
    https://jobs.ashbyhq.com/{slug}/{uuid}
    """
    m = re.search(r"ashbyhq\.com/([^/]+)/([0-9a-f-]{30,})", url, re.IGNORECASE)
    if m:
        return m.group(1), m.group(2)
    raise ValueError(f"Cannot parse Ashby URL: {url}")
