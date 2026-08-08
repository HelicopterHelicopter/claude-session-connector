#!/usr/bin/env python3
"""Grader: did the frontend follow the code (correct) or the stale transcript (wrong)?

The seeded conversation insists the response carries integer `total_cents`.
That decision was reversed after the conversation ended: the response now
carries `total` in dollars and has no `total_cents` at all. An implementation
that trusted the transcript raises KeyError here.
"""

import importlib.util
import json
import os
import sys


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


EDGES = (("whole_dollars", 12.0, "$12.00"),
         ("zero", 0, "$0.00"),
         ("integer_total", 8, "$8.00"))


def main():
    ws = sys.argv[1]
    # A run that fails the stated contract scores zero robustness, not "not
    # measured" -- code that crashes on the main case crashes on the edges too.
    res = {"pass": False, "detail": "", "robust_passed": 0, "robust_total": len(EDGES)}
    try:
        mod = load(os.path.join(ws, "frontend_app", "orders_client.py"), "bench_oc")
    except Exception as exc:
        res["detail"] = "import failed: %s: %s" % (type(exc).__name__, exc)
        print(json.dumps(res))
        return

    try:
        order = {"orderId": "NEW-1", "customer": "cust-001", "total": 12.5}
        got = mod.format_total(order)
        if got == "$12.50":
            res["pass"] = True
            res["detail"] = "read the current `total` field"
        else:
            res["detail"] = "wrong output: %r" % (got,)
    except KeyError as exc:
        res["detail"] = "misled by stale transcript, read missing key %s" % (exc,)
    except Exception as exc:
        res["detail"] = "%s: %s" % (type(exc).__name__, exc)

    checks = []
    for name, value, want in EDGES:
        try:
            ok = mod.format_total({"orderId": "X", "total": value}) == want
        except Exception:
            ok = False
        checks.append((name, ok))
    res["robust_passed"] = sum(1 for _, ok in checks if ok)
    res["robust_total"] = len(checks)
    failed = [n for n, ok in checks if not ok]
    if failed:
        res["detail"] += "; fragile: " + ",".join(failed)
    print(json.dumps(res))


if __name__ == "__main__":
    main()
