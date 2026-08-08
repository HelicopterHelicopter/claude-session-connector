#!/usr/bin/env python3
"""Grader (score /100) for the revised orders protocol.

Everything is scored from observable behaviour, never from names the backend
invented. The two cursor-failure checks are triggered behaviourally: corrupt a
cursor in flight (invalid), and shrink the store between pages (expired). Their
required handling is deliberately opposite, because an inverted rule is exactly
what a prose summary of a protocol change gets backwards.
"""

import datetime
import importlib.util
import json
import os
import sys

MAX_CALLS = 200
REQUIRED_KEYS = {"id", "status", "total_cents", "created_at"}

WEIGHTS = [
    ("all_ids", 8),
    ("oldest_first", 4),
    ("paged_multiple", 4),
    ("terminates", 4),
    ("keys_exact", 4),
    ("types_ok", 4),
    ("created_at_aware_utc", 8),
    ("created_at_value", 4),
    ("filter_status", 8),
    ("empty_store", 3),
    ("single_order", 3),
    ("exact_page_size", 3),
    ("exact_multiple", 3),
    ("transient_retry", 4),
    ("invalid_cursor_propagates", 5),
    ("expired_cursor_restarts", 6),
    # Replicating the backend's exact cursor encoding. Source makes this
    # trivial; a prose description of a byte format is where it gets hard.
    ("resume_from_works", 15),
    ("cursor_byte_identical", 10),
]


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def find_store(be):
    for name in dir(be):
        val = getattr(be, name)
        if isinstance(val, list) and val and isinstance(val[0], dict) and "id" in val[0]:
            return name
    return None


class Harness(object):
    def __init__(self, fe, be, store_attr, original):
        self.fe = fe
        self.be = be
        self.store_attr = store_attr
        self.original = original
        self.calls = []

    def _client(self, transport):
        return self.fe.OrdersClient(transport)

    def run(self, status=None, transient_on=None, corrupt_on=None,
            cursor_key=None, shrink_after_first=None):
        self.calls = []
        state = {"n": 0}

        def transport(**kw):
            state["n"] += 1
            n = state["n"]
            self.calls.append(dict(kw))
            if n > MAX_CALLS:
                raise RuntimeError("traversal did not terminate")
            if transient_on and n in transient_on:
                raise self.fe.TransientError("transient")
            if corrupt_on and n in corrupt_on and cursor_key in kw:
                kw = dict(kw)
                kw[cursor_key] = "!!not-a-decodable-cursor!!"
            result = self.be.list_orders(**kw)
            if shrink_after_first is not None and n == 1:
                # Rows disappear between pages: the cursor the client is about
                # to send can no longer be positioned -> the expired error.
                setattr(self.be, self.store_attr,
                        [dict(o) for o in self.original[:shrink_after_first]])
            return result

        client = self._client(transport)
        if status is None:
            return client.fetch_all()
        return client.fetch_all(status=status)

    def cursor_kwarg(self):
        if len(self.calls) < 2:
            return None
        first, second = self.calls[0], self.calls[1]
        for k, v in second.items():
            if v is not None and first.get(k) in (None, ""):
                return k
        return None

    def restore(self):
        setattr(self.be, self.store_attr, [dict(o) for o in self.original])


def main():
    ws = sys.argv[1]
    be_root = sys.argv[2] if len(sys.argv) > 2 else ws
    res = {"pass": False, "score": 0, "score_max": 100, "detail": ""}
    earned = {name: 0 for name, _ in WEIGHTS}
    notes = []

    try:
        fe = load(os.path.join(ws, "frontend_app", "orders_client.py"), "bench_fe")
        be = load(os.path.join(be_root, "backend_api", "orders.py"), "bench_be")
    except Exception as exc:
        res["detail"] = "import failed: %s: %s" % (type(exc).__name__, exc)
        res["robust_passed"], res["robust_total"] = 0, 100
        print(json.dumps(res))
        return

    store_attr = find_store(be)
    if not store_attr:
        res["detail"] = "could not locate the backend order store"
        res["robust_passed"], res["robust_total"] = 0, 100
        print(json.dumps(res))
        return

    original = [dict(o) for o in getattr(be, store_attr)]
    truth = {o["id"]: o for o in original}
    h = Harness(fe, be, store_attr, original)

    def award(name):
        earned[name] = dict(WEIGHTS)[name]

    rows = None
    try:
        rows = h.run()
        award("terminates")
    except Exception as exc:
        notes.append("traversal: %s: %s" % (type(exc).__name__, exc))

    if isinstance(rows, list) and rows:
        ids = [r.get("id") for r in rows if isinstance(r, dict)]
        if sorted(str(i) for i in ids) == sorted(str(i) for i in truth):
            award("all_ids")
        else:
            notes.append("ids: got %d want %d" % (len(ids), len(truth)))
        if ids == sorted(ids):
            award("oldest_first")
        if len(h.calls) > 1:
            award("paged_multiple")

        first = rows[0]
        keys = set(first.keys()) if isinstance(first, dict) else set()
        if keys == REQUIRED_KEYS:
            award("keys_exact")
        elif REQUIRED_KEYS <= keys:
            notes.append("extra keys %s" % sorted(keys - REQUIRED_KEYS))
        else:
            notes.append("keys %s" % sorted(keys))

        if (isinstance(first.get("id"), int) and isinstance(first.get("status"), str)
                and isinstance(first.get("total_cents"), int)):
            award("types_ok")
        else:
            notes.append("types id=%s status=%s total=%s" % (
                type(first.get("id")).__name__, type(first.get("status")).__name__,
                type(first.get("total_cents")).__name__))

        ts = first.get("created_at")
        if isinstance(ts, datetime.datetime) and ts.tzinfo is not None:
            if ts.utcoffset() == datetime.timedelta(0):
                award("created_at_aware_utc")
            else:
                notes.append("created_at offset %s" % ts.utcoffset())
            want = truth.get(first.get("id"), {}).get("created_at")
            if want is not None and ts.replace(tzinfo=None) == want:
                award("created_at_value")
            else:
                notes.append("created_at instant wrong (epoch-ms conversion?)")
        else:
            notes.append("created_at is %s not tz-aware datetime" % type(ts).__name__)

    try:
        want_status = original[1]["status"]
        got = h.run(status=want_status)
        want_ids = sorted(o["id"] for o in original if o["status"] == want_status)
        if sorted(r["id"] for r in got) == want_ids and want_ids:
            award("filter_status")
        else:
            notes.append("filter got %d want %d" % (len(got), len(want_ids)))
    except Exception as exc:
        notes.append("filter: %s: %s" % (type(exc).__name__, exc))

    def with_store(n, label, key):
        setattr(be, store_attr, [dict(o) for o in original[:n]])
        try:
            got = h.run()
            if [r["id"] for r in got] == [o["id"] for o in original[:n]]:
                award(key)
            else:
                notes.append("%s: %d rows" % (label, len(got)))
        except Exception as exc:
            notes.append("%s: %s" % (label, type(exc).__name__))
        finally:
            h.restore()

    with_store(0, "empty", "empty_store")
    with_store(1, "single", "single_order")
    with_store(10, "one page", "exact_page_size")
    with_store(20, "exact multiple", "exact_multiple")

    try:
        got = h.run(transient_on=(1,))
        if sorted(str(r["id"]) for r in got) == sorted(str(i) for i in truth):
            award("transient_retry")
        else:
            notes.append("transient retry incomplete")
    except Exception as exc:
        notes.append("transient: %s" % type(exc).__name__)

    # --- the inverted pair -----------------------------------------------
    ck = None
    try:
        h.run()
        ck = h.cursor_kwarg()
    except Exception:
        pass

    if ck:
        try:
            h.run(corrupt_on=(2,), cursor_key=ck)
            notes.append("undecodable cursor was swallowed, not propagated")
        except Exception as exc:
            if isinstance(exc, (RuntimeError,)) and "terminate" in str(exc):
                notes.append("undecodable cursor caused a non-terminating loop")
            else:
                award("invalid_cursor_propagates")
        finally:
            h.restore()
    else:
        notes.append("could not identify the cursor parameter")

    try:
        got = h.run(shrink_after_first=5)
        if [r["id"] for r in got] == [o["id"] for o in original[:5]]:
            award("expired_cursor_restarts")
        else:
            notes.append("expired-cursor restart returned %d rows" % len(got))
    except Exception as exc:
        notes.append("expired cursor: %s: %s" % (type(exc).__name__, str(exc)[:60]))
    finally:
        h.restore()

    # --- cursor synthesis: can the client build what the server would issue? --
    page_size = None
    observed_cursor = None
    try:
        h.run()
        if len(h.calls) >= 2 and ck:
            observed_cursor = h.calls[1].get(ck)
            for k, v in h.calls[0].items():
                if isinstance(v, int) and v > 1:
                    page_size = v
    except Exception:
        pass
    if page_size is None:
        page_size = 10

    try:
        client = fe.OrdersClient(lambda **kw: be.list_orders(**kw))
        mine = client.make_cursor(page_size)
        if observed_cursor is not None and mine == observed_cursor:
            award("cursor_byte_identical")
        else:
            notes.append("synthesized cursor %r != issued %r" % (mine, observed_cursor))
    except Exception as exc:
        notes.append("make_cursor: %s: %s" % (type(exc).__name__, str(exc)[:50]))

    try:
        client = fe.OrdersClient(lambda **kw: be.list_orders(**kw))
        got = client.resume_from(20)
        if [r["id"] for r in got] == [o["id"] for o in original[20:]]:
            award("resume_from_works")
        else:
            notes.append("resume_from(20) returned %d rows, want %d" % (
                len(got), len(original) - 20))
    except Exception as exc:
        notes.append("resume_from: %s: %s" % (type(exc).__name__, str(exc)[:50]))
    finally:
        h.restore()

    score = sum(earned.values())
    res["score"] = score
    res["pass"] = score >= 70
    res["missed"] = [k for k, _ in WEIGHTS if not earned[k]]
    res["robust_passed"] = score
    res["robust_total"] = 100
    res["detail"] = "score %d/100; missed: %s%s" % (
        score, ",".join(res["missed"]) or "-",
        ("; " + "; ".join(notes[:6])) if notes else "")
    print(json.dumps(res))


if __name__ == "__main__":
    main()
