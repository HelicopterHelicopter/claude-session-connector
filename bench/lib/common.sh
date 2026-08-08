#!/usr/bin/env bash
# Shared helpers for bench/run.sh. Sourced, never executed directly.
# bash 3.2 compatible (macOS system bash) -- no associative arrays, no ${x,,}.

# --- tiny utilities ----------------------------------------------------------

now_ms() { python3 -c 'import time; print(int(time.time()*1000))'; }

json_field() { # file, dotted-key -> value on stdout ("" if absent/unparseable)
  python3 - "$1" "$2" <<'PY'
import json, sys
try:
    with open(sys.argv[1]) as fh:
        raw = fh.read().strip()
    obj = None
    try:
        obj = json.loads(raw)
    except ValueError:
        for line in reversed(raw.splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    obj = json.loads(line)
                    break
                except ValueError:
                    continue
    cur = obj
    for part in sys.argv[2].split("."):
        cur = cur[part]
    print(cur if cur is not None else "")
except Exception:
    print("")
PY
}

die() { printf 'bench: %s\n' "$*" >&2; exit 1; }
say() { printf '%s\n' "$*" >&2; }

# --- environment -------------------------------------------------------------

# ask-session's state -- links.json, inbox/, delivered/, log.jsonl, and the
# session registry -- is isolated under $CFG, so a run never touches the user's
# real links or inbox and `run.sh clean` is a complete reset.
#
# claude itself is NOT isolated: sign-in state lives in the config dir (a fresh
# one reports "Not logged in"), and transcripts must be written where forks can
# resume them. So the two are split: benchmark sessions run claude against the
# real config dir, while every ask-session invocation is routed through a
# per-workspace wrapper that sets CLAUDE_CONFIG_DIR=$CFG and hands forks back
# the real config via ASK_SESSION_CLAUDE_BIN.
#
# Delivery hooks are installed per workspace in .claude/settings.json rather
# than globally, so the user's ~/.claude/settings.json is never edited.
bench_env_setup() {
  mkdir -p "$CFG/sessions" "$CFG/session-connector" "$RESULTS" || die "cannot create $CFG"
  export BENCH_REAL_CLAUDE="$CLAUDE_BIN"
  if [ "$DRY" -eq 1 ]; then
    # No auth to preserve in a dry run, so the simple thing is correct.
    export CLAUDE_CONFIG_DIR="$CFG"
  fi
}

# Drops the wrapper an agent is told to invoke. Behaviourally the shipped
# script -- it only fixes up which state dir and which claude binary are used.
write_ask_wrapper() { # dir [nofetch] -> creates <dir>/ask-session.sh
  cat > "$1/ask-session.sh" <<EOF
#!/bin/sh
# Controlled variable for the A/B: when this workspace is the "no fetch" arm,
# the subcommand is refused exactly as it would be on a build without it.
if [ "\$1" = fetch ] && [ -n "${2:-}" ]; then
  echo "ask-session: unknown command 'fetch'" >&2
  exit 1
fi
# A sanctioned protocol call may reach the peer even though the agent itself
# cannot read the peer's directory (see lock_dir in bench/lib/common.sh).
if [ -n "\${BENCH_LOCKED_ROOT:-}" ]; then
  chmod -R u+rwX "\$BENCH_LOCKED_ROOT" 2>/dev/null
  env CLAUDE_CONFIG_DIR="$CFG" \\
      ASK_SESSION_CLAUDE_BIN="$BENCH_ROOT/lib/real-claude.sh" \\
      "$ASK_SESSION" "\$@"
  __rc=\$?
  chmod -R 000 "\$BENCH_LOCKED_ROOT" 2>/dev/null
  exit \$__rc
fi
exec env CLAUDE_CONFIG_DIR="$CFG" \\
         ASK_SESSION_CLAUDE_BIN="$BENCH_ROOT/lib/real-claude.sh" \\
         "$ASK_SESSION" "\$@"
EOF
  chmod +x "$1/ask-session.sh"
}

# Project-level delivery hook for one workspace. Verified to fire in headless
# `claude -p`, with additionalContext reaching the model.
write_hook_settings() { # dir
  mkdir -p "$1/.claude"
  cat > "$1/.claude/settings.json" <<EOF
{
  "hooks": {
    "UserPromptSubmit": [
      {"hooks": [{"type": "command", "command": "CLAUDE_CONFIG_DIR='$CFG' '$ASK_SESSION' deliver", "timeout": 20}]}
    ]
  }
}
EOF
}

# ask-session run by the harness itself (link, push) -- same isolation.
ask_session() {
  CLAUDE_CONFIG_DIR="$CFG" ASK_SESSION_CLAUDE_BIN="$BENCH_ROOT/lib/real-claude.sh" \
    "$ASK_SESSION" "$@"
}

# Registry entries make a seeded (non-live) session resolvable by `ask`/`push`.
# The sleep process supplies a live PID; it is killed by the runner's trap.
REG_PIDS=""
write_session_file() { # pid, session_id, cwd, name
  cat > "$CFG/sessions/$1.json" <<EOF
{"pid": $1, "sessionId": "$2", "cwd": "$3", "name": "$4", "status": "idle", "updatedAt": 1752570000000, "kind": "interactive", "entrypoint": "cli"}
EOF
}

register_session() { # session_id, cwd, name
  sleep 3600 >/dev/null 2>&1 &
  local pid=$!
  REG_PIDS="$REG_PIDS $pid"
  write_session_file "$pid" "$1" "$2" "$3"
}

# Same, but returns the pid so the entry can be rewritten with the real session
# id once that session has actually run a turn (needed for `ask` to resolve it).
register_session_pid() { # session_id, cwd, name -> pid on stdout
  sleep 3600 >/dev/null 2>&1 &
  local pid=$!
  REG_PIDS="$REG_PIDS $pid"
  write_session_file "$pid" "$1" "$2" "$3"
  printf '%s' "$pid"
}

# Registrations are cleared between instances (and between C4 reps) so a target
# name never resolves ambiguously against a previous rep's stale entry.
clear_registrations() {
  local p
  for p in $REG_PIDS; do
    kill "$p" 2>/dev/null
    rm -f "$CFG/sessions/$p.json"
  done
  REG_PIDS=""
}

# --- filesystem isolation ---------------------------------------------------
#
# permissions.deny is NOT enforced under --permission-mode bypassPermissions
# (verified: a denied path was read with zero recorded denials), and
# `ask-session links` prints the peer's absolute cwd. So a split session can
# discover and read its peer's source, which silently turns the two-session arm
# into --add-dir. Mode 000 blocks the owner too, so it is the only enforcement
# available here.
LOCKED=""
lock_dir()   { chmod -R 000 "$1" 2>/dev/null; LOCKED="$LOCKED $1"; export BENCH_LOCKED_ROOT="$1"; }
unlock_dir() { chmod -R u+rwX "$1" 2>/dev/null; unset BENCH_LOCKED_ROOT; }
unlock_all() { local d; for d in $LOCKED; do chmod -R u+rwX "$d" 2>/dev/null; done; LOCKED=""; }

# --- running a turn ----------------------------------------------------------

# claude_turn <cwd> <out_json> <prompt_file> [extra claude args...]
# Sets WALL_MS and TURN_SID. Returns claude's exit code.
claude_turn() {
  local cwd="$1" out="$2" pfile="$3"
  shift 3
  local t0 t1 rc
  t0="$(now_ms)"
  ( cd "$cwd" && "$CLAUDE_BIN" -p "$(cat "$pfile")" \
      --output-format json \
      --model "$MODEL" \
      --permission-mode bypassPermissions \
      "$@" ) > "$out" 2> "$out.err"
  rc=$?
  t1="$(now_ms)"
  WALL_MS=$((t1 - t0))
  TURN_SID="$(json_field "$out" session_id)"
  return $rc
}

# claude_turn_bg <cwd> <out_json> <prompt_file> [extra args...] -> sets BG_PID
# Used by C4 arm B, where the two sessions must genuinely overlap in time.
# Sets a global rather than echoing a PID on purpose: called via $(...) the job
# would belong to the substitution subshell, and the caller's `wait` would
# return immediately on a non-child -- silently un-parallelizing the arm.
BG_PID=""
claude_turn_bg() {
  local cwd="$1" out="$2" pfile="$3"
  shift 3
  ( cd "$cwd" && "$CLAUDE_BIN" -p "$(cat "$pfile")" \
      --output-format json \
      --model "$MODEL" \
      --permission-mode bypassPermissions \
      "$@" ) > "$out" 2> "$out.err" &
  BG_PID=$!
}

# --- results -----------------------------------------------------------------

# record <out_json> <k=v>... -- normalizes one claude run into results.jsonl
record() {
  local out="$1"
  shift
  python3 "$BENCH_ROOT/lib/metrics.py" extract "$out" "$@" >> "$RESULTS/results.jsonl"
}

# record_sum <k=v>... -- <out_json>... -- one row whose cost and tokens are the
# sum over every turn the arm took, so arms with different turn counts compare.
record_sum() {
  python3 "$BENCH_ROOT/lib/metrics.py" combine "$@" >> "$RESULTS/results.jsonl"
}

copy_repos() { # src_dir dst_dir
  mkdir -p "$2"
  ( cd "$1" && tar cf - . ) | ( cd "$2" && tar xf - )
}
