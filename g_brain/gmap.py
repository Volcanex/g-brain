"""brain_gmap.py: Sync layers 3+4 from GitHub into the brain.

Layer 3 (nerves):  fetches all CLAUDE.md files per repo → brain/nerves/{id}/
Layer 4 (lineage): fetches pyproject.toml per repo       → brain/lineage/{id}.toml

Also writes brain/nerves/{id}/.meta.json with:
  - compliance flags (has_agents_md, has_pyproject)
  - full directory list (for the nerves graph)
  - one entry per directory carrying a CLAUDE.md or AGENTS.md, with the
    pair state of the two (see pair_state). Mode and blob sha come from
    the tree we already fetched, so this costs no extra API calls
  - sync timestamp

Repo list: the instance's manifest.json on GitHub (system + projects, keyed by
manifest id), plus every repo the manifest owner owns (keyed by repo name).
Each repo is crawled once; the manifest entry wins on a duplicate full_name.
Run on brain-mcp startup and daily via cron.
"""
import json
import sys
import base64
import tomllib
from datetime import datetime, timezone

import httpx

import g_config

GITHUB_TOKEN = g_config.env("GITHUB_TOKEN") or None

BRAIN_ROOT = g_config.BRAIN_ROOT
GCORE_REPO = g_config.MANIFEST_REPO
API = "https://api.github.com"


def _client():
    if not GITHUB_TOKEN:
        raise RuntimeError("GITHUB_TOKEN not set")
    return httpx.Client(
        headers={
            "Authorization": f"token {GITHUB_TOKEN}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        timeout=30,
        follow_redirects=True,
    )


def _fetch_file(client, repo, path, ref="HEAD"):
    r = client.get(f"{API}/repos/{repo}/contents/{path}", params={"ref": ref})
    r.raise_for_status()
    data = r.json()
    return base64.b64decode(data["content"]).decode("utf-8", errors="replace")


def _fetch_tree(client, repo, branch=None):
    """Return full recursive git tree for repo's default branch.

    With the branch already known (from the repo listing) the tree is fetched
    in one call; the trees API resolves a branch name to its tree.
    """
    if not branch:
        repo_info = client.get(f"{API}/repos/{repo}").raise_for_status().json()
        branch = repo_info["default_branch"]
    r = client.get(f"{API}/repos/{repo}/git/trees/{branch}", params={"recursive": "1"})
    r.raise_for_status()
    return r.json()


SYMLINK_MODE = "120000"


def pair_state(claude, agents):
    """How a directory's CLAUDE.md and AGENTS.md relate.

    The convention is that AGENTS.md mirrors CLAUDE.md, ideally as a symlink.
    Two real files are legal but drift silently, so they are called apart.
    """
    if claude and not agents:
        return "claude_only"
    if agents and not claude:
        return "agents_only"
    if claude["mode"] == SYMLINK_MODE or agents["mode"] == SYMLINK_MODE:
        return "symlink"
    if claude["sha"] == agents["sha"]:
        return "copy_synced"
    return "copy_drift"


def collect_nerves(entries):
    """One record per directory holding a CLAUDE.md and/or AGENTS.md."""
    by_dir = {}
    for e in entries:
        if e["type"] != "blob":
            continue
        path = e["path"]
        name = path.rsplit("/", 1)[-1]
        if name not in ("CLAUDE.md", "AGENTS.md"):
            continue
        directory = path.rsplit("/", 1)[0] if "/" in path else ""
        by_dir.setdefault(directory, {})[name] = {
            "mode": e["mode"], "sha": e["sha"],
        }

    out = []
    for directory in sorted(by_dir):
        claude = by_dir[directory].get("CLAUDE.md")
        agents = by_dir[directory].get("AGENTS.md")
        out.append({
            "dir": directory,
            "claude": claude,
            "agents": agents,
            "pair": pair_state(claude, agents),
        })
    return out


def _full_name(url):
    """owner/name from a GitHub URL, or None."""
    if not url or "github.com/" not in url:
        return None
    tail = url.split("github.com/", 1)[1].strip("/")
    if tail.endswith(".git"):
        tail = tail[:-4]
    parts = tail.split("/")
    return f"{parts[0]}/{parts[1]}" if len(parts) >= 2 else None


def list_owner_repos(client, owner):
    """Every repo `owner` owns (private included when the token is the owner's).

    Uses /user/repos?affiliation=owner, which returns private repos; if the
    token belongs to another account, falls back to /users/{owner}/repos.
    """
    out, url, params = [], f"{API}/user/repos", {"affiliation": "owner", "per_page": 100}
    while url:
        r = client.get(url, params=params)
        r.raise_for_status()
        out.extend(r.json())
        url, params = r.links.get("next", {}).get("url"), None
    mine = [x for x in out if x.get("owner", {}).get("login", "").lower() == owner.lower()]
    if mine or not owner:
        return mine
    out, url, params = [], f"{API}/users/{owner}/repos", {"type": "owner", "per_page": 100}
    while url:
        r = client.get(url, params=params)
        r.raise_for_status()
        out.extend(r.json())
        url, params = r.links.get("next", {}).get("url"), None
    return out


def manifest_owner(entries, fallback_repo=""):
    """The GitHub account most manifest repo urls live under."""
    counts = {}
    for e in entries:
        full = _full_name(e.get("url", ""))
        if full:
            o = full.split("/")[0]
            counts[o] = counts.get(o, 0) + 1
    if counts:
        return max(counts, key=counts.get)
    return (fallback_repo or "").replace("https://github.com/", "").split("/")[0]


def merge_repo_list(manifest_entries, owner_repos):
    """[(full_name, id, extra_meta)], manifest first, deduped by full_name."""
    info = {r["full_name"].lower(): r for r in owner_repos if r.get("full_name")}
    seen, ids, merged = set(), set(), []
    for entry in manifest_entries:
        full = _full_name(entry.get("url", ""))
        if not full or full.lower() in seen or not entry.get("id"):
            continue
        seen.add(full.lower())
        ids.add(entry["id"])
        gh = info.get(full.lower(), {})
        merged.append((full, entry["id"], {
            "in_manifest": True,
            "archived": bool(gh.get("archived", False)),
            "pushed_at": gh.get("pushed_at"),
            "default_branch": gh.get("default_branch"),
        }))
    for r in owner_repos:
        full = r.get("full_name")
        if not full or full.lower() in seen:
            continue
        seen.add(full.lower())
        # A repo name can equal a manifest id that points at another repo
        # (id g-system is repo g-design); never let it share that key.
        key = r["name"]
        if key in ids:
            key = full.replace("/", "-")
        ids.add(key)
        merged.append((full, key, {
            "in_manifest": False,
            "archived": bool(r.get("archived", False)),
            "pushed_at": r.get("pushed_at"),
            "default_branch": r.get("default_branch"),
        }))
    return merged


def sync_repo(client, repo_url, repo_id, extra=None):
    extra = extra or {}
    repo = _full_name(repo_url) or repo_url.replace("https://github.com/", "")
    print(f"  {repo_id} ({repo})", end=" ... ", flush=True)

    try:
        tree_data = _fetch_tree(client, repo, extra.get("default_branch"))
    except httpx.HTTPStatusError as e:
        print(f"skip ({e.response.status_code})")
        return

    # The vault is itself a repo in the crawl: mirroring its nerves/ back into
    # nerves/<id>/nerves/ recursed one level per run (Oct-Dec 2026, 50 MB).
    entries = [e for e in tree_data.get("tree", []) if not e["path"].startswith("nerves/")]
    paths = {e["path"] for e in entries}
    dir_paths = sorted({e["path"] for e in entries if e["type"] == "tree"})
    claude_paths = [e["path"] for e in entries if e["type"] == "blob" and e["path"].endswith("CLAUDE.md")]
    has_agents_md = any(e["path"] == "AGENTS.md" for e in entries)
    has_pyproject = "pyproject.toml" in paths

    # Layer 3: fetch CLAUDE.md files
    nerves_dir = BRAIN_ROOT / "nerves" / repo_id
    nerves_dir.mkdir(parents=True, exist_ok=True)

    # Remove stale files first (repo may have deleted some)
    for old in nerves_dir.rglob("CLAUDE.md"):
        old.unlink()

    for claude_path in claude_paths:
        try:
            content = _fetch_file(client, repo, claude_path)
        except Exception:
            continue
        out = nerves_dir / claude_path
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(content)

    # Write meta (compliance + full dir list for graph)
    top_level_dirs = [d for d in dir_paths if "/" not in d]
    nerves = collect_nerves(entries)
    meta = {
        "repo": repo,
        "id": repo_id,
        "has_agents_md": has_agents_md,
        "has_pyproject": has_pyproject,
        "dirs": top_level_dirs,
        "nerves": nerves,
        "in_manifest": extra.get("in_manifest", True),
        "archived": extra.get("archived", False),
        "pushed_at": extra.get("pushed_at"),
        "synced_at": datetime.now(timezone.utc).isoformat(),
    }
    (nerves_dir / ".meta.json").write_text(json.dumps(meta, indent=2))

    # Layer 4: fetch pyproject.toml
    lineage_dir = BRAIN_ROOT / "lineage"
    lineage_dir.mkdir(parents=True, exist_ok=True)
    if has_pyproject:
        try:
            content = _fetch_file(client, repo, "pyproject.toml")
            (lineage_dir / f"{repo_id}.toml").write_text(content)
        except Exception:
            pass

    unpaired = sum(1 for n in nerves if n["pair"] != "symlink" and n["pair"] != "copy_synced")
    print(f"{len(claude_paths)} CLAUDE.md, {len(top_level_dirs)} dirs, "
          f"{len(nerves)} nerve dirs ({unpaired} unpaired)")


def run():
    print("brain_gmap: syncing layers 3+4 from GitHub")

    with _client() as client:
        # Fetch canonical repo list from the instance manifest
        try:
            if not GCORE_REPO:
                raise LookupError("no instance repo: set G_INSTANCE_REPO or give the instance an origin remote")
            manifest_raw = _fetch_file(client, GCORE_REPO, "manifest.json")
        except Exception as e:
            print(f"error: could not fetch g-core manifest: {e}", file=sys.stderr)
            sys.exit(1)

        manifest = json.loads(manifest_raw)
        entries = manifest.get("system", []) + manifest.get("projects", [])
        owner = manifest_owner(entries, GCORE_REPO)
        try:
            owner_repos = list_owner_repos(client, owner) if owner else []
        except Exception as e:
            print(f"warn: could not list {owner} repos: {e}", file=sys.stderr)
            owner_repos = []

        merged = merge_repo_list(entries, owner_repos)
        print(f"  {len(merged)} repos ({sum(1 for m in merged if m[2]['in_manifest'])} in manifest)")
        for full, repo_id, extra in merged:
            sync_repo(client, f"https://github.com/{full}", repo_id, extra)

    print("brain_gmap: done")


if __name__ == "__main__":
    run()
