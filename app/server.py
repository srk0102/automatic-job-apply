"""
Everything on one port: job list, apply, history — for one person or several.

    python -m app.server        ->  http://localhost:8000

Each profile in profiles/ runs in its OWN process with its OWN Chrome
directory. Processes rather than threads because Playwright's sync API cannot
be driven from two threads of one process — trying it once hung both workers
for eleven minutes.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import random
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

from . import core, filler, jobs

PER_COMPANY_PER_DAY = 4        # hammering one employer is what earned a block

_state: dict = {}              # name -> {"busy":bool, "log":[...]}
_procs: dict = {}
_claimed: dict = {}      # group -> urls already handed to a worker
_lock = threading.Lock()


def history_path(name: str):
    return core.DATA / f"history-{name}.json"


def history(name: str) -> list:
    try:
        return json.loads(history_path(name).read_text())
    except Exception:
        return []


def record(name: str, job: dict, result: dict) -> None:
    h = history(name)
    h.insert(0, {
        "when": datetime.now().isoformat(timespec="seconds"),
        "company": job.get("company", ""), "title": job.get("title", ""),
        "url": job.get("url", ""), "status": result.get("status", ""),
        "reason": (result.get("reason") or "")[:200],
        "filled": len(result.get("filled", [])),
    })
    history_path(name).write_text(json.dumps(h[:800], indent=1))


def linked(name: str) -> list:
    """
    Profiles belonging to the same human, via "same_person_as".

    Two profiles for one person (a second email, say) match the same jobs. Left
    alone they would send two applications to one opening under one name, which
    reads as spam to the employer. Their histories are pooled so that cannot
    happen. Genuinely different people are not linked and may both apply.
    """
    names = {name}
    for who in core.people():
        rel = who.data.get("same_person_as") or []
        rel = [rel] if isinstance(rel, str) else rel
        if who.name == name:
            names |= set(rel)
        elif name in rel:
            names.add(who.name)
    return sorted(names)


def done_urls(name: str) -> set:
    """Anything already attempted, by this profile or a linked one."""
    return {h["url"] for n in linked(name) for h in history(n)}


def applied_today(name: str, company: str) -> int:
    today = datetime.now().date().isoformat()
    return sum(1 for n in linked(name) for h in history(n)
               if h.get("company") == company and h.get("when", "").startswith(today)
               and h.get("status") in ("applied", "rejected"))


# ── the worker (its own process, its own Chrome) ──────────────────────────────

def _worker(name: str, urls: list, submit: bool, q) -> None:
    who = core.person(name)
    by_company: dict = {}
    for url in urls:
        job = next((j for j in jobs.cached() if j["url"] == url), None)
        if not job:
            continue
        c = job["company"]
        if by_company.get(c, 0) + applied_today(name, c) >= PER_COMPANY_PER_DAY:
            q.put((name, "skip", job, {"status": "skipped",
                                       "reason": f"{PER_COMPANY_PER_DAY}/day cap for {c}"}))
            continue
        by_company[c] = by_company.get(c, 0) + 1

        q.put((name, "start", job, None))
        try:
            res = filler.apply_to(job, who, submit=submit)
        except Exception as e:
            res = {"status": "failed", "reason": str(e)[:160], "filled": []}
        q.put((name, "done", job, res))

        if res.get("status") == "blocked":
            q.put((name, "blocked", job, res))
            return
        time.sleep(random.uniform(20, 50))
    q.put((name, "finished", None, None))


def _collect(q) -> None:
    """Drain worker messages into the log the page polls."""
    while True:
        try:
            name, kind, job, res = q.get()
        except (EOFError, OSError):
            return
        st = _state.setdefault(name, {"busy": False, "log": []})
        if kind == "start":
            note(name, f'{job["company"]}: applying…')
        elif kind == "done":
            record(name, job, res)
            extra = "" if res["status"] == "applied" else f' — {(res.get("reason") or "")[:44]}'
            note(name, f'{job["company"]}: {res["status"]} '
                       f'({len(res.get("filled", []))} fields){extra}')
        elif kind == "skip":
            note(name, f'{job["company"]}: skipped, {res["reason"]}')
        elif kind == "blocked":
            note(name, "BLOCKED — stopping. Check that site by hand.")
        elif kind == "finished":
            st["busy"] = False
            note(name, "done")


def note(name: str, msg: str) -> None:
    st = _state.setdefault(name, {"busy": False, "log": []})
    st["log"].insert(0, f"{datetime.now():%H:%M:%S}  {msg}")
    del st["log"][40:]


def plan_runs() -> dict:
    """
    Decide which jobs each profile applies to.

    Profiles that are different people work from their own lists and may
    overlap. Profiles that are the same human share one pool, dealt out one at a
    time so both stay busy — without this, two profiles with matching roles
    meant the first claimed everything and the second sat idle.
    """
    groups: dict = {}
    for who in core.people():
        groups.setdefault(tuple(linked(who.name)), []).append(who)

    plan: dict = {}
    for members in groups.values():
        queues = {w.name: [j["url"] for j in jobs.for_person(w)
                           if j["url"] not in done_urls(w.name)] for w in members}
        for n in queues:
            plan[n] = []
        taken: set = set()
        while any(queues.values()):
            progressed = False
            for n in queues:
                while queues[n]:
                    url = queues[n].pop(0)
                    if url in taken:
                        continue
                    taken.add(url)
                    plan[n].append(url)
                    progressed = True
                    break
            if not progressed:
                break
    return plan


def start_run(name: str, urls: list, submit: bool) -> int:
    with _lock:
        st = _state.setdefault(name, {"busy": False, "log": []})
        if st["busy"]:
            return 0
        # Claim the URLs for this person's group before starting. History alone
        # is not enough: two profiles for one human, launched together, both
        # read the same "not yet applied" list and would each take every job.
        group = tuple(linked(name))
        taken = _claimed.setdefault(group, set())
        urls = [u for u in urls if u not in taken]
        if not urls:
            return 0
        taken.update(urls)
        st["busy"] = True
    p = mp.Process(target=_worker, args=(name, urls, submit, _QUEUE), daemon=True)
    p.start()
    _procs[name] = p
    return len(urls)


# ── page ──────────────────────────────────────────────────────────────────────

PAGE = """<!doctype html><meta charset=utf-8>
<title>jobbot</title>
<style>
:root{color-scheme:light dark}
body{font:14px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
     max-width:1000px;margin:0 auto;padding:24px}
h1{font-size:18px;margin:0 0 2px}.sub{opacity:.6;font-size:12px;margin-bottom:16px}
button{padding:7px 13px;border:0;border-radius:6px;font-weight:600;cursor:pointer;font-size:13px}
.go{background:#1a7f37;color:#fff}.stop{background:#b42318;color:#fff}.mut{background:rgba(128,128,128,.18);color:inherit}
.person{border:1px solid rgba(128,128,128,.28);border-radius:10px;padding:14px;margin:14px 0}
.ptop{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.pname{font-weight:700}.tag{font-size:11px;opacity:.6}
table{width:100%;border-collapse:collapse;margin-top:10px;font-size:13px}
td,th{padding:6px 8px;border-bottom:1px solid rgba(128,128,128,.18);text-align:left}
th{font-size:10px;text-transform:uppercase;opacity:.5}
.new{color:#1a7f37;font-weight:600}
.st{font-size:11px;padding:2px 7px;border-radius:9px;background:rgba(128,128,128,.18)}
.applied{background:#1a7f3733;color:#1a7f37}
.blocked,.rejected,.failed{background:#b4231833;color:#b42318}
.log{font:11px ui-monospace,Menlo,monospace;white-space:pre-wrap;opacity:.72;
     max-height:130px;overflow:auto;margin-top:8px}
</style>
<h1>jobbot</h1>
<div class=sub id=sub>loading…</div>
<button class=go id=refresh>Fetch jobs</button>
<button class=mut id=all>Apply for everyone</button>
<button class=stop id=stopall>Stop everything</button>
<label style="margin-left:8px;font-size:12px"><input type=checkbox id=submit checked> submit</label>
<div id=people></div>
<script>
const $=i=>document.getElementById(i);
const api=async(p,o)=>(await fetch(p,o)).json();
function render(d){
  $('sub').textContent=`${d.total} jobs cached · ${d.people.length} profile(s)`;
  $('people').innerHTML=d.people.map(p=>`
    <div class=person>
      <div class=ptop>
        <span class=pname>${p.label}</span>
        <span class=tag>${p.name} · ${p.matched} matching · ${p.applied} applied · ${p.cache} cached answers</span>
        <span style="flex:1"></span>
        ${p.busy?`<span class=tag>running…</span>
                   <button class=stop onclick="stop('${p.name}')">Stop</button>`
                :`<button class=mut onclick="run('${p.name}')">Apply to ${p.todo} new</button>`}
      </div>
      ${p.log.length?`<div class=log>${p.log.join('\\n')}</div>`:''}
      <table><thead><tr><th>Age</th><th>Company</th><th>Title</th><th></th></tr></thead><tbody>
      ${p.jobs.map(j=>`<tr>
        <td class="${j.age_days<=1?'new':''}">${j.age_days<=1?'today':j.age_days+'d'}</td>
        <td>${j.company}</td><td>${j.title}</td>
        <td>${j.done?`<span class="st ${j.done}">${j.done}</span>`
             :`<button class=mut onclick="one('${p.name}','${encodeURIComponent(j.url)}')">apply</button>`}</td>
      </tr>`).join('')}
      </tbody></table>
    </div>`).join('');
}
const load=async()=>render(await api('/api/state'));
$('refresh').onclick=async()=>{$('sub').textContent='fetching…';render(await api('/api/fetch',{method:'POST'}))};
$('stopall').onclick=()=>stop('');
$('all').onclick=async()=>{await api('/api/apply-all?submit='+$('submit').checked,{method:'POST'});poll()};
async function stop(n){await api('/api/stop'+(n?'?who='+n:''),{method:'POST'});load()}
async function run(n){await api(`/api/apply?who=${n}&submit=`+$('submit').checked,{method:'POST'});poll()}
async function one(n,u){await api(`/api/apply?who=${n}&url=${u}&submit=`+$('submit').checked,{method:'POST'});poll()}
function poll(){load();if(!window._t)window._t=setInterval(load,2500)}
load();
</script>
"""


def snapshot() -> dict:
    out = []
    for who in core.people():
        h = {x["url"]: x["status"]
             for n in linked(who.name) for x in history(n)}
        mine = jobs.for_person(who)
        for j in mine:
            j["done"] = h.get(j["url"], "")
        st = _state.get(who.name, {"busy": False, "log": []})
        out.append({
            "name": who.name, "label": who.label,
            "matched": len(mine), "todo": sum(1 for j in mine if not j["done"]),
            "applied": sum(1 for v in h.values() if v == "applied"),
            "cache": who.cached_count(), "busy": st["busy"], "log": st["log"][:12],
            "jobs": mine[:40],
        })
    return {"total": len(jobs.cached()), "people": out}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, obj, code=200, html=False):
        body = obj.encode() if html else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html" if html else "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/":
            return self._send(PAGE, html=True)
        if path == "/api/state":
            return self._send(snapshot())
        self._send({"error": "not found"}, 404)

    def do_POST(self):
        u = urlparse(self.path)
        q = dict(p.split("=", 1) for p in u.query.split("&") if "=" in p)
        submit = q.get("submit", "true").lower() == "true"

        if u.path == "/api/fetch":
            jobs.fetch()
            return self._send(snapshot())

        if u.path == "/api/apply":
            who = core.person(q.get("who", ""))
            if q.get("url"):
                urls = [unquote(q["url"])]
            else:
                skip = done_urls(who.name)
                urls = [j["url"] for j in jobs.for_person(who) if j["url"] not in skip]
            return self._send({"queued": start_run(who.name, urls, submit)})

        if u.path == "/api/stop":
            # Kill the worker outright. It sleeps 20-50s between jobs and can be
            # mid-form, so there is no safe point to wait for — terminating
            # loses at most one part-filled form, which was never submitted.
            names = [q["who"]] if q.get("who") else list(_procs)
            stopped = 0
            for n in names:
                p = _procs.get(n)
                if p and p.is_alive():
                    p.terminate()
                    p.join(timeout=5)
                    if p.is_alive():
                        p.kill()
                    stopped += 1
                    note(n, "stopped by user")
                with _lock:
                    _state.setdefault(n, {"busy": False, "log": []})["busy"] = False
                    _claimed.pop(tuple(linked(n)), None)
            return self._send({"stopped": stopped})

        if u.path == "/api/apply-all":
            # Everyone at once: separate processes, separate Chrome directories.
            plan = plan_runs()
            total = sum(start_run(name, urls, submit) for name, urls in plan.items())
            return self._send({"queued": total,
                               "per_profile": {n: len(u) for n, u in plan.items()}})

        self._send({"error": "not found"}, 404)


_QUEUE = None


def main() -> None:
    global _QUEUE
    mp.set_start_method("spawn", force=True)     # safe with Playwright
    _QUEUE = mp.Manager().Queue()
    threading.Thread(target=_collect, args=(_QUEUE,), daemon=True).start()

    if not jobs.cached():
        jobs.fetch()
    names = ", ".join(w.label for w in core.people())
    print(f"\n  jobbot  ->  http://localhost:{core.PORT}")
    print(f"  profiles: {names}\n")
    ThreadingHTTPServer(("127.0.0.1", core.PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
