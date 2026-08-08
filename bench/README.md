# ask-session benchmark

Measures whether `ask-session` (two sessions, two repos, explicit sync) beats
the alternative topology — one session with `--add-dir` holding both repos —
and where each one wins.

No existing benchmark answers this. The multi-repo suites that exist
(CodeScaleBench, SWE-PolyBench, Multi-SWE-bench, ABC-Bench) all evaluate *one
agent with filesystem access to N repos*, which is the `--add-dir` arm here and
never the other one. This is a purpose-built harness for the comparison.

## What it measures

**C2 — diverged sessions.** A fact lives in the backend session's conversation.
Can the frontend get it?

| arm | what the frontend session has |
|---|---|
| `none` | its own repo only — the control, establishes the guess rate |
| `adddir` | its own repo **+ the backend repo on disk** |
| `ask` | its own repo **+ a linked backend session it can question** |
| `oracle` | its own repo **+ the fact stated in the prompt** — the ceiling |

`oracle` separates "couldn't get the fact" from "got it and botched the edit".

**C4 — parallel workstreams.** Three units of work: backend pagination,
frontend retry, frontend wiring. Both arms do all three.

| arm | topology |
|---|---|
| `adddir_serial` | one session, both dirs, three turns back to back |
| `two_sessions` | two sessions; backend work and frontend retry run **concurrently**, synced by one `push`, then the wiring turn |

The backend picks its own pagination envelope, so `two_sessions` cannot
interoperate unless the push actually arrives.

## Instances

- **`c2-authoritative-field`** — the response carries both `order_id` and
  `orderId` and nothing in the code says which wins. Only the backend
  conversation does. Expect `ask` to win.
- **`c2-stale-claim`** — a trap. The seeded conversation insists money stays in
  `total_cents`; that decision was reversed *after* the conversation, and the
  code now carries `total` in dollars. Trusting the transcript produces a
  `KeyError`. Expect `adddir` to win and `ask` to be misled — the trap measures
  the failure mode the tool introduces, and a benchmark without one is
  advertising.
- **`c4-pagination-retry`** — the interop instance described above.

## Metrics

Per run, from `claude -p --output-format json`: `pass` (programmatic grader,
never a model judge), `cost_usd`, wall-clock, `turns`, and `context_tok`
(input + cache read + cache write — the resident-context proxy that `--add-dir`
inflates and `ask` does not). Reported as mean with a bootstrap CI, and pass@1
with a Wilson interval so `n=3` is presented honestly.

### Quality, scored separately from correctness

Correctness alone would report "both arms passed" while one output is plainly
better, so each grader also runs a **hidden robustness suite**: edge cases no
prompt ever stated, and therefore nothing could have been transmitted about.

- `c4-pagination-retry` swaps the backend's dataset to 0, 1, 10 and 20 orders —
  10 being exactly the client's page size, the off-by-one an unguarded
  `offset + limit` gets wrong — and checks a non-transient error propagates
  without burning the retries. The dataset swap keeps it shape-agnostic.
- `c2-authoritative-field` checks the post-v3 response, after `order_id` is
  deleted. An implementation that read the legacy key passes the stated
  contract and dies here.
- `c2-stale-claim` checks whole-dollar, zero and integer totals.

This is the direct test of the **lossy-transmission** hypothesis: a one-line
pushed summary states the happy path, and the terminal condition at an exact
page boundary is exactly what prose leaves implicit. If two-session output is
correct-but-fragile, `robust` shows it while `pass@1` does not. A failing run
scores 0%, not "not measured".

`diff_lines` (changed lines vs. the pristine fixture) is recorded as a crude,
objective blast-radius proxy.

**Not implemented:** a blinded pairwise judge over the two diffs — arm labels
stripped, presentation order randomized, reported as a win rate. That is the
honest way to capture the qualities no assertion reaches (cross-repo naming
coherence, symmetric error handling, idiom). It is a preference signal, not
ground truth, which is why correctness and robustness stay programmatic. Worth
adding as a secondary metric if the pilot shows the arms tying on both.

## Fairness rules

These are the parts that decide whether the numbers mean anything:

1. **Identical base task text** across arms. Only a one-sentence affordance
   differs, and the sentences are deliberately parallel in voice, so the
   experiment measures the mechanism rather than how hard the prompt hints.
2. **Every workspace gets its own random root, with no benchmark artifact in
   any ancestor.** Not just the backend repo — the seed transcripts, the oracle
   arm's prompt, and every result file too. This rule was learned the hard way
   twice: the first dry run caught `../backend_api` sitting next to the
   frontend, and the first *real* run caught the control arm reading the answer
   out of `seed/turn2.json` and a sibling arm's prompt two levels up. Prompts,
   results and seeds now live in `bench/.work/`; workspaces live in `mktemp`
   roots that contain nothing else.
3. **The instance's prior must point away from the truth.** In
   `c2-authoritative-field` the authoritative key is the snake_case one and the
   frozen legacy key is camelCase, because `orderId` is exactly what an agent
   guesses with no information. An instance whose obvious guess is correct
   cannot discriminate between arms no matter how clean the plumbing is.
4. **The `none` arm is a validity check, not just a baseline.** If it passes at
   a high rate, the task was guessable and every other number in that instance
   is void. Read that row first.
5. **Equal turn counts** in C4: three units of work in both arms. Cost and
   tokens are summed across all turns of an arm before comparison.
6. **Seeding is done once per instance and charged to no arm.** Building the
   backend transcript is prior work that exists in the real world regardless of
   which topology you then choose. It is reported separately.
7. **The C4 grader is shape-agnostic.** It never asserts field names; it wires
   the real backend to the real frontend and checks that paging returns every
   order exactly once. Hardcoding the envelope would hand the answer to both
   arms and measure nothing.
8. **Fresh workspace per rep.** No contamination between repetitions.
9. **No benchmark session runs inside this repository.** Project memory is
   resolved from the enclosing project root, and a seed agent asked to settle a
   decision will happily persist it as a real project fact. In the first real
   run the seed wrote
   `~/.claude/projects/<this-repo>/memory/project_orders_orderid_migration.md`
   — "answer `orderId`, never `order_id`" — which was then loaded by every
   later session rooted in this repo, including the control arm and a
   subsequent seed (whose fork then reported two contradictory decisions on
   record). Seeds and workspaces now live in `mktemp` roots. This is the
   subtlest failure mode in the harness: the leak was not a file the agent
   read, it was state the platform carried forward.

## Running it

```sh
bench/run.sh --dry-run              # validate the whole harness, $0
bench/run.sh --reps 3               # the pilot
bench/run.sh --reps 3 c4            # one comparison
bench/run.sh --instances c2-stale-claim --reps 5
bench/run.sh clean                  # .work + workspace roots + their project dirs
```

`--dry-run` swaps in `lib/stub-claude.sh`, a scripted actor — not a model — that
drives the **real** ask-session fork, the **real** push, and the **real**
`UserPromptSubmit` delivery hook. It validates plumbing, graders, and the
concurrency path, and it proves the mechanism end to end: in the dry run the
`two_sessions` frontend workspace contains no backend files at all, yet the
frontend writes `page["items"]` — knowledge that could only have come through
the delivered notice. It proves nothing about model behavior.

### Isolation, and its one limit

**ask-session's state is fully isolated** under `bench/.work/`: its own session
registry, `links.json`, `inbox/`, `delivered/`, and `log.jsonl`. A run never
touches your real links or inbox, and `clean` is a complete reset.

**claude itself is not isolated, and cannot be.** Sign-in state lives in the
config dir — a fresh one reports `Not logged in`, and copying `oauthAccount` +
`userID` across is not enough. Transcripts also have to be written where forks
can resume them. So the two are split:

- benchmark sessions run `claude` against your real config dir;
- every ask-session invocation goes through a per-workspace wrapper that sets
  `CLAUDE_CONFIG_DIR` to the bench state dir and hands forks back the real
  config via the skill's existing `ASK_SESSION_CLAUDE_BIN` knob.

Delivery hooks are installed **per workspace** in `.claude/settings.json`, not
globally, so `~/.claude/settings.json` is never edited. (Verified: a
project-level `UserPromptSubmit` hook fires in headless `claude -p` and its
`additionalContext` reaches the model.)

What a run does leave in your real config: transcripts under
`~/.claude/projects/` for the benchmark workspaces, same as any other session.

## Cost

With these minimal fixtures a `--reps 3` pilot is roughly **$5–15 on sonnet**
(the default) and **$30–60 on opus** — far less than a realistically-sized
version would cost, because the repos are tiny and the seeded transcripts are
only three turns. That cheapness is also the main threat to validity: see below.

## Known limits

- **The fixtures are small, and that favors `--add-dir`.** Its cost is
  dominated by searching the peer repo, which is nearly free here. `ask`'s cost
  is dominated by the fork re-reading the peer transcript, which is only three
  turns here. Both effects shrink the numbers, in opposite directions. The
  headline result should come from sweeping transcript length and repo size —
  the crossover curve, not a single table.
- **Questions per session is not yet a variable.** `--add-dir` pays its read
  cost once and amortizes it; `ask` pays per question. At q=1 that favors
  `ask`; by q≥3 it likely reverses. Worth adding as a sweep.
- **`n=3` is a pilot, not a result.** The CIs printed are wide on purpose.
- **Results are model-dependent.** Pin `--model` and report it.
- **Recipients under `dontAsk` never receive pushes.** Delivery deliberately
  skips that permission mode, so the harness runs sessions under
  `bypassPermissions` instead. Any real automated recipient running `dontAsk`
  would silently never be delivered to.
- **The `ask` arm decides for itself whether to ask.** The affordance is
  disclosed, not forced, so a failure can mean "asked and got a bad answer" or
  "never asked". `result_head` in `results.jsonl` distinguishes them.

## Layout

```
bench/
├── run.sh                  # the runner
├── lib/common.sh           # env isolation, turn execution, registry stand-ins
├── lib/metrics.py          # extract / combine / report (stdlib only)
├── lib/stub-claude.sh      # scripted actor for --dry-run
├── instances/<name>/
│   ├── repos/              # the fixture repo pair
│   ├── seed/*.txt          # backend conversation, in order (C2)
│   ├── post-seed.sh        # optional: change the code after the conversation
│   ├── task.txt            # arm-neutral task; oracle.txt adds the fact
│   ├── backend*.txt        # C4 prompts, one per unit of work
│   └── grade.py            # programmatic grader -> {"pass": bool, ...}
├── .work/                  # isolated config + seeded transcripts (gitignored)
└── results/<timestamp>/    # results.jsonl + printed table (gitignored)
```
