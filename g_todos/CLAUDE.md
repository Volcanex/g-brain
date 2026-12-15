# g_todos: owner commitments and machine work

This package belongs to the todos component together with `brain_todos.py` and
`outlets/`. It imports only shared config and the alert spine across components.

- `text.py` normalizes captured text and records requester, composer and source,
  defaulting missing provenance to `unknown`.
- `tickets.py` stores machine and agent work in `tickets/`, with open, done and
  dropped states. Stable `source_key` values deduplicate retries, including closed
  tickets. Bodies are one paragraph of at most 800 characters.
- `register_tools` adds create, list and close ticket tools to `brain_todos.mcp`.
  The host mounts that MCP and includes `create_tickets_router()` at `/api/tickets`.
  Tickets do not enter owner todos, calendars, reminders or pulse commitments.
- `ensure_ticket(source_key, title, body, project)` is the call for a watcher (the spine) that
  sees a persistent failure: it opens one ticket per key, then stamps `last_seen` and counts
  `seen` on each repeat, and reopens a closed one when the failure recurs.
  `resolve_ticket(source_key, note)` closes it when the condition clears. Over HTTP they are
  `POST /api/tickets/ensure` and `POST /api/tickets/resolve` (same fields as JSON). The
  g-spine may not import g-todos (tests/test_boundaries.py), so code in `g_spine/` uses the
  HTTP routes; code elsewhere may import the functions.
- `inbox.py` is the owner's one inbox: `collect()` reads Brain tickets, every manifest
  project that speaks the g-admin contract (G-Studio's client requests and error reports
  among them), Fasra's F-System (`FASRA_FIXES_TOKEN`) and GitHub issues on the owner's repos,
  live, with no copy. `GET /api/inbox` and the `inbox` MCP tool serve it, and G-Command's
  `/inbox` page renders it. `python -m g_todos.inbox --notify` (`brain-inbox.timer`, every 5
  min) pushes a new item filed by another person at once through the spine, and folds the
  rest into one daily digest after 08:00 London, sent only when something is new. Its state
  is `.pulse/state/inbox.json`; the first run seeds and sends nothing. `INBOX_SELF`
  lists the owner's names, logins and F-System ids, whose own items never push.
- `storage.py` holds each store's exclusive file lock across source lookup, slug
  allocation and writes. Saves replace files atomically from a temporary file in
  the same directory.

Owner todos still live in `brain_todos.py`. Every writer uses its public boundary
for provenance, owner-action checks, source idempotency and normalized text.
Consumers use `get`, `iter_todos`, `serialize`, `create`, `update_todo` and `upsert`.
Public `upsert` always checks wording. Only internal lifecycle updates can skip
the check when an existing record's title and body are unchanged. Additional
`source_keys` retain title duplicates' event identities and share the primary
`source_key` lookup, including after completion.
Reads derive expiry without writes. The CLI is a read-only compatibility report.
Set `BRAIN_ROOT` before imports and use invented temporary fixtures in tests.
