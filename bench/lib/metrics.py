#!/usr/bin/env python3
"""Metric extraction and aggregation for the ask-session benchmark.

Ops:
  extract <claude-json-file> [k=v ...]   -> one normalized JSON record on stdout
  report  <results.jsonl>                -> grouped text table on stdout

Kept stdlib-only and dependency-free, like the rest of this repo.
"""

import json
import math
import os
import random
import sys

# --- extraction --------------------------------------------------------------


def load_result(path):
    """Parse `claude -p --output-format json` output.

    Tolerates leading noise (warnings, progress lines) by falling back to the
    last line that parses as a JSON object. Returns None if nothing parses --
    the caller records that as a harness-level failure rather than a $0 run.
    """
    try:
        with open(path) as fh:
            raw = fh.read()
    except OSError:
        return None
    raw = raw.strip()
    if not raw:
        return None
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else None
    except ValueError:
        pass
    for line in reversed(raw.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def op_extract(argv):
    path = argv[0]
    rec = {}
    for kv in argv[1:]:
        k, _, v = kv.partition("=")
        # numeric-looking extras become numbers so the report can average them
        try:
            rec[k] = int(v)
        except ValueError:
            try:
                rec[k] = float(v)
            except ValueError:
                rec[k] = v

    obj = load_result(path)
    if obj is None:
        rec["parsed"] = False
        rec["is_error"] = True
        rec["cost_usd"] = 0.0
        print(json.dumps(rec))
        return 0

    usage = obj.get("usage") or {}
    rec["parsed"] = True
    rec["is_error"] = bool(obj.get("is_error"))
    rec["cost_usd"] = float(obj.get("total_cost_usd") or 0.0)
    rec["api_ms"] = int(obj.get("duration_ms") or 0)
    rec["turns"] = int(obj.get("num_turns") or 0)
    rec["session_id"] = obj.get("session_id") or ""
    rec["in_tok"] = int(usage.get("input_tokens") or 0)
    rec["out_tok"] = int(usage.get("output_tokens") or 0)
    rec["cache_write_tok"] = int(usage.get("cache_creation_input_tokens") or 0)
    rec["cache_read_tok"] = int(usage.get("cache_read_input_tokens") or 0)
    # Resident context proxy: everything the model had to be shown this turn,
    # cached or not. This is the number --add-dir inflates and `ask` does not.
    rec["context_tok"] = rec["in_tok"] + rec["cache_write_tok"] + rec["cache_read_tok"]
    text = obj.get("result")
    rec["result_head"] = (text or "")[:280].replace("\n", " ")
    print(json.dumps(rec))
    return 0


# --- aggregation -------------------------------------------------------------


def mean(xs):
    return sum(xs) / len(xs) if xs else 0.0


def boot_ci(xs, reps=2000, lo=2.5, hi=97.5):
    """Percentile bootstrap CI of the mean. Seeded, so reports are stable."""
    if len(xs) < 2:
        return (mean(xs), mean(xs))
    rng = random.Random(0xC0FFEE)
    n = len(xs)
    means = []
    for _ in range(reps):
        means.append(mean([xs[rng.randrange(n)] for _ in range(n)]))
    means.sort()

    def pct(p):
        idx = min(len(means) - 1, max(0, int(round(p / 100.0 * (len(means) - 1)))))
        return means[idx]

    return (pct(lo), pct(hi))


def wilson(k, n):
    """Wilson 95% interval for a pass rate -- honest with n as small as 3."""
    if n == 0:
        return (0.0, 0.0)
    z = 1.96
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    m = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (max(0.0, (c - m) / d), min(1.0, (c + m) / d))


def op_report(argv):
    path = argv[0]
    rows = []
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    pass
    if not rows:
        print("no results")
        return 1

    groups = {}
    order = []
    for r in rows:
        key = (r.get("comparison", "?"), r.get("instance", "?"), r.get("arm", "?"))
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(r)

    hdr = "%-4s %-22s %-14s %3s  %-16s %-6s %-18s %-7s %-8s %-5s" % (
        "cmp", "instance", "arm", "n", "pass@1 [95% CI]", "robust",
        "cost $ [95% CI]", "wall s", "ctx tok", "diff",
    )
    print(hdr)
    print("-" * len(hdr))
    for key in order:
        cmp_, inst, arm = key
        rs = groups[key]
        n = len(rs)
        k = sum(1 for r in rs if r.get("pass"))
        plo, phi = wilson(k, n)
        costs = [float(r.get("cost_usd") or 0) for r in rs]
        clo, chi = boot_ci(costs)
        walls = [float(r.get("wall_ms") or 0) / 1000.0 for r in rs]
        ctx = [float(r.get("context_tok") or 0) for r in rs]
        diffs = [float(r.get("diff_lines") or 0) for r in rs]
        # Robustness: share of the hidden edge cases each run survived. Scored
        # apart from pass@1 -- code can satisfy the stated contract and still be
        # fragile everywhere the contract was silent.
        rob = [float(r["robust_passed"]) / r["robust_total"]
               for r in rs if r.get("robust_total")]
        rob_s = "%5.0f%%" % (100.0 * mean(rob)) if rob else "    --"
        print("%-4s %-22s %-14s %3d  %5.0f%% [%3.0f-%3.0f%%] %s  %6.3f [%.3f-%.3f]  %6.1f  %8.0f  %4.0f" % (
            cmp_, inst[:22], arm, n,
            100.0 * k / n, 100 * plo, 100 * phi,
            rob_s,
            mean(costs), clo, chi,
            mean(walls),
            mean(ctx),
            mean(diffs),
        ))

    errs = [r for r in rows if r.get("is_error") or not r.get("parsed", True)]
    if errs:
        print("\n%d run(s) errored or produced unparseable output:" % len(errs))
        for r in errs[:10]:
            print("  %s/%s/%s rep%s: %s" % (
                r.get("comparison"), r.get("instance"), r.get("arm"),
                r.get("rep"), (r.get("result_head") or "")[:120]))

    seed_cost = 0.0
    seed_path = os.path.join(os.path.dirname(os.path.abspath(path)), "seed-costs.jsonl")
    if os.path.exists(seed_path):
        with open(seed_path) as fh:
            for line in fh:
                try:
                    seed_cost += float(json.loads(line).get("cost_usd") or 0)
                except ValueError:
                    pass
        print("\nOne-time seeding cost (amortized across all reps, not charged to any arm): $%.2f" % seed_cost)
    print("Total measured spend: $%.2f" % (sum(float(r.get("cost_usd") or 0) for r in rows) + seed_cost))
    return 0


def op_combine(argv):
    """combine <k=v>... -- <result.json>...

    One record summing cost, tokens and turns across every turn an arm took.
    Arms take different numbers of turns; only the sum is comparable.
    """
    if "--" not in argv:
        sys.stderr.write("combine: expected `--` separating extras from files\n")
        return 2
    split = argv.index("--")
    extras, files = argv[:split], argv[split + 1:]

    rec = {}
    for kv in extras:
        k, _, v = kv.partition("=")
        try:
            rec[k] = int(v)
        except ValueError:
            try:
                rec[k] = float(v)
            except ValueError:
                rec[k] = v

    sums = {"cost_usd": 0.0, "api_ms": 0, "turns": 0, "in_tok": 0, "out_tok": 0,
            "cache_write_tok": 0, "cache_read_tok": 0, "context_tok": 0}
    parsed_all, any_error, heads = True, False, []
    for path in files:
        obj = load_result(path)
        if obj is None:
            parsed_all = False
            any_error = True
            continue
        usage = obj.get("usage") or {}
        sums["cost_usd"] += float(obj.get("total_cost_usd") or 0.0)
        sums["api_ms"] += int(obj.get("duration_ms") or 0)
        sums["turns"] += int(obj.get("num_turns") or 0)
        sums["in_tok"] += int(usage.get("input_tokens") or 0)
        sums["out_tok"] += int(usage.get("output_tokens") or 0)
        sums["cache_write_tok"] += int(usage.get("cache_creation_input_tokens") or 0)
        sums["cache_read_tok"] += int(usage.get("cache_read_input_tokens") or 0)
        any_error = any_error or bool(obj.get("is_error"))
        if obj.get("result"):
            heads.append(obj["result"][:120].replace("\n", " "))
    sums["context_tok"] = sums["in_tok"] + sums["cache_write_tok"] + sums["cache_read_tok"]

    rec.update(sums)
    rec["parsed"] = parsed_all
    rec["is_error"] = any_error
    rec["turn_count"] = len(files)
    rec["result_head"] = " | ".join(heads)[:280]
    print(json.dumps(rec))
    return 0


OPS = {"extract": op_extract, "report": op_report, "combine": op_combine}


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in OPS:
        sys.stderr.write("usage: metrics.py {%s} ...\n" % "|".join(sorted(OPS)))
        return 2
    return OPS[sys.argv[1]](sys.argv[2:])


if __name__ == "__main__":
    sys.exit(main())
