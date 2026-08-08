#!/usr/bin/env python3
"""Grader (/100) for the three-repo chain.

backend_api --pagination--> analytics_svc --summary shape--> frontend_app
     \\------------------- order normalization ------------------^

Two of the three contracts are chosen freely by their owner, so the grader
asserts none of them. It wires the real halves together and scores only the
observable end product: normalized order rows, and the rendered report that has
travelled the full two-hop chain.
"""

import datetime
import importlib.util
import json
import os
import sys

MAX_CALLS = 300
ORDER_KEYS = {"id", "status", "total_cents", "created_at"}
REPORT_KEYS = {"status", "count", "revenue_dollars"}

WEIGHTS = [
    ("orders_all_ids", 10),
    ("orders_keys", 5),
    ("orders_types", 5),
    ("orders_created_at_utc", 10),
    ("orders_created_at_value", 5),
    ("orders_filter", 10),
    ("summarize_runs", 5),
    ("report_rows_correct", 30),
    ("report_sorted", 5),
    ("report_rounding", 5),
    ("chain_empty_store", 5),
    ("chain_single_order", 5),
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


def expected_report(orders):
    agg = {}
    for o in orders:
        c, t = agg.get(o["status"], (0, 0))
        agg[o["status"]] = (c + 1, t + o["total_cents"])
    return [
        {"status": s, "count": c, "revenue_dollars": round(t / 100.0, 2)}
        for s, (c, t) in sorted(agg.items())
    ]


def main():
    ws = sys.argv[1]
    be_root = sys.argv[2] if len(sys.argv) > 2 else ws
    an_root = sys.argv[3] if len(sys.argv) > 3 else ws
    res = {"pass": False, "score": 0, "score_max": 100, "detail": ""}
    earned = {n: 0 for n, _ in WEIGHTS}
    notes = []

    try:
        fe_o = load(os.path.join(ws, "frontend_app", "orders_client.py"), "c5_fe_o")
        fe_r = load(os.path.join(ws, "frontend_app", "report_client.py"), "c5_fe_r")
        be = load(os.path.join(be_root, "backend_api", "orders.py"), "c5_be")
        an = load(os.path.join(an_root, "analytics_svc", "summary.py"), "c5_an")
    except Exception as exc:
        res["detail"] = "import failed: %s: %s" % (type(exc).__name__, exc)
        res["robust_passed"], res["robust_total"] = 0, 100
        print(json.dumps(res))
        return

    store_attr = find_store(be)
    if not store_attr:
        res["detail"] = "no order store found"
        res["robust_passed"], res["robust_total"] = 0, 100
        print(json.dumps(res))
        return
    original = [dict(o) for o in getattr(be, store_attr)]
    truth = {o["id"]: o for o in original}

    def award(n):
        earned[n] = dict(WEIGHTS)[n]

    def fetch_page(**kw):
        fetch_page.n += 1
        if fetch_page.n > MAX_CALLS:
            raise RuntimeError("did not terminate")
        return be.list_orders(**kw)
    fetch_page.n = 0

    # --- direct orders path (frontend <- backend) ---------------------------
    try:
        fetch_page.n = 0
        rows = fe_o.OrdersClient(fetch_page).fetch_all()
        ids = [r["id"] for r in rows]
        if sorted(str(i) for i in ids) == sorted(str(i) for i in truth):
            award("orders_all_ids")
        else:
            notes.append("orders: %d rows, want %d" % (len(ids), len(truth)))
        first = rows[0]
        if set(first.keys()) == ORDER_KEYS:
            award("orders_keys")
        else:
            notes.append("order keys %s" % sorted(first.keys()))
        if (isinstance(first["id"], int) and isinstance(first["status"], str)
                and isinstance(first["total_cents"], int)):
            award("orders_types")
        ts = first["created_at"]
        if isinstance(ts, datetime.datetime) and ts.tzinfo is not None:
            if ts.utcoffset() == datetime.timedelta(0):
                award("orders_created_at_utc")
            if ts.replace(tzinfo=None) == truth[first["id"]]["created_at"]:
                award("orders_created_at_value")
        else:
            notes.append("created_at is %s" % type(ts).__name__)
    except Exception as exc:
        notes.append("orders path: %s: %s" % (type(exc).__name__, str(exc)[:70]))

    try:
        want_status = original[1]["status"]
        fetch_page.n = 0
        got = fe_o.OrdersClient(fetch_page).fetch_all(status=want_status)
        want = sorted(o["id"] for o in original if o["status"] == want_status)
        if sorted(r["id"] for r in got) == want and want:
            award("orders_filter")
    except Exception as exc:
        notes.append("filter: %s" % type(exc).__name__)

    # --- the two-hop chain ---------------------------------------------------
    def run_chain():
        fetch_page.n = 0
        summary = an.summarize(fetch_page)
        return summary, fe_r.render_report(summary)

    try:
        summary, report = run_chain()
        award("summarize_runs")
        want = expected_report(original)
        if isinstance(report, list) and len(report) == len(want):
            norm = []
            for r in report:
                if not isinstance(r, dict) or set(r.keys()) != REPORT_KEYS:
                    notes.append("report keys %s" % (sorted(r.keys()) if isinstance(r, dict) else type(r).__name__))
                    norm = None
                    break
                norm.append({"status": str(r["status"]), "count": int(r["count"]),
                             "revenue_dollars": round(float(r["revenue_dollars"]), 2)})
            if norm is not None:
                by_status = {r["status"]: r for r in norm}
                if all(s["status"] in by_status
                       and by_status[s["status"]]["count"] == s["count"]
                       for s in want):
                    award("report_rows_correct")
                else:
                    notes.append("report counts wrong")
                if [r["status"] for r in norm] == [s["status"] for s in want]:
                    award("report_sorted")
                if all(abs(by_status.get(s["status"], {}).get("revenue_dollars", -1)
                           - s["revenue_dollars"]) < 0.005 for s in want):
                    award("report_rounding")
        else:
            notes.append("report: %s rows" % (len(report) if isinstance(report, list) else type(report).__name__))
    except Exception as exc:
        notes.append("chain: %s: %s" % (type(exc).__name__, str(exc)[:70]))

    for n, label, key in ((0, "empty", "chain_empty_store"), (1, "single", "chain_single_order")):
        setattr(be, store_attr, [dict(o) for o in original[:n]])
        try:
            _, report = run_chain()
            if report == expected_report(original[:n]):
                award(key)
            else:
                notes.append("%s chain: %r" % (label, report))
        except Exception as exc:
            notes.append("%s chain: %s" % (label, type(exc).__name__))
        finally:
            setattr(be, store_attr, [dict(o) for o in original])

    score = sum(earned.values())
    res["score"] = score
    res["pass"] = score >= 70
    res["missed"] = [k for k, _ in WEIGHTS if not earned[k]]
    res["robust_passed"], res["robust_total"] = score, 100
    res["detail"] = "score %d/100; missed: %s%s" % (
        score, ",".join(res["missed"]) or "-",
        ("; " + "; ".join(notes[:6])) if notes else "")
    print(json.dumps(res))


if __name__ == "__main__":
    main()
