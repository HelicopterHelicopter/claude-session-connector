#!/usr/bin/env bash
# ask-session benchmark runner.
#
#   C2  diverged sessions: can the frontend get a fact that lives only in the
#       backend session's conversation?   arms: none | adddir | ask | oracle
#   C4  parallel workstreams: does two-sessions-plus-push beat one --add-dir
#       session doing the same work serially?   arms: adddir_serial | two_sessions
#
# Every run is scored by a programmatic grader; nothing is judged by a model.
set -u

BENCH_ROOT="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$BENCH_ROOT/.." && pwd)"
WORK="$BENCH_ROOT/.work"
CFG="$WORK/claude-config"
ASK_SESSION="$REPO_ROOT/skills/ask-session/scripts/ask-session.sh"
export BENCH_ASK_SESSION="$ASK_SESSION"   # the dry-run stub drives the real script

MODEL="claude-sonnet-5"
REPS=3
DRY=0
WHICH="all"
ONLY_INSTANCES=""
ONLY_ARMS=""
NOFETCH=""
RESULTS=""
ASK_CMD=""

. "$BENCH_ROOT/lib/common.sh"

usage() {
  cat <<'EOF'
usage: bench/run.sh [options] [c2|c4|c5|all]
       bench/run.sh clean

options:
  --reps N          repetitions per arm (default 3)
  --model NAME      model for every arm (default claude-sonnet-5)
  --instances a,b   restrict to these instance names
  --arms a,b        restrict to these arm names (re-run one arm after a failure)
  --dry-run         use a stub claude: exercises every path, spends $0
  -h, --help

Results land in bench/results/<timestamp>/results.jsonl plus a printed table.
Cost: a --reps 3 pilot is roughly $5-15 on sonnet, $30-60 on opus, because the
fixtures are small. See bench/README.md "Known limits". --dry-run first.
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --reps) REPS="$2"; shift 2 ;;
    --model) MODEL="$2"; shift 2 ;;
    --instances) ONLY_INSTANCES="$2"; shift 2 ;;
    --arms) ONLY_ARMS="$2"; shift 2 ;;
    --dry-run) DRY=1; shift ;;
    -h|--help) usage; exit 0 ;;
    clean)
      if [ -f "$WORK/roots.txt" ]; then
        while read -r d; do
          case "$d" in */asb.*) rm -rf "$d" ;; esac
        done < "$WORK/roots.txt"
      fi
      rm -rf "$WORK"
      rm -rf "$HOME/.claude/projects/"*-T-asb-* 2>/dev/null
      say "removed $WORK, its workspace roots, and their project dirs"; exit 0 ;;
    c2|c4|c5|all) WHICH="$1"; shift ;;
    *) usage >&2; die "unknown argument: $1" ;;
  esac
done

command -v python3 >/dev/null 2>&1 || die "python3 required"
[ -x "$ASK_SESSION" ] || die "missing $ASK_SESSION"

CLAUDE_BIN="${BENCH_CLAUDE_BIN:-claude}"
if [ "$DRY" -eq 1 ]; then
  CLAUDE_BIN="$BENCH_ROOT/lib/stub-claude.sh"
  export ASK_SESSION_CLAUDE_BIN="$CLAUDE_BIN"
  say "DRY RUN: using stub claude, no tokens spent"
else
  command -v "$CLAUDE_BIN" >/dev/null 2>&1 || die "claude CLI not found"
fi

RESULTS="$BENCH_ROOT/results/$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$RESULTS"

cleanup() { unlock_all; clear_registrations; }

# Self-heal: a previous run killed mid-turn may have left roots unreadable.
if [ -f "$WORK/roots.txt" ]; then
  while read -r _d; do
    case "$_d" in */asb.*) chmod -R u+rwX "$_d" 2>/dev/null ;; esac
  done < "$WORK/roots.txt"
fi
trap cleanup EXIT INT TERM

bench_env_setup

wants_arm() { # arm -> 0 if it should run
  [ -z "$ONLY_ARMS" ] && return 0
  case ",$ONLY_ARMS," in *",$1,"*) return 0 ;; esac
  return 1
}

wants_instance() { # name -> 0 if it should run
  [ -z "$ONLY_INSTANCES" ] && return 0
  case ",$ONLY_INSTANCES," in *",$1,"*) return 0 ;; esac
  return 1
}

# The affordance sentence each arm gets appended to the identical base task.
# Wording is deliberately parallel across arms: every arm is told what it has,
# in the same voice, so the comparison measures the mechanism and not how
# strongly the prompt hints at using it.
affordance() { # arm, backend_path
  case "$1" in
    none)   printf 'You have access only to this repository.\n' ;;
    adddir) printf 'The backend repository is also available to you, at %s.\n' "$2" ;;
    ask)    printf 'A live backend session is linked to this project. Running `%s ask backend-api "<question>"` puts a question to that session, which has the backend repository and its full working history.\n' "$ASK_CMD" ;;
    oracle) printf 'You have access only to this repository.\n' ;;
  esac
}

render_prompt() { # src, dst -- substitutes the ask-session wrapper path
  sed "s#@ASK@#$ASK_CMD#g" "$1" > "$2"
}

build_prompt() { # instance_dir, arm, backend_path, out_file
  cat "$1/task.txt" > "$4"
  printf '\n' >> "$4"
  affordance "$2" "$3" >> "$4"
  if [ "$2" = oracle ] && [ -f "$1/oracle.txt" ]; then
    printf '\n' >> "$4"
    cat "$1/oracle.txt" >> "$4"
  fi
}

# Each workspace gets its own random root, far from the bench tree. A prior
# version kept arms under one shared parent: the seed transcripts, the oracle
# arm's prompt, and the adddir arm's backend copy were then all reachable from
# a sibling directory, and the control arm read the answer out of them. The
# requirement is absolute -- a workspace's ancestors must contain no benchmark
# artifact of any kind.
new_root() {
  local d
  d="$(mktemp -d "${TMPDIR:-/tmp}/asb.XXXXXXXX")" || die "mktemp failed"
  printf '%s\n' "$d" >> "$WORK/roots.txt"
  printf '%s' "$d"
}

# Changed lines against the pristine fixture -- a crude but objective blast-radius
# proxy, one of the quality signals a pass/fail grader is blind to.
diff_lines() { # baseline_dir, work_dir
  # Harness scaffolding dropped into the workspace is not the agent's work.
  diff -ru -x '.claude' -x 'ask-session.sh' -x '.prompt.txt' -x '.*.json' \
    "$1" "$2" 2>/dev/null | grep -c '^[+-][^+-]'
}

# Sets PASS (1/0), ROBUST_P, ROBUST_T, GRADE_DETAIL. Correctness and robustness
# are scored separately on purpose: an arm can satisfy the stated contract and
# still be fragile everywhere the contract was silent.
grade() { # instance_dir, workspace, [extra roots...]
  local out idir="$1"
  shift
  out="$(python3 "$idir/grade.py" "$@" 2>&1)"
  GRADE_DETAIL="$out"
  eval "$(python3 - "$out" <<'PY'
import json, sys
d = {}
for line in reversed(sys.argv[1].splitlines()):
    line = line.strip()
    if line.startswith("{"):
        try:
            d = json.loads(line)
            break
        except ValueError:
            continue
print("PASS=%d" % (1 if d.get("pass") else 0))
print("ROBUST_P=%d" % int(d.get("robust_passed") or 0))
print("ROBUST_T=%d" % int(d.get("robust_total") or 0))
PY
)"
}

# --- C2 ----------------------------------------------------------------------

seed_backend() { # instance_dir, instance_name -> sets SEED_SID, SEED_BACKEND, SEED_REPOS
  local idir="$1" name="$2"
  local sdir="$WORK/$name/seed"
  if [ -f "$sdir/session_id" ] && [ -f "$sdir/root" ]; then
    SEED_SID="$(cat "$sdir/session_id")"
    SEED_REPOS="$(cat "$sdir/root")/repos"
    SEED_BACKEND="$SEED_REPOS/backend_api"
    say "  [seed] reusing cached backend session $SEED_SID"
    return 0
  fi
  say "  [seed] building backend session transcript (one-time, amortized)"
  mkdir -p "$sdir"
  # The seed session must not run inside this repository: project memory is
  # resolved from the enclosing project root, and a seed agent that treats the
  # fixture decision as a real project fact will persist it there -- where it
  # then contaminates every later run. Observed, not hypothetical.
  local sroot
  sroot="$(new_root)"
  printf '%s\n' "$sroot" > "$sdir/root"
  SEED_REPOS="$sroot/repos"
  SEED_BACKEND="$SEED_REPOS/backend_api"
  copy_repos "$idir/repos" "$SEED_REPOS"
  : > "$sdir/cost.json"
  local sid="" f n=0
  for f in "$idir"/seed/*.txt; do
    n=$((n + 1))
    if [ -z "$sid" ]; then
      claude_turn "$SEED_BACKEND" "$sdir/turn$n.json" "$f"
    else
      claude_turn "$SEED_BACKEND" "$sdir/turn$n.json" "$f" --resume "$sid"
    fi
    [ -z "$TURN_SID" ] && die "seeding turn $n produced no session id (see $sdir/turn$n.json.err)"
    sid="$TURN_SID"
    python3 "$BENCH_ROOT/lib/metrics.py" extract "$sdir/turn$n.json" \
      "phase=seed" "instance=$name" "turn=$n" >> "$sdir/cost.json"
  done
  # Some instances mutate the backend after the conversation, so the transcript
  # is genuinely stale relative to the code (the trap instance).
  [ -f "$idir/post-seed.sh" ] && sh "$idir/post-seed.sh" "$SEED_REPOS"
  printf '%s\n' "$sid" > "$sdir/session_id"
  SEED_SID="$sid"
}

run_c2_instance() { # instance_dir, instance_name
  local idir="$1" name="$2"
  say "[c2] $name"
  seed_backend "$idir" "$name"
  clear_registrations
  register_session "$SEED_SID" "$SEED_BACKEND" "backend-api"

  local rep arm ws be out prompt dl meta
  rep=1
  while [ "$rep" -le "$REPS" ]; do
    for arm in none adddir ask oracle; do
      # Workspace and backend copy get separate random roots; prompts and
      # results stay in the bench tree, which no workspace can reach.
      ws="$(new_root)"
      copy_repos "$SEED_REPOS/frontend_app" "$ws/frontend_app"
      be=""
      if [ "$arm" = adddir ]; then
        be="$(new_root)/backend_api"
        copy_repos "$SEED_REPOS/backend_api" "$be"
      fi
      meta="$WORK/$name/rep$rep/$arm"
      rm -rf "$meta"; mkdir -p "$meta"
      ASK_CMD="$ws/frontend_app/ask-session.sh"
      [ "$arm" = ask ] && write_ask_wrapper "$ws/frontend_app"
      prompt="$meta/prompt.txt"
      build_prompt "$idir" "$arm" "$be" "$prompt"
      out="$meta/result.json"

      case "$arm" in
        adddir)
          claude_turn "$ws/frontend_app" "$out" "$prompt" --add-dir "$be" ;;
        ask)
          ( cd "$ws/frontend_app" && ask_session link backend-api ) >/dev/null 2>&1 \
            || say "  ! link failed for rep$rep (ask arm will refuse -- recorded as such)"
          claude_turn "$ws/frontend_app" "$out" "$prompt" ;;
        *)
          claude_turn "$ws/frontend_app" "$out" "$prompt" ;;
      esac

      grade "$idir" "$ws"
      dl="$(diff_lines "$SEED_REPOS/frontend_app" "$ws/frontend_app")"
      record "$out" comparison=c2 instance="$name" arm="$arm" rep="$rep" \
        wall_ms="$WALL_MS" pass="$PASS" robust_passed="$ROBUST_P" \
        robust_total="$ROBUST_T" diff_lines="$dl"
      say "  rep$rep $arm -> pass=$PASS robust=$ROBUST_P/$ROBUST_T wall=$((WALL_MS / 1000))s"
    done
    rep=$((rep + 1))
  done
}

# --- C4 ----------------------------------------------------------------------

run_c4_instance() { # instance_dir, instance_name
  local idir="$1" name="$2"
  NOFETCH=""
  [ -f "$idir/no-fetch" ] && NOFETCH=1
  say "[c4] $name"
  local rep ws bews out t0 t1 t1b p1 p2 pf pb sid sid_bk w1 w2 total dl meta extra_a extra_b
  rep=1
  while [ "$rep" -le "$REPS" ]; do

    # --- arm A: one session, both directories, work serialized ---------------
    if wants_arm adddir_serial; then
    # Arm A legitimately holds both repos in one session, so they share a root.
    ws="$(new_root)"
    copy_repos "$idir/repos" "$ws"
    meta="$WORK/$name/rep$rep/adddir_serial"; rm -rf "$meta"; mkdir -p "$meta"
    total=0; extra_a=""
    claude_turn "$ws/backend_api" "$meta/t1.json" "$idir/backend.txt" --add-dir "$ws/frontend_app"
    w1=$WALL_MS; sid="$TURN_SID"; total=$((total + w1))
    if [ -n "$sid" ]; then
      claude_turn "$ws/backend_api" "$meta/t2.json" "$idir/frontend-p1.txt" --resume "$sid"
      w2=$WALL_MS; sid="${TURN_SID:-$sid}"; total=$((total + w2))
      claude_turn "$ws/backend_api" "$meta/t3.json" "$idir/frontend-p2.txt" --resume "$sid"
      total=$((total + WALL_MS)); sid="${TURN_SID:-$sid}"
      if [ -f "$idir/backend-revise.txt" ]; then
        claude_turn "$ws/backend_api" "$meta/t4.json" "$idir/backend-revise.txt" --resume "$sid"
        total=$((total + WALL_MS)); sid="${TURN_SID:-$sid}"
        claude_turn "$ws/backend_api" "$meta/t5.json" "$idir/frontend-p3.txt" --resume "$sid"
        total=$((total + WALL_MS))
        extra_a=" $meta/t4.json $meta/t5.json"
      fi
    fi
    grade "$idir" "$ws"
    dl=$(( $(diff_lines "$idir/repos/frontend_app" "$ws/frontend_app") \
         + $(diff_lines "$idir/repos/backend_api" "$ws/backend_api") ))
    record_sum comparison=c4 instance="$name" arm=adddir_serial rep="$rep" \
      wall_ms="$total" pass="$PASS" robust_passed="$ROBUST_P" \
      robust_total="$ROBUST_T" diff_lines="$dl" \
      -- "$meta/t1.json" "$meta/t2.json" "$meta/t3.json" $extra_a
    say "  rep$rep adddir_serial -> pass=$PASS robust=$ROBUST_P/$ROBUST_T wall=$((total / 1000))s"
    fi

    # --- arm B: two sessions, phase 1 concurrent, synced by one push ---------
    if wants_arm two_sessions; then
    # The two repos live under different parents here: the frontend session must
    # not be able to read the backend off disk, because "it can't see that repo"
    # is the entire premise of the topology being measured.
    ws="$(new_root)"
    bews="$(new_root)"
    copy_repos "$idir/repos/frontend_app" "$ws/frontend_app"
    copy_repos "$idir/repos/backend_api" "$bews/backend_api"
    meta="$WORK/$name/rep$rep/two_sessions"; rm -rf "$meta"; mkdir -p "$meta"
    # Stand-in registry entry for the frontend session: it really is live for
    # the duration of the arm, and `link`/`push` resolve targets by registry.
    clear_registrations
    register_session "c4-fe-rep$rep" "$ws/frontend_app" "frontend_app"
    ( cd "$bews/backend_api" && ask_session link frontend_app ) >/dev/null 2>&1 \
      || say "  ! link failed for rep$rep (two_sessions arm will refuse the push)"
    # The backend agent needs a command to push with; the frontend needs the
    # hook that delivers it at its next turn boundary.
    ASK_CMD="$bews/backend_api/ask-session.sh"
    write_ask_wrapper "$bews/backend_api" "$NOFETCH"
    render_prompt "$idir/backend-push.txt" "$meta/backend-push.txt"
    write_ask_wrapper "$ws/frontend_app" "$NOFETCH"
    write_hook_settings "$ws/frontend_app"
    ASK_CMD="$ws/frontend_app/ask-session.sh"
    render_prompt "$idir/frontend-p2-push.txt" "$meta/frontend-p2.txt"
    # Fully serialized, with the peer repo locked during every turn. Phase 1
    # used to run concurrently, but two sessions cannot be mutually locked at
    # once, and isolation matters more than the parallelism headline -- so the
    # two-session wall-clock here is an upper bound, not a fair speed figure.
    t0="$(now_ms)"
    lock_dir "$ws";   claude_turn "$bews/backend_api" "$meta/bk.json" "$meta/backend-push.txt";  unlock_dir "$ws"
    lock_dir "$bews"; claude_turn "$ws/frontend_app" "$meta/fe1.json" "$idir/frontend-p1.txt";   unlock_dir "$bews"
    sid_bk="$(json_field "$meta/bk.json" session_id)"
    if [ -n "$sid_bk" ] && [ ! -f "$idir/no-ask" ]; then
      register_session "$sid_bk" "$bews/backend_api" "backend_api"
    fi
    sid="$(json_field "$meta/fe1.json" session_id)"
    extra_b=""
    if [ -n "$sid" ] && [ -f "$idir/backend-revise-push.txt" ]; then
      ASK_CMD="$bews/backend_api/ask-session.sh"
      render_prompt "$idir/backend-revise-push.txt" "$meta/backend-revise.txt"
      ASK_CMD="$ws/frontend_app/ask-session.sh"
      render_prompt "$idir/frontend-p3-push.txt" "$meta/frontend-p3.txt"
      lock_dir "$bews"; claude_turn "$ws/frontend_app" "$meta/fe2.json" "$meta/frontend-p2.txt" --resume "$sid"; unlock_dir "$bews"
      lock_dir "$ws";   claude_turn "$bews/backend_api" "$meta/bk2.json" "$meta/backend-revise.txt" --resume "$sid_bk"; unlock_dir "$ws"
      sid="$(json_field "$meta/fe2.json" session_id)"
      if [ -n "$sid" ]; then
        lock_dir "$bews"; claude_turn "$ws/frontend_app" "$meta/fe3.json" "$meta/frontend-p3.txt" --resume "$sid"; unlock_dir "$bews"
      fi
      extra_b=" $meta/bk2.json $meta/fe3.json"
    elif [ -n "$sid" ]; then
      lock_dir "$bews"; claude_turn "$ws/frontend_app" "$meta/fe2.json" "$meta/frontend-p2.txt" --resume "$sid"; unlock_dir "$bews"
    fi
    total=$(( $(now_ms) - t0 ))
    grade "$idir" "$ws" "$bews"
    dl=$(( $(diff_lines "$idir/repos/frontend_app" "$ws/frontend_app") \
         + $(diff_lines "$idir/repos/backend_api" "$bews/backend_api") ))
    record_sum comparison=c4 instance="$name" arm=two_sessions rep="$rep" \
      wall_ms="$total" pass="$PASS" robust_passed="$ROBUST_P" \
      robust_total="$ROBUST_T" diff_lines="$dl" \
      -- "$meta/bk.json" "$meta/fe1.json" "$meta/fe2.json" $extra_b
    say "  rep$rep two_sessions -> pass=$PASS robust=$ROBUST_P/$ROBUST_T wall=$((total / 1000))s"
    fi

    rep=$((rep + 1))
  done
}

# --- C5: three repos, three sessions, a two-hop contract chain ---------------

run_c5_instance() { # instance_dir, instance_name
  local idir="$1" name="$2"
  say "[c5] $name"
  local rep root bk an fe meta total sid pid_bk pid_an pid_fe dl
  rep=1
  while [ "$rep" -le "$REPS" ]; do

    # --- arm A: one session, all three directories -------------------------
    if wants_arm adddir_serial; then
      root="$(new_root)"
      copy_repos "$idir/repos" "$root"
      meta="$WORK/$name/rep$rep/adddir_serial"; rm -rf "$meta"; mkdir -p "$meta"
      total=0; sid=""
      local u n=0
      for u in u1-backend u2-analytics u3-frontend u4-backend-revise u5-analytics-adapt u6-frontend-adapt; do
        n=$((n + 1))
        if [ -z "$sid" ]; then
          claude_turn "$root/backend_api" "$meta/t$n.json" "$idir/$u.txt" \
            --add-dir "$root/analytics_svc" --add-dir "$root/frontend_app"
        else
          claude_turn "$root/backend_api" "$meta/t$n.json" "$idir/$u.txt" --resume "$sid" \
            --add-dir "$root/analytics_svc" --add-dir "$root/frontend_app"
        fi
        total=$((total + WALL_MS)); sid="${TURN_SID:-$sid}"
      done
      grade "$idir" "$root" "$root" "$root"
      dl=$(( $(diff_lines "$idir/repos/backend_api" "$root/backend_api") \
           + $(diff_lines "$idir/repos/analytics_svc" "$root/analytics_svc") \
           + $(diff_lines "$idir/repos/frontend_app" "$root/frontend_app") ))
      record_sum comparison=c5 instance="$name" arm=adddir_serial rep="$rep" \
        wall_ms="$total" pass="$PASS" robust_passed="$ROBUST_P" \
        robust_total="$ROBUST_T" diff_lines="$dl" \
        -- "$meta/t1.json" "$meta/t2.json" "$meta/t3.json" "$meta/t4.json" "$meta/t5.json" "$meta/t6.json"
      say "  rep$rep adddir_serial -> pass=$PASS robust=$ROBUST_P/$ROBUST_T wall=$((total / 1000))s"
    fi

    # --- arm B: three sessions, no shared filesystem, notices only ----------
    if wants_arm three_sessions; then
      bk="$(new_root)"; an="$(new_root)"; fe="$(new_root)"
      copy_repos "$idir/repos/backend_api"   "$bk/backend_api"
      copy_repos "$idir/repos/analytics_svc" "$an/analytics_svc"
      copy_repos "$idir/repos/frontend_app"  "$fe/frontend_app"
      meta="$WORK/$name/rep$rep/three_sessions"; rm -rf "$meta"; mkdir -p "$meta"

      clear_registrations
      pid_bk="$(register_session_pid "c5-bk-rep$rep" "$bk/backend_api" "backend_api")"
      pid_an="$(register_session_pid "c5-an-rep$rep" "$an/analytics_svc" "analytics_svc")"
      pid_fe="$(register_session_pid "c5-fe-rep$rep" "$fe/frontend_app" "frontend_app")"

      write_ask_wrapper "$bk/backend_api"; write_hook_settings "$bk/backend_api"
      write_ask_wrapper "$an/analytics_svc"; write_hook_settings "$an/analytics_svc"
      write_ask_wrapper "$fe/frontend_app"; write_hook_settings "$fe/frontend_app"

      # Three pairwise links: every edge of the dependency graph.
      ( cd "$bk/backend_api" && ask_session link analytics_svc ) >/dev/null 2>&1
      ( cd "$bk/backend_api" && ask_session link frontend_app ) >/dev/null 2>&1
      ( cd "$an/analytics_svc" && ask_session link frontend_app ) >/dev/null 2>&1

      ASK_CMD="$bk/backend_api/ask-session.sh"
      render_prompt "$idir/u1-backend-push.txt" "$meta/u1.txt"
      render_prompt "$idir/u4-backend-revise-push.txt" "$meta/u4.txt"
      ASK_CMD="$an/analytics_svc/ask-session.sh"
      render_prompt "$idir/u2-analytics-push.txt" "$meta/u2.txt"
      render_prompt "$idir/u5-analytics-adapt-push.txt" "$meta/u5.txt"
      ASK_CMD="$fe/frontend_app/ask-session.sh"
      render_prompt "$idir/u3-frontend-push.txt" "$meta/u3.txt"
      render_prompt "$idir/u6-frontend-adapt-push.txt" "$meta/u6.txt"

      total=0
      local sid_bk="" sid_an="" sid_fe=""
      claude_turn "$bk/backend_api" "$meta/t1.json" "$meta/u1.txt"
      total=$((total + WALL_MS)); sid_bk="$TURN_SID"
      [ -n "$sid_bk" ] && write_session_file "$pid_bk" "$sid_bk" "$bk/backend_api" "backend_api"

      claude_turn "$an/analytics_svc" "$meta/t2.json" "$meta/u2.txt"
      total=$((total + WALL_MS)); sid_an="$TURN_SID"
      [ -n "$sid_an" ] && write_session_file "$pid_an" "$sid_an" "$an/analytics_svc" "analytics_svc"

      claude_turn "$fe/frontend_app" "$meta/t3.json" "$meta/u3.txt"
      total=$((total + WALL_MS)); sid_fe="$TURN_SID"
      [ -n "$sid_fe" ] && write_session_file "$pid_fe" "$sid_fe" "$fe/frontend_app" "frontend_app"

      [ -n "$sid_bk" ] && { claude_turn "$bk/backend_api" "$meta/t4.json" "$meta/u4.txt" --resume "$sid_bk"; total=$((total + WALL_MS)); }
      [ -n "$sid_an" ] && { claude_turn "$an/analytics_svc" "$meta/t5.json" "$meta/u5.txt" --resume "$sid_an"; total=$((total + WALL_MS)); }
      [ -n "$sid_fe" ] && { claude_turn "$fe/frontend_app" "$meta/t6.json" "$meta/u6.txt" --resume "$sid_fe"; total=$((total + WALL_MS)); }

      grade "$idir" "$fe" "$bk" "$an"
      dl=$(( $(diff_lines "$idir/repos/backend_api" "$bk/backend_api") \
           + $(diff_lines "$idir/repos/analytics_svc" "$an/analytics_svc") \
           + $(diff_lines "$idir/repos/frontend_app" "$fe/frontend_app") ))
      record_sum comparison=c5 instance="$name" arm=three_sessions rep="$rep" \
        wall_ms="$total" pass="$PASS" robust_passed="$ROBUST_P" \
        robust_total="$ROBUST_T" diff_lines="$dl" \
        -- "$meta/t1.json" "$meta/t2.json" "$meta/t3.json" "$meta/t4.json" "$meta/t5.json" "$meta/t6.json"
      say "  rep$rep three_sessions -> pass=$PASS robust=$ROBUST_P/$ROBUST_T wall=$((total / 1000))s"
    fi

    rep=$((rep + 1))
  done
}

# --- drive -------------------------------------------------------------------

ran=0
for idir in "$BENCH_ROOT"/instances/*/; do
  [ -d "$idir" ] || continue
  name="$(basename "$idir")"
  wants_instance "$name" || continue
  case "$name" in
    c2-*) [ "$WHICH" = all ] || [ "$WHICH" = c2 ] || continue
          run_c2_instance "${idir%/}" "$name"; ran=1 ;;
    c4-*) [ "$WHICH" = all ] || [ "$WHICH" = c4 ] || continue
          run_c4_instance "${idir%/}" "$name"; ran=1 ;;
    c5-*) [ "$WHICH" = all ] || [ "$WHICH" = c5 ] || continue
          run_c5_instance "${idir%/}" "$name"; ran=1 ;;
  esac
done

[ "$ran" -eq 1 ] || die "no instances matched"

# Guard against the contamination that invalidated the first real runs: no
# benchmark session should ever persist anything into this repo's memory store.
_memdir="$HOME/.claude/projects/$(printf '%s' "$REPO_ROOT" | sed 's#[^A-Za-z0-9]#-#g')/memory"
if [ -d "$_memdir" ] && [ -n "$(ls -A "$_memdir" 2>/dev/null)" ]; then
  say "!! WARNING: $_memdir is non-empty -- a benchmark session may have written"
  say "!! project memory into the repo under test. Inspect before trusting results."
fi

cat "$WORK"/*/seed/cost.json > "$RESULTS/seed-costs.jsonl" 2>/dev/null
echo
python3 "$BENCH_ROOT/lib/metrics.py" report "$RESULTS/results.jsonl"
echo
say "raw results: $RESULTS/results.jsonl"
