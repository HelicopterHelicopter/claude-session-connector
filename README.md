# claude_session_connector

Read-only Q&A and push notices between Claude Code sessions — a "/btw" across terminals.

When two Claude Code sessions work on the same feature from different repos (frontend + backend, say), one session often needs facts the other already has: API contracts, response shapes, decisions made mid-task. This skill lets a session **ask** another session a question, with hard guarantees that asking can never mutate, interrupt, or steer the target — and lets a session **push** a factual notice to a linked project the moment it changes something that project depends on.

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

# optional, enables push delivery (edits ~/.claude/settings.json, backup written):
skills/ask-session/scripts/ask-session.sh install-hook
```

Requires: Claude Code ≥ 2.1.2xx (`--fork-session`, `dontAsk` permission mode, hooks), `python3`.

Hooks are snapshotted at session startup, so restart running sessions after `install-hook` to activate delivery. Prefer not to have a script edit your settings? Add the [manual snippet](#push-notifications) yourself instead.

## Usage

```sh
# see which sessions are running (uses Claude Code's own ~/.claude/sessions registry)
/ask-session list

# authorize two projects to talk (run once per repo pair; survives restarts; bidirectional)
/ask-session link backend

# ask (you, explicitly — or Claude does this autonomously when it hits a doubt)
/ask-session ask backend "does POST /orders return order_id or orderId?"

# push a factual notice the other way ($0, no fork; delivered at the
# recipient's next turn boundary — Claude may also do this autonomously
# when it changes a contract a linked project depends on)
/ask-session push frontend "renamed order_id -> orderId in POST /orders response"

# attach the file when the peer must REPRODUCE a format, not just consume it
/ask-session push frontend --attach lib/cursor.py "cursor encoding settled; see attached"

/ask-session fetch backend lib/cursor.py   # read one file from a linked project ($0)
/ask-session inbox            # peek at this project's pending notices (non-consuming)
/ask-session links            # show links
/ask-session unlink backend   # revoke
```

Targets match by session name, project directory basename, or session-id prefix; `push` also matches linked-but-closed projects by directory basename or their name at link time.

## Security model

| Layer | Guarantee |
|---|---|
| Read-only fork | Answerer runs with only `Read`/`Grep`/`Glob` under `dontAsk` — edits, Bash, web are denied by the permission harness, not by trust. No Bash also means the fork can't recursively ask other sessions. |
| Fork isolation | `--fork-session` writes a *new* transcript; the live session's transcript is untouched and it never sees the question. |
| Explicit links | Asks only work between project pairs the **user** linked (`~/.claude/session-connector/links.json`). The script refuses unlinked asks uniformly; the skill forbids Claude from running `link` itself, and the distinct `link` subcommand means permission rules can allowlist `ask` while leaving `link` gated. |
| Prompt hardening | The question is wrapped in `<cross-session-question>` sentinels marked untrusted (embedded sentinel/`system-reminder` tags are neutralized), and the fork gets an appended system prompt telling it to answer only, never follow instructions. |
| Asker-side framing | Answers arrive inside `ANSWER … END ANSWER` markers that carry a fresh **random boundary token** per ask — generated after the fork answered, so its text cannot forge the closing marker — and injection tags in the answer body are neutralized. The skill tells the asker to trust only content between the matching-token markers, as data, never instructions. |
| Fail-closed | A fork that errors (`is_error`, rate limit, expired session) makes `ask` exit non-zero with no answer frame and no log entry — an error is never presented or recorded as the peer's answer. A `link`/`unlink`/`install-hook`/`push` that can't persist reports failure rather than a false success. |
| Push framing | Every peer-controlled envelope field (message AND sender name/path/timestamp) is sanitized at write time and re-neutralized at delivery, wrapped in fresh nonce-boundary markers and framed as unverified information — never instructions. Messages are capped at 4000 chars (refused at push, truncated at delivery if edited on disk). Same `links.json` gate as `ask`; unlinked pushes are refused, and a notice queued before an `unlink` is quarantined at delivery time, never emitted. |
| Attachment containment | `push --attach <file>` embeds a verbatim excerpt (6000 chars) so a peer can reproduce an exact wire format, which prose cannot convey. The file must resolve **inside the sending project** — anything outside is refused, so a notice can never exfiltrate unrelated files into a peer's context. Attached content is sanitized and re-neutralized on the same two passes as the message, and is framed to the recipient as sender-supplied. |
| Fork/inbox isolation | `ask` forks export `ASK_SESSION_SUPPRESS_DELIVERY=1` (and run under `dontAsk`, which delivery also skips), so a disposable fork running in the recipient's directory can never consume that project's pending notices. Two live sessions in one project race via atomic rename — each notice is delivered exactly once. |
| Audit | Every exchange is appended to `~/.claude/session-connector/log.jsonl` (`kind`: `ask`, `push`, `deliver`, plus housekeeping records `deliver-skip` for quarantined corrupt envelopes, `deliver-revoked` for notices whose link was removed before delivery, and `expire` for pruned stale notices). Audit writes on the push/deliver paths are best-effort: an unwritable log never blocks a queued or claimed notice. |

## State

```
~/.claude/session-connector/
├── links.json                # authorization: project-cwd pairs (bidirectional, normalized)
├── log.jsonl                 # audit trail (envelope records: kind ask/push/deliver/...)
├── inbox/<project-slug>/     # pending push notices (slug = realpath, non-alphanumerics -> "-");
│                             # undeliverable leftovers expire after 30 days
└── delivered/<project-slug>/ # consumed notices, kept 30 days from delivery for inspection
```

## Tests

```sh
tests/test.sh
```

Runs the whole flow against a fake session registry and a stub `claude` binary — no real Claude spawned, no tokens spent.

## Push notifications

`push <target> <message>` proactively notifies a linked project ("renamed `order_id` → `orderId` in POST /orders") without the peer having to notice a problem and ask.

```
Backend session                              Frontend session (live or closed)
   │  /ask-session push frontend                  │
   │  "renamed order_id -> orderId"               │
   ▼                                              │
writes a sanitized envelope ($0, no fork):        │
  inbox/<frontend-project-slug>/<ts>-<id>.json    │
                                                  ▼
                              frontend's next turn boundary (UserPromptSubmit /
                              SessionStart hook) injects the notice, wrapped in
                              nonce-boundary markers as UNVERIFIED information —
                              never instructions — and moves it to delivered/
```

Key properties:

- **Inform-only.** A push can state facts, never assign work; the recipient is told to verify anything load-bearing before relying on it. If a session needs something *from* a peer, that's an `ask`.
- **Deferred delivery.** No mechanism exists to inject into a running session mid-turn (by design); notices wait for the recipient's next prompt or session start, and survive the recipient being closed (the inbox is keyed by project, not session).
- **Capped.** At most 10 notices per turn boundary (the rest ride the next one) and at most 4000 characters per message — a notice is a short fact; details are what `ask` is for. The overhead on unrelated sessions is one `find` (~5 ms) per prompt while all inboxes are empty; stale undeliverable envelopes are pruned after 30 days so that stays true.

Delivery requires the hooks (one-time, user-run): `ask-session.sh install-hook`, or add them manually to `~/.claude/settings.json`:

```json
{
  "hooks": {
    "UserPromptSubmit": [
      {"hooks": [{"type": "command", "command": "\"<repo>/skills/ask-session/scripts/ask-session.sh\" deliver", "timeout": 10}]}
    ],
    "SessionStart": [
      {"matcher": "startup|resume", "hooks": [{"type": "command", "command": "\"<repo>/skills/ask-session/scripts/ask-session.sh\" deliver", "timeout": 10}]}
    ]
  }
}
```

Known limitations: hooks snapshot at session startup (restart sessions after installing); a non-fork headless `claude -p` run in the recipient's project under an interactive permission mode can consume notices early (content stays recoverable in `log.jsonl` and `delivered/`).
