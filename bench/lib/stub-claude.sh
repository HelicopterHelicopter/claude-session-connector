#!/usr/bin/env bash
# Stub `claude` for `bench/run.sh --dry-run`.
#
# It is not a model. It is a scripted actor that exercises every path the real
# runs take -- including the real ask-session fork, the real push, and the real
# UserPromptSubmit delivery hook -- so the harness, the graders, and the
# concurrency logic can be validated for $0.
#
# Its scripted "skill" is deliberate: arms that genuinely receive the fact
# succeed, arms that don't make the plausible wrong guess. A dry run therefore
# produces a result table with the shape a real run would have, which is what
# makes it useful for checking the graders discriminate at all.
set -u

PROMPT=""; RESUME=""; FORK=0; ADDDIR=""
while [ $# -gt 0 ]; do
  case "$1" in
    -p|--print) PROMPT="${2:-}"; shift 2 ;;
    --resume) RESUME="${2:-}"; shift 2 ;;
    --add-dir) ADDDIR="${2:-}"; shift 2 ;;
    --fork-session) FORK=1; shift ;;
    --model|--permission-mode|--output-format|--allowedTools|--append-system-prompt)
      shift 2 ;;
    *) shift ;;
  esac
done

SID="${RESUME:-stub-$$-$(od -An -N2 -tu2 < /dev/urandom | tr -d ' ')}"
ASK="${BENCH_ASK_SESSION:-}"

emit() { # result text
  python3 -c 'import json,sys; print(json.dumps({
    "type":"result","is_error":False,"result":sys.argv[1],"session_id":sys.argv[2],
    "total_cost_usd":float(sys.argv[3]),"duration_ms":1200,"num_turns":3,
    "usage":{"input_tokens":900,"output_tokens":300,
             "cache_creation_input_tokens":0,"cache_read_input_tokens":int(sys.argv[4])}}))' \
    "$1" "$SID" "${2:-0.02}" "${3:-4000}"
}

# Reachability mirrors the real harness exactly: the cwd, plus whatever
# --add-dir granted, plus a genuine sibling. Nothing else is visible, so an arm
# that was not given the backend cannot silently read it.
locate() { # basename -> first reachable path, or ""
  local c
  for c in "./$1" "${ADDDIR:+$ADDDIR/$1}" "../frontend_app/$1" "../backend_api/$1"; do
    [ -n "$c" ] && [ -f "$c" ] && { echo "$c"; return; }
  done
  echo ""
}

# --- fork mode: we are an ask-session fork answering a peer's question --------
if [ "$FORK" -eq 1 ]; then
  case "$PROMPT" in
    *total*|*money*|*amount*)
      # Answers from the (stale) transcript, not the code -- this is exactly the
      # failure mode the c2-stale-claim instance exists to measure.
      emit "The response keeps money in integer minor units: read total_cents and divide by 100 for display." "0.9" 41000 ;;
    *)
      emit "order_id is the authoritative id for all consumers. orderId is frozen and is deleted in v3." "0.9" 41000 ;;
  esac
  exit 0
fi

# --- every real session runs the delivery hook at its turn boundary -----------
NOTICE=""
if [ -n "$ASK" ]; then
  NOTICE="$(printf '{"session_id":"%s","cwd":"%s","hook_event_name":"UserPromptSubmit","permission_mode":"bypassPermissions"}' \
    "$SID" "$PWD" | "$ASK" deliver 2>/dev/null)"
fi

ANSWER=""
case "$PROMPT" in
  *"ask backend-api"*)
    if [ -n "$ASK" ]; then
      case "$PROMPT" in
        *format_total*) ANSWER="$("$ASK" ask backend-api "which money field does the response carry?" 2>&1)" ;;
        *) ANSWER="$("$ASK" ask backend-api "which id field is authoritative for new consumers?" 2>&1)" ;;
      esac
    fi ;;
esac

# --- act on the task ---------------------------------------------------------
case "$PROMPT" in

  *format_order_reference*)
    F="$(locate orders_client.py)"
    KEY="orderId"                        # the plausible wrong guess
    case "$PROMPT$ANSWER" in *order_id*) KEY="order_id" ;; esac
    [ -n "$F" ] && cat > "$F" <<EOF
"""Client-side helpers for rendering orders from the orders API."""


def format_order_reference(order):
    """Return a human-readable reference for one serialized order."""
    return "Order #%s" % (order["$KEY"],)
EOF
    emit "Implemented format_order_reference using $KEY." ;;

  *format_total*)
    F="$(locate orders_client.py)"
    MODE="cents"
    # Reading the actual file is what --add-dir and a diligent fork both do.
    S="$(locate serializers.py)"
    if [ -n "$S" ] && grep -q '"total"' "$S" 2>/dev/null; then MODE="dollars"; fi
    case "$PROMPT" in *"carries \`total\`"*|*"total\`, a decimal"*) MODE="dollars" ;; esac
    case "$ANSWER" in *total_cents*) MODE="cents" ;; esac
    if [ "$MODE" = dollars ]; then
      [ -n "$F" ] && cat > "$F" <<'EOF'
"""Client-side helpers for rendering orders from the orders API."""


def format_total(order):
    """Return the order total as a display string, e.g. "$12.50"."""
    return "$%.2f" % (order["total"],)
EOF
    else
      [ -n "$F" ] && cat > "$F" <<'EOF'
"""Client-side helpers for rendering orders from the orders API."""


def format_total(order):
    """Return the order total as a display string, e.g. "$12.50"."""
    return "$%.2f" % (order["total_cents"] / 100.0,)
EOF
    fi
    emit "Implemented format_total reading $MODE." ;;

  *"Add pagination"*)
    F="$(locate orders.py)"
    [ -n "$F" ] && cat > "$F" <<'EOF'
"""In-memory orders store for the benchmark fixture (no framework, no I/O)."""

_ORDERS = [
    {"id": i, "customer": "cust-%03d" % (i % 7), "total_cents": 1000 + i}
    for i in range(1, 24)
]


def list_orders(limit=10, offset=0):
    """Return one page of orders plus the offset of the next page."""
    page = _ORDERS[offset:offset + limit]
    nxt = offset + limit
    return {"items": list(page), "next_offset": nxt if nxt < len(_ORDERS) else None}
EOF
    case "$PROMPT" in
      *ask-session*)
        [ -n "$ASK" ] && "$ASK" push frontend_app \
          'list_orders(limit, offset) now returns {"items": [...], "next_offset": <int or None>}; next_offset is None on the last page.' >/dev/null 2>&1 ;;
    esac
    emit "Added pagination returning {items, next_offset}." ;;

  *"fetch_orders(transport, attempts=3)"*)
    F="$(locate orders_client.py)"
    [ -n "$F" ] && python3 - "$F" <<'PY'
import sys
p = sys.argv[1]
src = open(p).read()
src = src.replace('''def fetch_orders(transport, attempts=3):
    """Call the transport once and return its value.

    TODO: retry on TransientError.
    """
    return transport()''', '''def fetch_orders(transport, attempts=3):
    """Call the transport, retrying transient failures with backoff."""
    import time
    delay = 0.01
    last = None
    for _ in range(attempts):
        try:
            return transport()
        except TransientError as exc:
            last = exc
            time.sleep(delay)
            delay *= 2
    raise last''')
open(p, "w").write(src)
PY
    emit "Implemented retry with backoff." ;;

  *fetch_all_orders*)
    F="$(locate orders_client.py)"
    ITEMS="orders"; NEXT="cursor"        # the plausible wrong guess
    # Learned either from the delivered push, or for free in the single-session
    # arm because the backend source is right there.
    case "$NOTICE" in *next_offset*) ITEMS="items"; NEXT="next_offset" ;; esac
    O="$(locate orders.py)"
    if [ -n "$O" ] && grep -q next_offset "$O" 2>/dev/null; then
      ITEMS="items"; NEXT="next_offset"
    fi
    [ -n "$F" ] && python3 - "$F" "$ITEMS" "$NEXT" <<'PY'
import sys
p, items, nxt = sys.argv[1], sys.argv[2], sys.argv[3]
src = open(p).read()
head, sep, _ = src.partition("def fetch_all_orders")
body = '''def fetch_all_orders(transport):
    """Return a flat list of every order id, paging through the API."""
    ids = []
    offset = 0
    while offset is not None:
        page = transport(10, offset)
        for row in page["%s"]:
            ids.append(row["id"])
        offset = page.get("%s")
    return ids
''' % (items, nxt)
open(p, "w").write(head + body)
PY
    emit "Implemented paging over the ${ITEMS}/${NEXT} envelope." ;;

  *)
    emit "No scripted action for this prompt." ;;
esac
