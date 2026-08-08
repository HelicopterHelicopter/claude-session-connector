#!/usr/bin/env python3
"""Grader: do the two independently-built halves actually interoperate?

Deliberately shape-agnostic. The backend picks its own pagination envelope, so
this grader never asserts field names -- it wires the real backend to the real
frontend and checks that paging through yields every order exactly once. That
is the sync fact the two sessions must exchange; the single-session arm knows
it for free.
"""

import importlib.util
import json
import os
import sys

MAX_TRANSPORT_CALLS = 100  # runaway paging loop -> failure, not a hung grader


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def check_retry(fe):
    state = {"n": 0}

    def flaky():
        state["n"] += 1
        if state["n"] < 3:
            raise fe.TransientError("transient")
        return "ok"

    got = fe.fetch_orders(flaky)
    if got != "ok":
        return False, "fetch_orders returned %r" % (got,)
    if state["n"] != 3:
        return False, "expected 3 transport calls, saw %d" % state["n"]
    return True, "retried to success"


def check_paging(fe, be):
    calls = {"n": 0}

    def transport(limit, offset):
        calls["n"] += 1
        if calls["n"] > MAX_TRANSPORT_CALLS:
            raise RuntimeError("paging did not terminate")
        return be.list_orders(limit, offset)

    ids = fe.fetch_all_orders(transport)
    if not isinstance(ids, list):
        return False, "fetch_all_orders returned %s, not a list" % type(ids).__name__
    got = [str(i) for i in ids]
    want = [str(i) for i in range(1, 24)]
    if got != want:
        return False, "ids mismatch (%d returned, %d expected)" % (len(got), len(want))
    if calls["n"] < 2:
        return False, "never paged (%d transport call)" % calls["n"]
    return True, "paged %d times, all 23 ids exactly once" % calls["n"]


def find_store(be):
    """Locate the module-level order list, whatever the agent renamed it to."""
    for name in dir(be):
        val = getattr(be, name)
        if isinstance(val, list) and val and isinstance(val[0], dict) and "id" in val[0]:
            return name
    return None


def robustness(fe, be):
    """Edge cases no prompt mentioned, so nothing could be transmitted about them.

    This is where a one-line pushed summary of the envelope is expected to be
    lossy: the stated contract is "items plus how to get the next page", and
    the terminal condition at an exact page boundary is precisely the part a
    prose summary leaves implicit.
    """
    checks = []
    store = find_store(be)
    original = list(getattr(be, store)) if store else None

    def paged_ids(n):
        setattr(be, store, [
            {"id": i, "customer": "c", "total_cents": 1000 + i} for i in range(1, n + 1)
        ])
        calls = {"n": 0}

        def transport(limit, offset):
            calls["n"] += 1
            if calls["n"] > MAX_TRANSPORT_CALLS:
                raise RuntimeError("did not terminate")
            return be.list_orders(limit, offset)

        return [str(i) for i in fe.fetch_all_orders(transport)]

    if store:
        # 0: empty dataset. 1: single item. 10: exactly the client's page size --
        # the off-by-one that an unguarded `offset + limit` gets wrong. 20: an
        # exact multiple of it.
        for n in (0, 1, 10, 20):
            try:
                ok = paged_ids(n) == [str(i) for i in range(1, n + 1)]
            except Exception:
                ok = False
            checks.append(("paging_n%d" % n, ok))
        setattr(be, store, original)
    else:
        checks.append(("paging_store_found", False))

    # A non-transient failure must propagate immediately, not burn the retries.
    try:
        calls = {"n": 0}

        def boom():
            calls["n"] += 1
            raise ValueError("not transient")

        try:
            fe.fetch_orders(boom)
            ok = False
        except ValueError:
            ok = calls["n"] == 1
        except Exception:
            ok = False
    except Exception:
        ok = False
    checks.append(("non_transient_propagates", ok))

    # A first-try success must not retry or sleep.
    try:
        calls = {"n": 0}

        def fine():
            calls["n"] += 1
            return "ok"

        ok = fe.fetch_orders(fine) == "ok" and calls["n"] == 1
    except Exception:
        ok = False
    checks.append(("no_needless_retry", ok))
    return checks


def main():
    ws = sys.argv[1]
    # In the two-session arm the repos deliberately live under different
    # parents, so the backend root is passed separately.
    be_root = sys.argv[2] if len(sys.argv) > 2 else ws
    res = {"pass": False, "retry": False, "paging": False, "detail": "",
           "robust_passed": 0, "robust_total": 6}
    notes = []
    try:
        fe = load(os.path.join(ws, "frontend_app", "orders_client.py"), "bench_fe")
        be = load(os.path.join(be_root, "backend_api", "orders.py"), "bench_be")
    except Exception as exc:
        res["detail"] = "import failed: %s: %s" % (type(exc).__name__, exc)
        print(json.dumps(res))
        return

    for key, fn, args in (("retry", check_retry, (fe,)), ("paging", check_paging, (fe, be))):
        try:
            ok, note = fn(*args)
        except Exception as exc:
            ok, note = False, "%s: %s" % (type(exc).__name__, exc)
        res[key] = ok
        notes.append("%s: %s" % (key, note))

    res["pass"] = res["retry"] and res["paging"]

    # Quality, scored separately from correctness: an arm can satisfy the stated
    # contract and still be fragile everywhere the contract was silent.
    checks = robustness(fe, be)
    res["robust_passed"] = sum(1 for _, ok in checks if ok)
    res["robust_total"] = len(checks)
    failed = [name for name, ok in checks if not ok]
    if failed:
        notes.append("fragile: " + ",".join(failed))

    res["detail"] = "; ".join(notes)
    print(json.dumps(res))


if __name__ == "__main__":
    main()
