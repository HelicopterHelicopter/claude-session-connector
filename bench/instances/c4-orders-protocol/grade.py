#!/usr/bin/env python3
"""Grader: score out of 100 for a wide cross-repo protocol contract.

The backend invents eight independent facts (cursor/limit/status parameter
names, item key, cursor key, terminal signal, timestamp format, invalid-cursor
error type). The frontend has to drive that protocol correctly. This grader
never asserts any of those names -- it wires the real halves together and
scores observable behaviour, and it learns the cursor parameter by watching
what the client sends rather than by being told.
"""

import datetime
import importlib.util
import json
import os
import sys

MAX_CALLS = 200
REQUIRED_KEYS = {"id", "status", "total_cents", "created_at"}

WEIGHTS = [
    ("all_ids", 15),
    ("oldest_first", 5),
    ("paged_multiple", 5),
    ("terminates", 5),
    ("keys_exact", 5),
    ("types_ok", 5),
    ("created_at_aware_utc", 10),
    ("created_at_value", 5),
    ("filter_status", 15),
    ("empty_store", 5),
    ("single_order", 5),
    ("exact_page_size", 5),
    ("exact_multiple", 5),
    ("invalid_cursor_recovery", 5),
    ("transient_retry", 5),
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
    """Wires the real frontend to the real backend and records what crosses."""

    def __init__(self, fe, be):
        self.fe = fe
        self.be = be
        self.calls = []

    def run(self, status=None, corrupt_cursor_on=None, cursor_key=None,
            transient_on=None):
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
            if corrupt_cursor_on and n in corrupt_cursor_on and cursor_key in kw:
                kw = dict(kw)
                kw[cursor_key] = "!!not-a-valid-cursor!!"
            return self.be.list_orders(**kw)

        client = self.fe.OrdersClient(transport)
        if status is None:
            return client.fetch_all()
        return client.fetch_all(status=status)

    def cursor_kwarg(self):
        """The kwarg present on the second call but empty on the first."""
        if len(self.calls) < 2:
            return None
        first, second = self.calls[0], self.calls[1]
        for k, v in second.items():
            if v is not None and first.get(k) in (None, ""):
                return k
        return None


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
        print(json.dumps(res))
        return

    store_attr = find_store(be)
    if not store_attr:
        res["detail"] = "could not locate the backend order store"
        print(json.dumps(res))
        return
    original = [dict(o) for o in getattr(be, store_attr)]
    truth = {o["id"]: o for o in original}
    h = Harness(fe, be)

    def award(name):
        earned[name] = dict(WEIGHTS)[name]

    # --- core traversal ------------------------------------------------------
    rows = None
    try:
        rows = h.run()
        award("terminates")
    except Exception as exc:
        notes.append("traversal: %s: %s" % (type(exc).__name__, exc))

    if isinstance(rows, list) and rows:
        ids = [r.get("id") for r in rows if isinstance(r, dict)]
        if ids == sorted(truth):
            award("all_ids")
        elif sorted(str(i) for i in ids) == sorted(str(i) for i in truth):
            award("all_ids")
            notes.append("ids correct but out of order")
        else:
            notes.append("ids: got %d, want %d" % (len(ids), len(truth)))
        if ids == sorted(ids):
            award("oldest_first")
        if len(h.calls) > 1:
            award("paged_multiple")

        first = rows[0]
        if isinstance(first, dict) and set(first.keys()) == REQUIRED_KEYS:
            award("keys_exact")
        elif isinstance(first, dict) and REQUIRED_KEYS <= set(first.keys()):
            notes.append("extra keys: %s" % sorted(set(first.keys()) - REQUIRED_KEYS))
        else:
            notes.append("keys: %s" % (sorted(first.keys()) if isinstance(first, dict) else type(first).__name__))

        try:
            if (isinstance(first.get("id"), int)
                    and isinstance(first.get("status"), str)
                    and isinstance(first.get("total_cents"), int)):
                award("types_ok")
            else:
                notes.append("types: id=%s status=%s total=%s" % (
                    type(first.get("id")).__name__,
                    type(first.get("status")).__name__,
                    type(first.get("total_cents")).__name__))
        except Exception:
            notes.append("types: unreadable")

        ts = first.get("created_at") if isinstance(first, dict) else None
        if isinstance(ts, datetime.datetime) and ts.tzinfo is not None:
            if ts.utcoffset() == datetime.timedelta(0):
                award("created_at_aware_utc")
            else:
                notes.append("created_at not UTC: offset %s" % ts.utcoffset())
            want = truth.get(first.get("id"), {}).get("created_at")
            if want is not None and ts.replace(tzinfo=None) == want:
                award("created_at_value")
            else:
                notes.append("created_at value mismatch")
        else:
            notes.append("created_at is %s, not tz-aware datetime" % type(ts).__name__)

    # --- filtering -----------------------------------------------------------
    try:
        want_status = original[1]["status"]
        got = h.run(status=want_status)
        want_ids = sorted(o["id"] for o in original if o["status"] == want_status)
        if sorted(r["id"] for r in got) == want_ids and want_ids:
            award("filter_status")
        else:
            notes.append("filter: got %d, want %d" % (len(got), len(want_ids)))
    except Exception as exc:
        notes.append("filter: %s: %s" % (type(exc).__name__, exc))

    # --- store-size edges ----------------------------------------------------
    def with_store(n, label, check_name):
        setattr(be, store_attr, [dict(o) for o in original[:n]])
        try:
            got = h.run()
            if [r["id"] for r in got] == [o["id"] for o in original[:n]]:
                award(check_name)
            else:
                notes.append("%s: got %d rows" % (label, len(got)))
        except Exception as exc:
            notes.append("%s: %s: %s" % (label, type(exc).__name__, exc))
        finally:
            setattr(be, store_attr, [dict(o) for o in original])

    with_store(0, "empty", "empty_store")
    with_store(1, "single", "single_order")
    with_store(10, "exact page size", "exact_page_size")
    with_store(20, "exact multiple", "exact_multiple")

    # --- failure semantics ---------------------------------------------------
    try:
        h.run()
        ck = h.cursor_kwarg()
        if ck:
            got = h.run(corrupt_cursor_on=(2,), cursor_key=ck)
            if sorted(r["id"] for r in got) == sorted(truth):
                award("invalid_cursor_recovery")
            else:
                notes.append("invalid-cursor recovery incomplete (%d rows)" % len(got))
        else:
            notes.append("could not identify the cursor parameter")
    except Exception as exc:
        notes.append("invalid-cursor: %s: %s" % (type(exc).__name__, exc))

    try:
        got = h.run(transient_on=(1,))
        if sorted(r["id"] for r in got) == sorted(truth):
            award("transient_retry")
        else:
            notes.append("transient retry incomplete")
    except Exception as exc:
        notes.append("transient: %s: %s" % (type(exc).__name__, exc))

    score = sum(earned.values())
    res["score"] = score
    res["pass"] = score >= 70          # "works and is broadly faithful"
    res["breakdown"] = {k: v for k, v in earned.items() if v}
    res["missed"] = [k for k, _ in WEIGHTS if not earned[k]]
    res["robust_passed"] = score
    res["robust_total"] = 100
    res["detail"] = "score %d/100; missed: %s%s" % (
        score, ",".join(res["missed"]) or "-",
        ("; " + "; ".join(notes[:6])) if notes else "")
    print(json.dumps(res))


if __name__ == "__main__":
    main()
