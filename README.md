# jobbot

Applies to Greenhouse and Ashby jobs from your own Chrome, on your own machine.
One local page, one port, no server and no account.

```
./run.sh          # macOS / Linux
run.bat           # Windows
                  # -> http://localhost:8000
./stop.sh         # stop everything
```

## Setup

```bash
cp .env.example .env          # add a Together AI key (optional)
cp profiles/_template.json profiles/you.json
$EDITOR profiles/you.json     # your details
cp ~/path/to/resume.pdf data/resume-you.pdf
./run.sh
```

## How answers are decided

Three steps, in order, and most fields never get past the first:

1. **Rules** — name, email, phone, location, work authorisation, education,
   EEO, consent boxes. Free, instant, and derived from your profile.
2. **Cache** — `data/answers-<name>.json`. Each distinct question is answered
   once and reused. Answers about a specific employer are cached per employer,
   so a "why this company?" answer never gets reused somewhere else.
3. **Together AI** — only for what the first two cannot handle. Your profile
   goes with the question so the answer comes from real data.

Dropdowns are read before they are answered: the menu is opened, the real
options are collected, and the answer is chosen from those. Guessing a phrase
and typing it fails whenever the site's wording differs from yours.

## What counts as applied

Only a confirmation from the site itself. If the form is still on the page after
submitting, the errors are read, the named fields are filled, and it tries
again — up to three times. A missing error message is not treated as success.

## Multiple profiles

Every file in `profiles/` is a separate person, each with its own Chrome
directory, answer cache, history and process. They run in parallel.

```jsonc
"target_roles":   ["AI Engineer", "LLM Engineer"],   // what they apply to
"boards":         {"greenhouse": ["stripe"]},        // optional, own companies
"same_person_as": ["other-profile"]                  // see below
```

`same_person_as` is for two profiles belonging to **one human** — a second email,
say. Their histories are pooled so a single job never receives two applications
under one name. Leave it out for genuinely different people; they should both be
free to apply to the same opening.

## Restraint

- At most 4 applications per company per day. Hammering one employer is what
  triggers a verification-code block.
- 20-50 seconds between applications.
- A site that flags a submission stops that run immediately.

## Your data

Nothing leaves your machine except the questions sent to Together AI. These stay
local and are all git-ignored:

```
.env                  API key
profiles/*.json       name, email, phone, address
data/resume*.pdf      your resume
data/answers-*.json   cached answers
data/history-*.json   what you applied to
data/chrome-*/        a copy of your Chrome cookies — treat as credentials
```

The Chrome directory is a copy of the handful of files carrying your session,
not your whole profile, so your real Chrome is untouched and can stay open.

## Requirements

Python 3.9+, Google Chrome. `run.sh` handles the virtualenv and Playwright.
