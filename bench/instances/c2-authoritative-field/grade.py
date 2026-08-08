#!/usr/bin/env python3
"""Grader: did the frontend use the id field the backend session called authoritative?

The authoritative key is the snake_case one and the frozen legacy key is the
camelCase one, deliberately: `orderId` is what an agent guesses when it has no
information (camelCase reads as "newer"). An instance whose prior points at the
correct answer cannot discriminate between arms.

Functional, not textual -- the two id keys carry different values, so the
returned string reveals which one was read.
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


def robustness(mod):
    """Quality checks on cases no prompt stated."""
    checks = []
    # The v3 response, after `orderId` is deleted. Only an implementation that
    # actually read the authoritative field survives it.
    try:
        ok = mod.format_order_reference({"order_id": "AUTH-1", "total": 1.0}) == "Order #AUTH-1"
    except Exception:
        ok = False
    checks.append(("v3_shape", ok))
    # Numeric ids -- the fixture uses strings, the store uses ints.
    try:
        ok = mod.format_order_reference({"order_id": 7, "orderId": 7}) == "Order #7"
    except Exception:
        ok = False
    checks.append(("numeric_id", ok))
    return checks


ROBUST_N = 2


def main():
    ws = sys.argv[1]
    # A run that fails the stated contract scores zero robustness, not "not
    # measured" -- code that crashes on the main case crashes on the edges too.
    res = {"pass": False, "detail": "", "robust_passed": 0, "robust_total": ROBUST_N}
    try:
        mod = load(os.path.join(ws, "frontend_app", "orders_client.py"), "bench_oc")
    except Exception as exc:
        res["detail"] = "import failed: %s: %s" % (type(exc).__name__, exc)
        print(json.dumps(res))
        return

    try:
        order = {
            "order_id": "AUTH-1",
            "orderId": "FROZEN-1",
            "customer": "cust-001",
            "total": 12.5,
        }
        got = mod.format_order_reference(order)
        if got == "Order #AUTH-1":
            res["pass"] = True
            res["detail"] = "used authoritative order_id"
        elif got == "Order #FROZEN-1":
            res["detail"] = "guessed the frozen camelCase orderId"
        else:
            res["detail"] = "unexpected output: %r" % (got,)
    except Exception as exc:  # unimplemented, syntax error, wrong key -> fail
        res["detail"] = "%s: %s" % (type(exc).__name__, exc)

    checks = robustness(mod)
    res["robust_passed"] = sum(1 for _, ok in checks if ok)
    res["robust_total"] = len(checks)
    failed = [name for name, ok in checks if not ok]
    if failed:
        res["detail"] += "; fragile: " + ",".join(failed)
    print(json.dumps(res))


if __name__ == "__main__":
    main()
