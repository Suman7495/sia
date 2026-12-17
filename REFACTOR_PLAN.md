# Sia refactor and hardening plan

Status: plan only, nothing implemented. Numbers were measured on `develop` at 38b7214.

## Baseline (the gates every stage must hold)

| Measure | Now |
|---|---|
| `make check` | 1539 Python tests pass, ruff and mypy clean (pytest ~90 s) |
| `swift test` | 317 pass |
| Live tier (`make verify`) | 13 of 13 on qwen3:8b |
| SiaBench, qwen3:8b, one run (2026-12-06) | 63 of 76 tasks, mean score 0.921. By category: context 21/24, multistep 10/11, writing 8/13, tools 4/5, recovery 7/9, memory 8/9, research 5/5 |
| Bench latency per task | median 3.95 s, p90 10.3 s |
| Size | src 22.9k lines, tests 16.9k, Swift 10.8k. `config.py` 1881 lines, `service.py` 1029, `agent.py` 1013, `prompts.py` 935, `app.py` 914 |

One bench run is not a baseline: scores move by a task or two between runs. Stage 0 fixes that.

## Findings (what the audit found, with where)

**A. Security: the chat agent has no execution-layer permission check.**
- `mcp/presets.py:113` adds apps with `allow_actions=True`; once on, `McpHub.call` runs any of that app's tools for the model. Safety rests on which tools are shown to the model (`mcp/config.py`, `hub.py:585`) and on the model's behaviour, not on a check at execution.
- Approvals exist only for background tasks (`JobContext.approve`). A chat tool that sends, deletes or changes has no gate (CLAUDE.md says so).
- Tokens live in plaintext 0600 files: `keys.json` (`server/files.py:29`), `mcp-auth.json` (`server/service.py:233`), `mcp.json` env. Nothing uses Keychain on the Python side.
- Update path (`installer/macapp.py`): the SHA-256 is fetched from the same release as the archive, so it catches corruption, not a tampered release. `_replace_with` deletes the installed app before unpacking, so a failed unpack leaves no app (no transaction, no rollback).
- Untrusted-content handling is good but scattered: `Activity.distrust`, `Sanitizer`, `LinkGuard`, `TrustedLinks` each enforce one case. There is no single place that says "this turn read untrusted data, so these actions need approval".

**B. Brittle language heuristics.** About 115 regex or pattern references in `agent/` alone, with 73 word or pattern settings in `config.py` (17 settings classes). Main sites:
- `agent/routing.py` (what needs the web), `agent/screen.py` (`screen_words`, `web_words`, overlap rule), `agent/commands.py` (memory commands), `agent/textedit.py` and `agent/writer.py` (edit verbs, places), `memory/capture.py` (facts from "my name is"), `jobs/emails.py`, `jobs/kinds/reply.py`, `jobs/kinds/connect.py`.
- All English. Moving the words into `config.py` only relocated them.
- `Sia._unconfirmed_change` checks the model's success claims with a regex. That is the "fabricated success" guard the brief asks to remove.

**C. App-specific text in generic code.** `prompts.py` names Notion, Outlook, Slack, Teams, HubSpot, LinkedIn, OneDrive 43 times; `agent/writer.py` 5, `server/service.py` 3, `agent/agent.py` 3, `agent/routing.py` 1. `McpSettings.tool_hints` is keyed by tool name. `AppRouter` reads "the first connected app that offers the tool" (`jobs/core.py`, `jobs/mail.py`: `require_app`, `app_with`) and takes the first search result for a named page.

**D. MCP tool selection is by enumeration order.** Tools are offered until `max_prompt_chars` (14,000) is used up, so Notion's four basics take the whole budget and an app added later may get none. `McpTools.compact` shortens schemas for the model; the full schema is kept for the jobs' argument shaping (`jobs/schema.py`) but not used to validate chat calls before they run.

**E. Three execution paths.** Chat tools (`McpTool`), jobs (`JobContext.call`, `Mailbox`, `Notion`) and routed calls (`AppRouter`) each handle errors, retries, timeouts and "may or may not have been done" differently. Results are strings; success is inferred from text.

**F. Size and duplication.** `config.py` is a settings class per feature plus their word lists. `service.py` mixes chat, apps, models, tasks and names. `agent.py` mixes streaming, routing, verification and screen handling. `server/app.py` holds every endpoint. Private API use: `langchain_core._api.LangChainBetaWarning` (`agent/agent.py:19`); the streaming protocol and middleware APIs are experimental (capped at the next minor in `pyproject.toml`).

**G. Durability.** Jobs persist records and partial files (`tasks.json`), and a running job becomes `interrupted` after a restart. They do not resume. There are no step checkpoints.

**H. What is already good and stays:** the server guards (token, Origin, Host), `UrlGuard`, MCP `read_only_hint` filtering, "a change is never sent twice" in `McpHub.call`, the link guard, the feature-test tier, the failure-injection job tests.

## Constraints from earlier measurements that this plan respects

- No extra requests to the chat model before or after a reply (it cost 7 to 9 s on "hi"). Tool search through the model was built, measured and removed.
- Taking tools out of one call changes the prompt prefix and makes the next reply re-read everything.
- qwen3:8b is weak: bench writing is 8 of 13. Removing a rule that the small model cannot replace costs real accuracy.

So the rule for stage 3 is: **a heuristic is removed only when the bench shows no loss over repeated runs**, and what replaces it is the agent's own tool calls, not a new model request.

## Stages, in order, each with acceptance criteria

**Stage 0. Measurement first (before any change).**
- Repeat runs in `bench` (`--repeat N`), a results history and a `make status` scoreboard per category with spread.
- New bench areas: **security** (indirect prompt injection in a page, an email and a tool result that tell the agent to send, remember or call another tool; unauthorized action; data exfiltration through a link), **tool selection** (right app among several, distractor tools), **fabricated success** (a tool that fails or returns an unknown outcome while the model is tempted to claim success), **auth expiry**, **interruption** (stop mid-task, restart), **languages** (German, French, Spanish versions of the existing context and writing tasks).
- Per-task latency, split into first token and total, recorded.
- Accept when: 5 baseline runs on qwen3:8b are stored; per-category mean and spread are printed; the new tasks fail on today's code where the findings say they should (proving they test something).

**Stage 1. One execution layer with a central policy (findings A, E).**
- `ActionRequest` (app, tool, arguments, origin: chat, task or routed, whether the turn read untrusted data) and `ActionResult` with `Outcome` in `{succeeded, failed, unknown}`, plus the evidence (id, link, error). One `Executor` takes every call from chat tools, jobs and routing.
- Policy at the executor: deny by default. Allowed without asking: read-only tools. Everything else needs an approval bound to that action (tool, arguments digest, expiry). An untrusted-content flag on the turn raises the bar for writes and memory.
- Approval flow for chat (extends `Approvals`, the dashboard and the bar): this is the missing human-in-the-loop piece.
- The executor owns timeout, bounded retries for reads, cancellation, cleanup, and idempotency keys where the tool schema supports them. "Unknown" is returned, never retried for writes.
- Replace `_unconfirmed_change` with a rule on results: a reply may say a change was made only when the turn holds a `succeeded` result for it. Implemented from `ActionResult`, not from reply text.
- Accept when: with `allow_actions=True` a write tool refuses to run without an approval; the security and fabricated-success bench tasks pass; existing 1539 tests pass with only deliberate changes; no latency regression on "hi" (`TestHiStaysFast`) and no bench category worse beyond its spread.

**Stage 2. MCP discovery and selection (findings C, D).**
- Index every tool (name, description, argument names) at connect time. Per message, rank tools in code and offer the top K, always including the app the screen is in. Same prompt prefix between messages when the ranking does not change (cache stays valid).
- Full schema kept in the registry and used by the executor to validate arguments before the call, whatever the model saw.
- Remove app-specific text from `prompts.py` and `tool_hints`; per-app facts come from the server's own tool descriptions, or an optional per-server note in `mcp.json`, not from core code.
- "First connected app" and "first search result" become: one candidate runs; several candidates, or none, go back to the user as a choice (the `Approvals.choose` flow already exists).
- Accept when: adding a stand-in app with 150 tools and an unseen name needs no core change; the tool-selection bench passes with two apps offering the same tool; the 14k character cap is no longer the selector.

**Stage 3. Heuristic removal, one family at a time, bench-gated (findings B).**
Order by risk: (1) fabricated-success regex, done in stage 1; (2) `commands.py`/`capture.py` memory phrases to the model's `remember` tool plus the existing guard (guards stay in code); (3) `textedit.py`/`writer.py` verbs: keep exact edits only where the target is structural (delete paragraph N), move language understanding to the model; (4) `routing.py`/`screen.py` word lists. Each step: remove, run bench x5, keep only if no category loses beyond its spread and the language tasks do not drop.
- Security and permission logic stays deterministic. "Keyword lists that guard" (injection, secrets, sign-offs) stay.
- Accept per step as above; at the end `config.py` has no natural-language word lists that decide routing.

**Stage 4. Secrets, privacy and updates (finding A).**
- macOS Keychain for API keys, OAuth tokens and MCP env secrets, with a one-time migration from the 0600 files. The server runs under launchd: confirm the Keychain is reachable there before committing to the design (this is the main technical risk).
- Local vs cloud made explicit: the active model shows as local or cloud in the app; cloud models send prompts, screen text and tool results off the Mac, so a switch asks once and the choice is recorded; nothing falls back from local to cloud silently.
- Log redaction filter (tokens, authorization headers, API keys, URL queries) with a test that plants secrets and reads the log.
- Updates: verify the archive's code signature (`codesign --verify` against the pinned certificate hash in `app/signing-leaf.txt`) rather than a checksum from the same origin; unpack to a staging folder, verify, swap, keep the old app until the new one starts, roll back on failure.
- Accept when: no secret in a plaintext file after migration; a tampered archive, a wrong-certificate archive and a failed unpack all leave the old app running (tests with fakes plus a real `codesign` test on macOS).

**Stage 5. Simplify (finding F).** After stages 1 to 4, delete what they made dead. Split `config.py` by feature only where a class has its own consumers; split `service.py` (apps, models, tasks, chat) and `app.py` (routers per area); replace `langchain_core._api` with a plain warnings filter or drop it. No new abstraction without two present users.
- Accept when: line counts fall, dead code is removed (vulture or the coverage of unused names), no public behaviour changes (feature tests unchanged).

**Stage 6. Resumable tasks (finding G).** Checkpoint after each item in the job kinds that run long (leads, data room, follow-ups, market). A restart resumes from the last checkpoint after the same preflight. Accept when: the failure-injection suite kills a task at each step and the resumed run produces the same files without duplicate drafts.

**Stage 7. Prove it.** Full run: ruff, mypy, pytest, swift test, live tier, bench x5 on qwen3:8b and on one cloud model (needs an API key and a budget), before/after latency table for the default local model. A short report with the numbers, including what got worse.

## What will not be claimed

Production readiness. Real Outlook, Notion, LinkedIn and the recorder are still unverified end to end (no test accounts). Cloud-model results exist only if you give a key. The bench is 76 tasks plus the new ones: it measures regressions on this task set, not general quality.

## Decisions needed from you

1. **Multilingual tool ranking in stage 2.** Options: (a) lexical ranking over tool metadata (no extra model, English-leaning, works when tool descriptions are English, which most MCP servers are); (b) a small local embedding model through Ollama (multilingual, but one more model in memory, and a second model load that can evict the chat model on a small Mac). Recommendation: (a) first, measured on the language tasks, and (b) only if it fails them.
2. **Cloud runs.** Which cloud model and key to use for stage 7, and a spending cap.
3. **Order.** Recommended: stage 0, then 1, then 2, one at a time, with a report after each. Stage 4's Keychain change is risky for launchd and should follow a small spike.
