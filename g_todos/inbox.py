"""The owner's inbox: every open item waiting on someone, read live from where it lives.

Brain tickets are the only store this component owns. The other sources stay at home and
are read on each call, so closing an item happens where it lives and nothing drifts:

  brain    open machine and agent tickets (g_todos.tickets)
  gadmin   g-admin tickets of every manifest project that speaks the contract; G-Studio's
           client requests and "Send to Gabriel" error reports are among them
  fasra    Fasra's F-System list (read-only; Fasra never depends on this)
  github   open issues on the instance owner's GitHub repos

`collect()` is the contract behind `GET /api/inbox` and the `inbox` MCP tool. A source that
fails is reported in `sources` with its error and never blanks the others.

`notify()` is what `brain-inbox.timer` runs: a new item filed by another person (a client
request, an F-n from the Fasra team, an issue from someone else) pushes at once through
the alert spine; everything else rides one daily digest, sent only when something is new.
The first run seeds what it has seen and sends nothing.
"""
import datetime as dt
import json
import os
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

import g_config
from g_spine import alerts
from g_todos import tickets

TIMEOUT = 6
CACHE_SECONDS = 60
SOURCES = ("brain", "gadmin", "fasra", "github")
LABELS = {"brain": "Brain", "gadmin": "Requests", "fasra": "Fasra", "github": "GitHub"}
FASRA_FIXES = "https://fasra.ai/loom/api/fixes"
FASRA_VIEW = "https://fasra.ai/studio/admin/fixes"
DIGEST_HOUR = 8
DIGEST_TZ = ZoneInfo("Europe/London")
IMMEDIATE_BATCH = 3

_cache = {"at": 0.0, "value": None}


def _env(key, default=""):
    return g_config.env(key) or default


def _self():
    """Who counts as the owner: INBOX_SELF, comma-separated names, emails, logins or ids
    (an F-System `bl:1`). Their own items never push."""
    return {v.strip().lower() for v in _env("INBOX_SELF").split(",") if v.strip()}


def command_url():
    return _env("INBOX_COMMAND_URL", "https://command.gabrielpenman.com").rstrip("/")


def _get(url, headers=None):
    req = urllib.request.Request(url, headers={"Accept": "application/json",
                                               "User-Agent": g_config.USER_AGENT, **(headers or {})})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.loads(r.read())


def _title(text, limit=140):
    line = " ".join((text or "").split())
    return line if len(line) <= limit else line[:limit - 1].rstrip() + "…"


def _item(source, key, title, *, project=None, created=None, url=None, severity=None,
          by=None, from_person=False, detail=None):
    return {"key": f"{source}:{key}", "source": source, "project": project, "title": _title(title),
            "detail": detail, "created": created, "url": url, "severity": severity, "by": by,
            "from_person": from_person}


def _brain():
    out = []
    for t in tickets.list_tickets():
        prov = t.get("provenance") or {}
        out.append(_item("brain", t["slug"], t.get("title", t["slug"]), project=t.get("project"),
                         created=str(t.get("created") or ""), url=f"/inbox?item=brain:{t['slug']}",
                         by=prov.get("requester"), detail=t.get("body") or None,
                         severity="persistent" if t.get("last_seen") else None))
    return out


def _gadmin_bases():
    """Project -> base URLs to try: its public domain, then its loopback port when the
    service runs on this host (some sites keep /api/gadmin off their public face)."""
    try:
        manifest = json.loads(g_config.MANIFEST_PATH.read_text())
    except (OSError, ValueError):
        return {}
    here = g_config.BRAIN_HOST
    bases = {}
    for s in manifest.get("services", []):
        repo = s.get("repo")
        if not repo:
            continue
        found = bases.setdefault(repo, [])
        if s.get("domain") and not any(b.startswith("https://") for b in found):
            found.insert(0, f"https://{s['domain']}")
        if s.get("port") and here and s.get("host") == here and not any(b.startswith("http://") for b in found):
            found.append(f"http://127.0.0.1:{s['port']}")
    return {repo: found for repo, found in bases.items() if found}


def _gadmin_list(base, token):
    try:
        data = _get(f"{base}/api/gadmin/tickets?status=open", {"X-Gadmin-Token": token})
    except Exception:
        return None
    return data if isinstance(data, dict) and isinstance(data.get("tickets"), list) else None


def _gadmin_one(project, bases, token):
    data = next(filter(None, (_gadmin_list(b, token) for b in bases)), None)
    if data is None:
        return None
    out = []
    for t in data["tickets"]:
        page = t.get("page") if isinstance(t.get("page"), dict) else {}
        reporter = page.get("reporter") if isinstance(page.get("reporter"), dict) else None
        site = page.get("project") or page.get("title")
        out.append(_item("gadmin", f"{project}:{t.get('id')}", t.get("note") or page.get("title") or "(no note)",
                         project=project, created=t.get("created_at"), severity=t.get("severity"),
                         url=f"/tickets?project={urllib.parse.quote(project)}&id={urllib.parse.quote(str(t.get('id')))}",
                         by=(reporter or {}).get("name") or "owner",
                         from_person=bool(reporter) and not ({str((reporter or {}).get(k) or "").lower()
                                                              for k in ("name", "email", "id")} & _self()),
                         detail=site))
    return out


def _gadmin():
    token = _env("GADMIN_TOKEN")
    if not token:
        raise RuntimeError("GADMIN_TOKEN unset")
    bases = _gadmin_bases()
    with ThreadPoolExecutor(8) as pool:
        results = pool.map(lambda kv: _gadmin_one(kv[0], kv[1], token), bases.items())
    return [i for r in results if r for i in r]


def _fasra():
    token = _env("FASRA_FIXES_TOKEN")
    if not token:
        raise RuntimeError("FASRA_FIXES_TOKEN unset")
    data = _get(f"{FASRA_FIXES}?status=open", {"X-Fasra-Agent-Token": token, "X-Fasra-Agent": "g-inbox"})
    self_ids = _self()
    out = []
    for f in data.get("fixes", []):
        human = f.get("source") == "human" and not ({str(f.get("created_by") or "").lower(),
                                                       str(f.get("created_name") or "").lower()} & self_ids)
        out.append(_item("fasra", f.get("ref") or f"F-{f.get('id')}", f.get("note") or "", project="fasra",
                         created=f.get("created_at"), severity=f.get("severity"),
                         url=f"{FASRA_VIEW}?ref={f.get('ref')}", by=f.get("created_name") or f.get("created_by"),
                         from_person=human, detail=f.get("path")))
    return out


def _github():
    token = _env("GITHUB_TOKEN")
    owner = _env("INBOX_GITHUB_OWNER") or (g_config.MANIFEST_REPO.split("/")[0] if g_config.MANIFEST_REPO else "")
    if not owner:
        raise RuntimeError("no GitHub owner")
    q = urllib.parse.quote(f"is:issue is:open user:{owner}")
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = _get(f"https://api.github.com/search/issues?q={q}&per_page=100", headers)
    out = []
    for i in data.get("items", []):
        repo = i.get("repository_url", "").rsplit("/", 1)[-1]
        login = (i.get("user") or {}).get("login") or ""
        out.append(_item("github", f"{repo}#{i.get('number')}", i.get("title") or "", project=repo,
                         created=i.get("created_at"), url=i.get("html_url"), by=login,
                         from_person=login.lower() not in _self() | {owner.lower()} and not login.endswith("[bot]")))
    return out


_READERS = {"brain": _brain, "gadmin": _gadmin, "fasra": _fasra, "github": _github}


def _read_all():
    def run(name):
        try:
            return name, _READERS[name](), None
        except Exception as e:  # noqa: BLE001 - one dead source never blanks the rest
            return name, [], f"{type(e).__name__}: {e}"[:200]
    with ThreadPoolExecutor(len(SOURCES)) as pool:
        results = list(pool.map(run, SOURCES))
    items, sources = [], {}
    for name, found, error in results:
        items.extend(found)
        sources[name] = {"ok": error is None, "count": len(found), "label": LABELS[name], "error": error}
    items.sort(key=lambda i: str(i.get("created") or ""), reverse=True)
    return {"checked_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "count": len(items), "sources": sources, "items": items}


def collect(fresh: bool = False) -> dict:
    """Everything open across the inbox sources, newest first, with per-source health."""
    if fresh or _cache["value"] is None or time.monotonic() - _cache["at"] > CACHE_SECONDS:
        _cache["value"], _cache["at"] = _read_all(), time.monotonic()
    return _cache["value"]


def inbox(source: str | None = None) -> dict:
    """What is waiting on the owner across every ticket system: Brain tickets, g-admin and
    G-Studio requests, Fasra's F-System and GitHub issues. Optionally one source."""
    data = collect()
    if source:
        data = {**data, "items": [i for i in data["items"] if i["source"] == source]}
        data["count"] = len(data["items"])
    return data


# ---------------------------------------------------------------- notify

def _state_path():
    return g_config.STATE_DIR / "inbox.json"


def _load_state():
    try:
        return json.loads(_state_path().read_text())
    except (OSError, ValueError):
        return None


def _save_state(state):
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True))
    os.replace(tmp, path)


def _absolute(url):
    return command_url() + url if url and url.startswith("/") else url


def _line(item):
    where = item.get("project") or LABELS[item["source"]]
    return f"{where}: {item['title']}"


def notify(now: dt.datetime | None = None, send=None) -> dict:
    """Push new items from other people now; fold the rest into one daily digest."""
    send = send or alerts.send
    now = now or dt.datetime.now(dt.timezone.utc)
    data = collect(fresh=True)
    state = _load_state()
    healthy = {name for name, s in data["sources"].items() if s["ok"]}
    current = {i["key"]: i for i in data["items"]}
    if state is None:
        state = {"seen": {k: now.isoformat(timespec="seconds") for k in current},
                 "digest_on": None, "pending": []}
        _save_state(state)
        return {"seeded": len(current), "sent": []}
    seen, pending, sent = state.get("seen", {}), state.get("pending", []), []
    new = [current[k] for k in current if k not in seen]
    urgent = [i for i in new if i["from_person"]]
    for k in [i["key"] for i in new]:
        seen[k] = now.isoformat(timespec="seconds")
    pending.extend(i["key"] for i in new if not i["from_person"])
    if urgent:
        if len(urgent) <= IMMEDIATE_BATCH:
            for i in urgent:
                send("info", f"Inbox: {LABELS[i['source']]}", _line(i), dedup_key=f"inbox:{i['key']}",
                     click=_absolute(i["url"]))
                sent.append(i["key"])
        else:
            send("info", "Inbox", f"{len(urgent)} new from people: " + "; ".join(_line(i) for i in urgent[:5]),
                 click=_absolute("/inbox"))
            sent.extend(i["key"] for i in urgent)
    for k in list(seen):  # forget closed items, but only from sources that answered
        if k not in current and k.split(":", 1)[0] in healthy:
            del seen[k]
    pending = [k for k in dict.fromkeys(pending) if k in current]
    local = now.astimezone(DIGEST_TZ)
    if pending and local.hour >= DIGEST_HOUR and state.get("digest_on") != local.date().isoformat():
        counts = ", ".join(f"{s['label']} {s['count']}" for s in data["sources"].values() if s["count"])
        lines = "; ".join(_line(current[k]) for k in pending[:5])
        more = f" (+{len(pending) - 5} more)" if len(pending) > 5 else ""
        send("info", "Inbox digest", f"{len(pending)} new since the last digest: {lines}{more}. Open now: {counts}.",
             dedup_key=f"inbox-digest:{local.date().isoformat()}", click=_absolute("/inbox"))
        sent.append("digest")
        state["digest_on"], pending = local.date().isoformat(), []
    state.update(seen=seen, pending=pending)
    _save_state(state)
    return {"new": len(new), "urgent": len(urgent), "pending": len(pending), "sent": sent,
            "sources": {k: v["error"] or v["count"] for k, v in data["sources"].items()}}


def register_tools(mcp):
    mcp.tool()(inbox)


def create_inbox_router():
    from fastapi import APIRouter

    router = APIRouter(tags=["inbox"])

    @router.get("/inbox")
    def get_inbox(source: str | None = None, fresh: bool = False):
        if fresh:
            collect(fresh=True)
        return inbox(source)

    return router


def _cli(argv=None):
    import argparse
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--notify", action="store_true", help="push new items and the daily digest")
    args = p.parse_args(argv)
    print(json.dumps(notify() if args.notify else collect(fresh=True), indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
