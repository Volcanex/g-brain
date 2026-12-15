"""The inbox reads every source live and pushes only what is new."""
import datetime as dt

import pytest


@pytest.fixture
def inbox(tmp_path, monkeypatch):
    from g_todos import inbox, tickets
    monkeypatch.setattr(tickets, "TICKETS_DIR", tmp_path / "tickets")
    monkeypatch.setattr(inbox, "_state_path", lambda: tmp_path / "state" / "inbox.json")
    monkeypatch.setattr(inbox, "_cache", {"at": 0.0, "value": None})
    feeds = {"gadmin": [], "fasra": [], "github": []}
    for name in feeds:
        monkeypatch.setitem(inbox._READERS, name, lambda name=name: list(feeds[name]))
    return inbox, tickets, feeds


def _person(inbox, n):
    return inbox._item("gadmin", f"g-studio:{n}", f"Client request {n}", project="g-studio",
                       url=f"/tickets?project=g-studio&id={n}", by="Client", from_person=True)


def test_collect_merges_sources_and_survives_a_dead_one(inbox, monkeypatch):
    inbox_mod, tickets, feeds = inbox
    tickets.create_ticket("Agent work", "Body.", project="sample")
    feeds["gadmin"].append(_person(inbox_mod, 1))

    def dead():
        raise RuntimeError("down")
    monkeypatch.setitem(inbox_mod._READERS, "fasra", dead)
    data = inbox_mod.collect(fresh=True)
    assert {i["source"] for i in data["items"]} == {"brain", "gadmin"}
    assert data["sources"]["fasra"]["ok"] is False and "down" in data["sources"]["fasra"]["error"]
    assert data["sources"]["brain"]["count"] == 1
    assert inbox_mod.inbox("gadmin")["count"] == 1


def test_notify_seeds_then_pushes_people_now_and_digests_the_rest(inbox):
    inbox_mod, tickets, feeds = inbox
    sent = []
    send = lambda level, source, msg, dedup_key=None, click=None: sent.append((source, msg, click))
    morning = dt.datetime(2026, 12, 15, 7, 0, tzinfo=dt.timezone.utc)
    tickets.create_ticket("Old agent work")
    assert inbox_mod.notify(morning, send)["seeded"] == 1 and sent == []

    feeds["gadmin"].append(_person(inbox_mod, 2))
    tickets.create_ticket("New agent work")
    out = inbox_mod.notify(morning, send)
    assert out["urgent"] == 1 and out["pending"] == 1 and len(sent) == 1
    assert sent[0][0] == "Inbox: Requests" and sent[0][2].endswith("/tickets?project=g-studio&id=2")

    later = morning.replace(hour=9)
    out = inbox_mod.notify(later, send)
    assert sent[-1][0] == "Inbox digest" and "New agent work" in sent[-1][1] and out["pending"] == 0
    assert inbox_mod.notify(later.replace(hour=10), send)["sent"] == []


def test_notify_batches_many_and_keeps_items_of_a_failed_source(inbox, monkeypatch):
    inbox_mod, tickets, feeds = inbox
    sent = []
    send = lambda level, source, msg, dedup_key=None, click=None: sent.append(source)
    now = dt.datetime(2026, 12, 15, 6, 0, tzinfo=dt.timezone.utc)
    feeds["gadmin"].append(_person(inbox_mod, 1))
    inbox_mod.notify(now, send)
    feeds["gadmin"].extend(_person(inbox_mod, n) for n in range(2, 7))
    inbox_mod.notify(now, send)
    assert sent == ["Inbox"]

    def dead():
        raise RuntimeError("down")
    monkeypatch.setitem(inbox_mod._READERS, "gadmin", dead)
    inbox_mod.notify(now, send)
    monkeypatch.setitem(inbox_mod._READERS, "gadmin", lambda: list(feeds["gadmin"]))
    inbox_mod.notify(now, send)
    assert sent == ["Inbox"]
