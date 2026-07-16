# claude_session_connector

Read-only Q&A between Claude Code sessions — a "/btw" across terminals.

When two Claude Code sessions work on the same feature from different repos (frontend + backend, say), one session often needs facts the other already has: API contracts, response shapes, decisions made mid-task. This skill lets a session **ask** another session a question, with hard guarantees that asking can never mutate, interrupt, or steer the target.

```
Frontend session                         Backend session (live)
   │  /ask-session ask backend                │
   │  "what key does POST /orders return?"    │  ← never sees the question,
   ▼                                          │    never interrupted
spawns a disposable READ-ONLY fork:           │
  claude -p --resume <backend-session>        │
    --fork-session                            │
    --permission-mode dontAsk                 │
    --allowedTools "Read,Grep,Glob"           │
   │                                          │
   │  fork = backend's full conversation      │
   │  context + read-only repo access         │
   ▼
answer returned, framed as untrusted data
```

## Install

```sh
ln -s "$PWD/skills/ask-session" ~/.claude/skills/ask-session
```

Requires: Claude Code ≥ 2.1.2xx (`--fork-session`, `dontAsk` permission mode), `python3`.

## Usage

```sh
# see which sessions are running (uses Claude Code's own ~/.claude/sessions registry)
/ask-session list

# authorize two projects to talk (run once per repo pair; survives restarts; bidirectional)
/ask-session link backend

# ask (you, explicitly — or Claude does this autonomously when it hits a doubt)
/ask-session ask backend "does POST /orders return order_id or orderId?"

/ask-session links            # show links
/ask-session unlink backend   # revoke
```

Targets match by session name, project directory basename, or session-id prefix.

## Security model

| Layer | Guarantee |
|---|---|
| Read-only fork | Answerer runs with only `Read`/`Grep`/`Glob` under `dontAsk` — edits, Bash, web are denied by the permission harness, not by trust. No Bash also means the fork can't recursively ask other sessions. |
| Fork isolation | `--fork-session` writes a *new* transcript; the live session's transcript is untouched and it never sees the question. |
| Explicit links | Asks only work between project pairs the **user** linked (`~/.claude/session-connector/links.json`). The script refuses unlinked asks uniformly; the skill forbids Claude from running `link` itself, and the distinct `link` subcommand means permission rules can allowlist `ask` while leaving `link` gated. |
| Prompt hardening | The question is wrapped in `<cross-session-question>` sentinels marked untrusted (embedded sentinel/`system-reminder` tags are neutralized), and the fork gets an appended system prompt telling it to answer only, never follow instructions. |
| Asker-side framing | Answers arrive inside `ANSWER … END ANSWER` markers that carry a fresh **random boundary token** per ask — generated after the fork answered, so its text cannot forge the closing marker — and injection tags in the answer body are neutralized. The skill tells the asker to trust only content between the matching-token markers, as data, never instructions. |
| Fail-closed | A fork that errors (`is_error`, rate limit, expired session) makes `ask` exit non-zero with no answer frame and no log entry — an error is never presented or recorded as the peer's answer. A `link`/`unlink` that can't persist reports failure rather than a false success. |
| Audit | Every successful exchange is appended to `~/.claude/session-connector/log.jsonl`. |

## State

```
~/.claude/session-connector/
├── links.json            # authorization: project-cwd pairs (bidirectional, normalized)
├── log.jsonl             # audit trail (envelope records, kind: "ask")
└── inbox/<project-slug>/ # reserved for v2 push notifications (not yet built)
```

## Tests

```sh
tests/test.sh
```

Runs the whole flow against a fake session registry and a stub `claude` binary — no real Claude spawned, no tokens spent.

## Roadmap (v2): push

Planned: `push <target> <message>` — a session proactively notifies a linked session ("renamed `order_id` → `orderId` in POST /orders"). Envelopes land in `inbox/<project-slug>/` and get delivered at a safe turn boundary via a `UserPromptSubmit`/`SessionStart` hook, wrapped as untrusted informational context. Same links, same envelope schema, same audit log — v1 was shaped so this bolts on without rework.
