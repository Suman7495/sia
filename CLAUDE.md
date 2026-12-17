# Sia

Sia is a local-first personal AI agent built on LangChain's agent framework (`create_agent`, on LangGraph).

## Architecture

### Core Stack
- **LLM**: Ollama (default: `qwen3:8b`)
- **Agent Framework**: LangChain's `create_agent` with middleware
- **Runtime**: LangGraph (underlying engine)
- **Tools**: LangChain `BaseTool` subclasses (see Adding Tools)

### Key Components
- **Tools**: web research, memory and Mac tools. No file tools, subagents or todo list: a personal assistant has
  no use for them, and each costs prompt text (and prompt text costs seconds, see "Speed rules").
- **Context**: a short system prompt, summarization of old turns when the history nears the window.
- **Approvals** exist for background tasks (see "Background tasks"). **Not built**: approval gates for the *chat* agent's tools (LangChain
  `HumanInTheLoopMiddleware`; needed before any chat tool can send, delete or shut down), subagents.

## Project Layout

```
src/sia/
├── config.py        # SiaConfig: every tunable value, overridable via SIA_* env vars
├── prompts.py       # Prompts: system prompt and tool descriptions sent to the model
├── logs.py          # LogConfigurator, LogLocation: rotating log file, never the chat
├── agent/
│   ├── agent.py     # Sia: stream a reply, warm up the model, cancel a response
│   ├── memory.py    # ConversationMemory (history that survives interrupts, switches and restarts), HistoryMessage
│   ├── events.py    # AgentEvent: AssistantDelta, ToolStarted, ToolCompleted, Progress, RunCompleted
│   ├── activity.py  # Activity: turns tool callbacks into events and sentences
│   ├── personal.py  # MemoryMiddleware: adds the relevant remembered facts to the system prompt
│   ├── models.py    # ModelCatalog (known models) and ModelFactory (builds chat models)
│   ├── routing.py   # QuestionRules, ResearchRouter: decide in code that a question needs the web
│   ├── links.py     # TrustedLinks, LinkGuard: no link in a reply that the agent did not see
├── execution/       # Executor, Policy, Grants, Approvals, typed ActionRequest/ActionResult: every action goes through here
├── jobs/            # Background tasks: JobRunner, Approvals, OutputFolder/XlsxWriter, kinds/ (leads, market, dataroom, followups, meeting)
├── paths.py         # DataLocation: where the token and server files live
├── memory/          # PersonalMemory: SQLite facts (FactStore) and conversation log (ConversationLog), FTS5 search
├── cli/
│   ├── launcher.py  # Launcher: the `sia` command (chat, serve, start, stop, status)
│   ├── run.py       # SiaCLI: chat loop, Ctrl+C handling
│   └── commands.py  # CommandRegistry and BuiltinCommands (slash commands)
├── server/
│   ├── app.py       # SiaServer (FastAPI app, guards, SSE), ShutdownAwareServer
│   ├── service.py   # ChatService, ChatTurn: one conversation, one reply at a time
│   ├── files.py     # TokenStore, ServerInfoFile, NameStore: what clients read, and what is remembered
│   ├── daemon.py    # DaemonManager: `sia start/stop/status`
│   └── client.py    # ServerClient: health and status checks
├── installer/       # `sia setup`/`uninstall`: OllamaSetup, AppInstaller, ServiceInstaller/LaunchAgent, Installer
└── tools/
    ├── research.py    # research tool: Researcher, PassagePicker; sources.py: SourceAuthority
    ├── web.py         # read_webpage, DuckDuckGoBackend, PageReader, PageExtractor (trafilatura), StackExchange, UrlGuard
    ├── jobs.py        # start_task: hands a long job to the JobRunner
    ├── system.py      # open_app, open_website, open_path, control_media (macOS)
    └── memory.py      # remember, forget, recall
app/                 # macOS app (Swift package): hotkey, chat box, settings; see "macOS App" below
tests/               # pytest suite; helpers.py holds the fake console, agent and models
requirements.lock    # exact tested versions of every dependency
.github/workflows/   # CI: checks on every push/PR, weekly check against the newest dependencies
```

## Code Conventions

- **Classes, not loose functions.** Behaviour lives in a class. There are no module-level
  helper functions; the only entry points are `Launcher.main` and `python -m sia`.
- **No hard-coded values in logic.** Tunables go in `config.py` and prompt text in
  `prompts.py`, so tests and users can override them. This includes the words and patterns that read what a person
  wrote (edit verbs, memory commands, "near me", sign-offs): they are settings (`WriteSettings`, `MemorySettings`,
  `ResearchSettings`, `WebSettings`), and the classes compile them from the settings they are given.
- **Google-style docstrings** on every public module, class and method (enforced by ruff).
- **Type hints everywhere**; `mypy` runs with `disallow_untyped_defs` on `src/sia`.

## Development

```bash
make install              # install the exact versions in requirements.lock, plus Sia
make check                # ruff + mypy + pytest (CI runs this)
make app-test             # the macOS app's tests (needs the Command Line Tools)
make dev                  # run this checkout's server and app beside the installed ones (scripts/dev.sh)
make format               # auto-format and fix import order
pre-commit install --hook-type pre-commit --hook-type pre-push   # optional, see below
```

`make check` must pass before committing. There is no coverage target: tests guard behaviour that is
easy to break and costly to miss (security guards, routing, research, memory, server protocol), not every line.

**Feature tests** (`tests/features/`, `make features`; the README's feature table is the list of promises).
Each row of the README table has tests marked `@pytest.mark.feature("<row name>")`, written against the feature's
entry point (`POST /v1/chat`, `/v1/write`, `/v1/tasks`, `/v1/apps`), not its internals; `test_readme_sync.py` fails
when a row has no test or a test names a row that is not in the table, so **a feature cannot ship, or be renamed,
unguarded**. Adding a feature = a README row + a `test_feature_*.py` (or a mark in an existing file).
- `rig.py` (`Product`): the server assembled by `SiaServer.assemble` (the code `sia serve` uses) on a temporary data
  folder, so the token, memory, saved apps and task history are real. Only the chat model (`FixedReplyModel`, with
  scripted rounds of tool calls that are armed only while a test is asking) and the network (`Internet`: search,
  pages, weather) are fakes. `Mailbox` is a real MCP program (`mail_server.py`, Graph tool names and inline schemas)
  reached through the real `McpHub`. **Never make a feature test touch the Mac**: `conftest.py` fails any test that
  starts `osascript`/`open`/`npx`; apps are opened through a recording runner; LinkedIn goes through a recorder.
- What runs inside the Mac app (the key, the readers of Slack/Teams/Outlook, the recorder) is guarded by the app's own
  tests (`make app-test`); the feature file asserts those suites still exist and are not thinner (`SwiftSuites`).
- **The live tier** (`test_live_features.py`, `make verify`, marker `live`, left out of `make check` and CI): the same
  features through the same assembly with the real Ollama model and the real web, plus `make app-test`. It checks a fact
  in each answer (a small model is not deterministic). Skipped when Ollama or the model is missing. Run it before a
  release: the offline tier proves the wiring, the live tier proves the model and the internet still cooperate.
- Found this way (offline tests with fakes missed them): the selection was sent in full a second time once the chat was
  logged (the conversation gets its id after `_selection_seen` runs); a short recording from the app was told "Give me
  the transcript" (`MeetingJob.MIN_RECORDED`).

**Dependencies.** `pyproject.toml` allows a range for each package. The packages whose
pre-1.0 or experimental APIs Sia uses (LangChain agent middleware,
LangGraph's v3 streaming) are capped at the next minor release. `requirements.lock` pins
the exact versions that were tested, for Linux, macOS and Python 3.11+. When you change
dependencies in `pyproject.toml`, run `make lock`; `make upgrade` moves everything to the
newest allowed versions (run `make check` afterwards). `make install-latest` installs
without the lock.

**CI** ([.github/workflows](.github/workflows)):
- `ci.yml` runs `make check` on Python 3.11 and 3.12 using the lockfile, and fails if
  `requirements.lock` is out of date with `pyproject.toml`.
- `upstream-canary.yml` runs weekly against the newest releases `pyproject.toml` allows,
  so breakage in the experimental APIs shows up before anyone upgrades the lock.

**Git hooks** (`.pre-commit-config.yaml`): ruff runs on every commit from its own pinned
environment. mypy and pytest run before a push and need the project's environment
to be active, or reachable through `scripts/hook.sh`, which looks for the environment itself (`SIA_ENV_BIN`,
`.venv`, the active or a `sia` conda environment) so an editor's push button works. Remove the hooks with
`pre-commit uninstall --hook-type pre-commit --hook-type pre-push`.

Tests run offline: `tests/helpers.py` provides a scripted console, a fake agent for CLI
tests, and fake chat models that record the tools and prompt the agent sends them. A
test caps the total tool-description size, because a larger prompt makes the first
message after loading the model slower (a local model evaluates ~250 tokens/s).

## Conversation Memory

`ConversationMemory` ([memory.py](src/sia/agent/memory.py)) holds a LangGraph checkpointer
and a thread id. The CLI creates one and gives it to every agent it builds, so the history,
survive Ctrl+C and `/set-model`. `/new` starts a fresh thread.
The warm-up message runs in a throwaway thread so it never appears in the history.

The checkpoints are in memory only. What was said is also written to `memory.db` (see **Long-term memory**),
and that is what survives a restart.

Ollama models report no context size, and Ollama would silently truncate a prompt past `num_ctx`.
`ModelFactory` therefore gives Ollama models a profile whose `max_input_tokens` is
`num_ctx - reserved_tokens` (the room left for history); `SummarizationMiddleware` summarizes old turns at 85% of
it. The summarizer runs in its own graph node, so `Sia._pump` shows only what the `model` node says.

## Server

`sia serve` runs a FastAPI server (`sia start` runs it in the background, with
`stop` and `status`). It is the one place the agent runs for other programs; the
macOS app is a thin client of it. The endpoints are in the [README](README.md#local-server).

- **Security.** A local port is reachable by any program and any web page, so every request
  must carry the secret token (a `0600` file, created owner-only from the start), must not
  carry a browser `Origin` header, and must be addressed to a loopback `Host`. It only ever
  listens on `127.0.0.1`; that is a class constant, not a setting. Interactive docs are off.
- **One reply at a time.** `ChatService` refuses extra requests (`409`) and requests made
  while the model loads (`503`) instead of queueing them, so a client can show the state.
- **Replies run on a worker thread** (`ChatTurn`) that pushes events into the request's
  queue. Cancelling, or a client disconnecting mid-reply, therefore never has to close a
  generator that is still running; it closes the model's connection and the thread finishes.
- **Clean stop.** `ShutdownAwareServer` cancels the reply the moment the stop signal arrives,
  because uvicorn otherwise waits for open streams (`sia stop` took 5 s mid-reply; now
  under half a second). `sia stop` also refuses to signal a process that does not answer
  as a Sia server, since a stale record's pid may belong to an unrelated program.
- **The assistant's name** is part of the system prompt (`Prompts.assistant_name`), so renaming
  rebuilds and reloads the agent (`ChatService.rename`, shared with model switching in
  `_replace_agent`: on any failure the old agent stays). `NameStore` saves it in the data
  directory, so the server is the single source of truth and a restart keeps the name.
- **The conversation** is read back with `Sia.history()` (user and assistant text only), so a
  client that reopens, or restarts, can show the old chat.
- **Keep-alives.** A reply that is silent for `heartbeat_seconds` gets an SSE comment line, so
  clients with a read timeout (Swift's `URLSession` defaults to 60 s) keep the connection.

## macOS App

**Current interface.** There are two windows:
- **The bar** (`BarController`, `BarView`, `BarState`; logic in SiaCore `BarBehavior`): the only thing the key opens. Tap Right Option (`WriteKeyDetector`,
  Settings → Context & writing) and a small glass bar opens beside the pointer, toggling closed on the next tap. The answer area is above the input (it grows upward), then a chip for what Sia can see
  (✕ removes it), then the input line; the answer area appears only after something is asked (`BarLayout` sizes it). Enter sends: `BarIntent.decide` picks in code (questions and explain/summarise are always chat, checked first, so "explain this" never replaces a selection; in a text field everything else is written; with no field found only a line that plainly asks for text, which goes to the clipboard) whether
  the line is **written into the text field** of the app that was in front (`FieldWriter`, see "Writing in other apps") or **answered in the bar** as a chat
  (`ChatModel`, which still holds the conversation, screen context, steps). It is a **silent companion** with three looks: the **prompt** (input, plus the chip), **only the response** as a bubble while Sia answers (the input is hidden), then the response
  with **the prompt again** below it (`BarState.showsInput`, `BarLayout.height`). It is **movable** (drag the background; not remembered) and **goes away when you click another window
  or switch app** (a global mouse-down monitor and the app-activation notification in `BarController`; the bar never takes the front, so clicks elsewhere reach those apps); the key brings it back.
  There is no idle timer and no pin. **The bar is not one box**: the response is a bubble of its own, the suggestions small pills, the prompt a pill, each glass piece on a clear panel with `BarLayout.gap` between them (a chat inside a box looked wrong); the bubble is as tall as its measured content (`ContentHeightKey` -> `BarState.contentHeight`). **A reply asked from the bar that finishes while the bar is hidden makes it pop up** (`BarController.popUp`: `orderFrontRegardless`, never the keyboard); asked from the dashboard it does not. Test aids: `--bar-ask TEXT`, `--bar-hide-after SECONDS`. A write hides the bar for
  the paste so Cmd+V reaches the field, then brings it back without taking the keyboard.
- **A reply is several boxes, not one blob** (`ChatModel.beginActivity/beginAnswer/endTurn`): what Sia does (steps with ticks) is an `activity` message, what it says an
  `assistant` message, in the order they happen (words, then steps, then words each get their own box; an activity box that never got a step is removed). The bar
  shows only the **latest** message (steps while it works, then the answer); the dashboard shows all of them.
- **New chat keeps the old one.** The server's stored conversations are listed under "Chats" in the dashboard sidebar; `POST /v1/conversation/resume/{id}`
  (`ConversationMemory.resume`, `ConversationLog.reopen`) puts one back into the agent, so it can be read and carried on. `GET /v1/conversation` carries its `id`.
- **Suggestions** (`Suggestions`, SiaCore, made in code with no model request): under the last answer (Tell me more, Shorter, Simpler, Translate) and, in the bar,
  above the input when text is selected or a page is open (Explain, Summarize, Translate). In the bar they are always chat, never a write.
- **Test aids:** `--ask "text"` sends a message from the dashboard after launch. Never start a second server on the port `make dev` uses: a failed start deletes that
  server's token and address files, and its app then says the server is not running.
- **The dashboard** (`DashboardController`, `DashboardView`): laid out like a chat app and opened filling the screen: a custom sidebar that folds to a column of icons (its button is inside it), and pages built from `DashboardKit` (`Page`, `Card`, `Line`, `Chip`, `SearchField`): **Chat** (input at the bottom, `ChatModel.ask`, no screen context), **Memory** (`MemoryPage`: facts, activity, writing samples and every stored conversation, searchable, from `GET /v1/memory` and `/v1/memory/conversations/{id}`), **Apps** (`AppsPage`: cards with a drawn logo, search and filters Connected/Available/Needs attention; tools in a sheet), **Docs** (`DocsPage`, text in SiaCore `DocsContent`), and Settings pages General, Context & writing, About. An ordinary window with a sidebar (New chat, Chat, General, Memory, Context & writing, Apps, About;
  `SettingsView(page:)`), opened from the menu-bar icon or by reopening the app. While open Sia is a regular app (Dock icon); closing returns to
  menu-bar only. Test aids: `--settings [--page apps] --snapshot FILE`, `--show --snapshot FILE` for the bar.
- `make app` signing can hang on a Keychain prompt for the "Sia Signing" key; for layout checks run `app/.build/debug/SiaApp` with the snapshot flags.

`app/` is a Swift package: `SiaCore` (everything that needs no screen, unit-tested with
Swift Testing), `SiaApp` (AppKit and SwiftUI), and `SiaChatProbe` (streams one reply or
runs `status`, `models`, `history`, `model`, `rename` from a terminal, to check the client
against a real server). `make app` builds `app/build/Sia.app`; `make app-test` runs the tests.

- **The server is the source of truth** for the conversation, model and name; the app asks on
  each open. `ChatClient` never sends an `Origin` header (the server refuses browser requests)
  and reads bytes itself, because `URLSession`'s line reader drops the blank lines SSE needs.
- `build_app.sh` refuses to produce a bundle whose executable doesn't match its Info.plist.
- **Seeing the UI without Screen Recording permission.** `--show` opens the bar and `--settings` the dashboard, and `--snapshot FILE.png` draws the view into a
  PNG after it has loaded (`--snapshot-after SECONDS`, default 3.5, waits longer for late things), then quits (the view draws itself, so nothing is captured from the
  screen). Run against a test server (`SIA_SERVER_PORT`, `SIA_DATA_DIR`) so a real one is
  left alone. This is how layout problems, like content too tall for the box, show up.
- **Toolchain.** The Command Line Tools are enough (no Xcode). Updating them in place once left
  stale module maps that broke every AppKit build; a clean reinstall fixed it.

## Installer and releases

`install.sh` (POSIX sh, no sudo) installs uv, then Sia with `uv tool install`, then runs
`sia setup` ([installer/](src/sia/installer/)): Ollama and model, a launchd job for the
server (`KeepAlive: {SuccessfulExit: false}`), and the app downloaded from the GitHub release
whose tag equals the package version (checked against the signed manifest, see "The update chain"). `Installer` talks to Protocol ports, so
tests use fakes and never touch the machine. A missing release is a warning, not a failure
(`AppNotPublished`). `ShutdownAwareServer.handle_exit` must let the process exit with status 0:
uvicorn re-raises the signal, which launchd would count as a crash and restart.
Release: merging to `main` releases, with no manual step. `.github/workflows/release.yml` (every push to `main`,
or run by hand) works out the next version in `plan`: latest `v*` tag plus a patch (`[minor]`/`[major]` in a
commit message of the push, or the `level` input when run by hand, picks a bigger step; `scripts/next_version.sh`).
A push that only changes docs, tests or CI is skipped. `app` then writes the version (`scripts/set_version.sh`),
runs `make check`, the app tests and the signed `make app-release`, and only then commits the version to
`main` and runs `gh release create --target <that commit>`, so a failed build leaves `main` untouched. The bot's
push does not retrigger workflows. The `sync` job then merges `main` into `develop` (a merge, so new develop
commits survive; it runs after unreleased merges too, not after a failed release; a conflict fails the job with
instructions, most likely from a hand-edited version line). `main` and `develop` must let the Actions bot push. The tag is what `install.sh` and `sia setup` use, so the tagged commit
must carry the matching `pyproject.toml` version: never tag by hand.
**`ServiceInstaller` writes every `SIA_*` variable of its environment into the launchd job** (so a custom port survives).
A development copy of the app (`make dev`) runs with `SIA_DATA_DIR`, `SIA_SERVER_PORT` and `SIA_LOG_FILE` set, so
an Update clicked in it once pointed the real server's job at `/tmp/sia-dev` and port 18927, and the restart failed
("Bootstrap failed: 5"). Now only the installed copy (`InstalledCopy.isInstalled`: under `/Applications/`, which includes
`~/Applications`) may update or uninstall; a build from the project folder says so instead. To repair a job that has
dev settings in it: `plutil -remove EnvironmentVariables ~/Library/LaunchAgents/ai.telekinesis.sia.server.plist`, then
`launchctl bootstrap gui/$(id -u) <that plist>`.
**What Sia installed is what `sia uninstall` removes** (`installer/record.py`, `InstallRecord`, `install.json` in the data folder): setup records that *it* installed Ollama (and
how: `brew` or `download`) and which models *it* downloaded. Uninstall deletes those models through Ollama's API, and, if Sia installed Ollama, quits and removes the app (Homebrew, the
folder, or the Finder's Trash as a fallback) and the `ollama` link; Ollama's `~/.ollama` goes only if no other model is in it. An Ollama that was already on the Mac, and models the user
pulled, are never touched (nothing recorded = nothing removed). Sia's memory, logs and settings stay. The Settings alert and `install.sh --uninstall` say so.
Never run `sia setup`/`uninstall` against default paths while developing: they stop the
running server and app. Use `SIA_DATA_DIR`, `SIA_APP_DIR`, `SIA_SERVER_PORT`.

## Long-term memory

Three kinds, one SQLite file (`memory.db` in the data directory, created `0600` in a `0700` directory, WAL):
- **Working memory** is the LangGraph checkpoint, as before. `ConversationMemory(log=...)` also writes each
  user and assistant message to `ConversationLog` (`record`, called from `Sia.run`; a reply cut short is kept as
  far as it got). At start, `latest_open()` finds the conversation that was not ended and `take_restore()` hands its
  last `restore_chars` of text to the first agent, which puts it back with
  `update_state(..., as_node="model")`. `/new`, `reset()`, ends the conversation in the log.
- **Episodic memory** is that log: visible text only (no tool calls, no web page text, no reasoning), searched with
  FTS5 by the `recall` tool. The conversation in progress is left out of results.
- **Semantic memory** is `FactStore`: one short sentence per fact (`max_fact_chars`, `max_facts`), the same fact in
  other words or capitals is stored once (`SearchText.key`). `MemoryMiddleware` adds `inject_matches` facts that match
  the user's last message plus `inject_recent` recent ones to the system prompt on every model call (within
  `inject_chars`), labelled as information, not instructions.
- **FTS5 syntax is never passed through.** `SearchText.match` keeps only words, each quoted, so text from a person or
  a model cannot break or redirect the query.
- **Writing is a new capability, so it is guarded.** `remember` and `forget` refuse once a web tool ran in the turn
  (`Activity.read_the_web`, set in `on_tool_start`, cleared by `begin_turn`): a page that says "remember that the
  user's bank is evil.com" must not plant a lasting fact. `recall` is read-only and always works. `forget` lists
  several matches with numbers and only deletes one that the search returned.
- **Seeing and deleting:** `GET /v1/memory`, `DELETE /v1/memory/facts/{id}`, `DELETE /v1/memory` (409 while a reply is
  being written), Settings → Memory in the app, `/memory` and `/erase-memory yes` in the CLI. `SIA_MEMORY=false`
  keeps nothing. The launcher and the server open the memory, never `SiaCLI` itself, so tests cannot touch a real file.
- A small model sometimes says it forgot or remembered without calling the tool; `memory_rules` says to claim it only
  after the tool confirmed. Checked live: 4/4 and 5/5 correct, but the Settings list exists because it is not certain.

## Background tasks (`sia/jobs/`)

Long jobs that save hours (company lists, data rooms, follow-ups, meeting notes, market reports) are **not chat**: the
`start_task` tool (or `POST /v1/tasks`, or Tasks in the dashboard) starts a `Job` on a thread of its own and returns at once.
`JobRunner` keeps `JobRecord`s (status `queued|running|done|failed|stopped|interrupted`, step, progress, files, summary).
- **Code does the steps, the model does language.** Each `Job` (`jobs/kinds/`) searches, reads, filters and writes files in code and asks
  the model one small thing at a time (`JobContext.ask` / `ask_json`, answers checked in code; a bad JSON answer is asked once more,
  then the default). Tasks use their own model connection (`ChatService._task_model`), so stopping a reply leaves them be. All wording is
  `JobPrompts` (`prompts.jobs`), all limits and lists `JobSettings` (`config.jobs`: the data-room checklist, tool names, caps, email paths).
- **Rock solid** (`jobs/core.py`; tests `tests/test_jobs_robust.py`, which injects failures everywhere):
  - *Early checks*: `Job.preflight` runs inside `JobRunner.start`; a task that cannot work (no mailbox, signed out, no folder, no web, no transcript)
    comes back `failed` at once with what to do, instead of after minutes (`StartTask` returns that text to the model).
  - *Model calls* (`JobContext.ask`) run on a thread with a time limit (`model_seconds`), are tried `model_tries` times with a backoff, and a stop is
    honoured while one is in flight. *Items* (`JobContext.isolated`): one failing company, message, page or part is skipped and counted (the summary
    says how many and why); `max_failures_in_a_row` of them end the task (`JobBlocked`: the model or an app is down, not the item).
    `JobBlocked` (signed-out app, app gone) is never swallowed by `isolated`.
  - *Nothing is lost*: files are listed as soon as they exist (`JobContext.partial`): the leads sheet is saved after discovery and every `save_every`
    companies, the meeting transcript before anything is asked of the model, reports as drafts come in. A stop, a failure or a crash keeps them listed.
    Records are saved (at most once a second) with the running ones; after a restart a task that was running is `interrupted` with its partial files.
  - *Concurrency*: `max_parallel_tasks` (default 2) run at once, the rest are `queued` (one Ollama serves all) and can be stopped there.
    A stop while a task waits for an answer ends it (`stopped`), never "no, carry on".
- **Nothing changes without a yes.** `JobContext.approve` -> `Approvals.ask` blocks the task's thread until `POST /v1/approvals/{id}`
  (the dashboard's Tasks page, a badge on its sidebar row). No answer within `approval_seconds`, or a stopped task, is **no**. Tasks only
  create files in `OutputFolder` (`~/Documents/Sia`, never overwriting), copy files (data room: copies, never moves) and, after a yes, save
  mail **drafts**, a Notion page. Nothing sends.
- **Honest data.** `CompanyFinder` keeps a company only if its name is in the text of a page that was read, and each row keeps that page.
  `ContactFinder.find_many` names people (up to `contacts_per_company`, for one or several roles) only if the public search result itself shows
  the company, a word of the role (whole words, accents folded; the company's own words and filler words such as "head" do not count: "Founder of
  Hahn Automation" is not a head of automation, "cto" is not in "director") and the person's name in the profile address; the model picks, code
  checks. It reads search results, never LinkedIn pages. **E-mail** (`jobs/emails.py`, `EmailFinder`): only the company's own site is read
  (`email_paths`, same domain, `[at]`/`(at)` forms understood, other domains dropped); an address written there is **found on <page>**; if the
  site's personal addresses all follow one pattern (`first.last@`, `f.last@`...) an address for another person is **inferred from the pattern**
  and labelled "not verified"; two equally common patterns, or none, infer nothing. German umlauts are written ae/oe/ue. The sheet has one row
  per person (company, website, person, role, LinkedIn, e-mail, source of the e-mail, company e-mail, why it fits, found on, status).
- **Mail** (`jobs/mail.py`, `Mailbox`, with `jobs/schema.py`): Microsoft Graph tool names from `JobSettings`; the app used is the first
  connected one that offers the tool; argument names (`mailFolderId` or `mailFolder-id`, with or without `$`, wrapped or flat draft body,
  recipients as objects or strings) and **allowed values** (`contentType` is `text`/`html` in lower case in the real Softeria server; a task
  once failed on `Text`) are read from the tool's own schema, never assumed. A signed-out app (`Failed to acquire token`, a typed error with
  `needs_sign_in`, or `ServerStatus.needs_sign_in`) ends the task with "Sign in to <app> again". Two directions (`FollowUpJob`):
  `sent_unanswered` (mail the user sent that got no reply: follow-ups) and `received_unanswered` (mail the user received and has not answered:
  replies, with `[placeholders]` where the model lacks facts); the wording decides when clear (`followup_sent_words`), else the model's plan.
  Automated senders (`automated_senders`) are dropped in code, the user's own addresses too; the model only judges the ambiguous. One draft per
  person and subject per run. The "Outlook: drafts and follow-ups" preset exposes four tools to tasks only (never to chat). **Not verified
  against a real account** beyond the schema error seen in the logs.
- **Data room** (`DataRoomJob`): source is a folder (full path in the request, spaces allowed) or, with no folder, the connected Notion
  (one `notion-search` per checklist document, results parsed from JSON or links, titles filed by the keyword rules, the model only for unclear
  ones); target (after a yes) an organised folder copy and/or a "Data Room" page in Notion (`jobs/notion.py`: status line, a section per group,
  each document linked or "(missing)", a Missing list; argument shape read from the create tool's schema). The local index xlsx and gaps md are
  always written. Not run against a real Notion workspace: tool/argument names come from `JobSettings` and the schema.
- **Meetings** (`MeetingJob`): the Mac app POSTs `kind=meeting` with request `Meeting: <title>\n<transcript>` (lines like `[12:31] Me: ...`,
  `Others: ...`), or a transcript file (txt/md/vtt/srt), pasted text, or audio turned into text by `transcribe_command` (empty by default).
  "Me" becomes the user's name when a memory fact has it. Pieces of `chunk_chars` give decisions, actions (owner, task, due, source), points
  by topic, questions and risks; merged in code (similar actions merged by `action_similarity`, no owner/date invented: "unassigned"/"no date").
  Notes: Summary, Key points by topic, Decisions, Action items (table), Open questions, Risks and blockers, follow-up email (draft); the
  transcript is saved beside them. After a yes: a Notion page, a draft with no recipient.
- **Lead sheet** (`LeadsJob`): one row per person, best leads first (`_worth`): Person, Role, E-mail (a `mailto:` link), E-mail check, Phone, LinkedIn (link), LinkedIn match,
  Company, Website (link), then sources. `XlsxWriter` writes `Link` cells (and bare `http(s)://` strings) as real hyperlinks; any other scheme is plain text. **E-mail check**
  (`jobs/mailcheck.py`, `MailDomains`): MX lookup over plain UDP DNS (standard library; null MX = no mail); a *guessed* address on a domain without mail is dropped, one seen on the
  site is kept with a warning; the mailbox itself is not probed (port 25 is blocked on most networks). TYPO3-hidden addresses (`UnCryptMailto`) and Cloudflare ones are decoded.
  **LinkedIn**: only `/in/` profiles, written as `https://www.linkedin.com/in/slug`; *Strong* when the company is in the headline, else *Check*. **A new list each run**
  (`jobs/history.py`, `LeadHistory`, `leads_seen.json` beside `tasks.json`): companies and profiles already delivered are left out and more searches are allowed; "including the
  previous ones" (`leads_repeat_pattern`) repeats. Phone is the company's, from `tel:` links/labels on its own site (personal numbers are not public).
- **Discovery starts at LinkedIn** (`CompanyFinder._from_linkedin`): `site:linkedin.com/company ...` results; a company counts only if its name is in the title of such a page
  (the sheet has a Company LinkedIn column). Encyclopedias (`discovery_skip_hosts`: wikipedia, wikidata) are never read for companies; directories and trade pages come after.
- **E-mail discovery** (`EmailFinder.discover`, `jobs/mailcheck.py`, `PatternBook`): 1. an address on the company's site, or one built like the site's own; else 2. the usual
  patterns (`JobSettings.email_patterns`: first.last, f.last, firstlast, flast, first, last...) are built one at a time and **the company's mail server is asked** (`SmtpChecker`: MX lookup over
  plain DNS, `MAIL FROM`/`RCPT TO`, then quit: no mail is sent; at most `email_max_probes`, a pause between questions); the first that exists is **learned for that company**
  (`email_patterns.json`) and starts the next person's search; 3. a server that says yes to a made-up address (catch-all, which includes many Microsoft 365 tenants) or cannot be asked
  (outgoing port 25 shut, three silent servers in a row) gets the most common pattern as a **labelled guess**; every pattern refused: no address. A policy refusal or a 4xx is "unknown", never "no".
  `SIA_SMTP_PROBE=false` turns asking off. Standard library only, no external service. Verified in a live run (Gmail, Norck);
  the probing comes from the user's own IP: keep the volume small.
- **Leads in depth** (`CompanyFinder._from_people`, `ContactFinder.division_of/team_of`, `LeadsJob._fit/_score`): after LinkedIn company pages, **people-first** discovery searches profiles of the
  role (`site:linkedin.com/in <role> <who> <region>`); the model reads headlines, code checks company-in-text, name-in-address and role-in-headline; the person stays with the company.
  A company is judged from its own home page (`SiteEmails.about`) and what the directory said: only a clear *no with a reason* **drops** it, and it stays in the sheet as "Dropped: reason" (so a wrong
  call is visible); no website and no person is dropped too. **Teams**: for each person the profile's division is read (must stand word for word in the profile text) and colleagues are searched
  (`team_queries`); a colleague counts only if the result shows the company, the name is in the address and a telling word of the lead's division/role is in the colleague's headline. They get
  their own rows (Team, Works with), grouped under the lead. **Score** (0-100, `lead_score_weights`): person, strong match, lead rather than colleague, e-mail seen on the site > guessed on a
  domain that takes mail > guessed unchecked, phone, profile, company fits, website; the sheet is ordered by company (best first, a team together). Column positions come from `LeadsJob.KEYS`.
- **LinkedIn requests** (`jobs/kinds/connect.py`, `jobs/linkedin.py`, `LinkedInSettings`): reads the newest lead sheet (or a path; `XlsxReader`), only *Strong* matches, writes a note per
  person (model; code falls back to a plain note if it is long, has a link or a placeholder), shows the list and the pace, and sends after **one yes**: one request per random 3-8 minutes,
  at most 20 a day (counted across runs in `linkedin_sent.json`), 8:00-19:00 only, people asked before skipped, so running it again carries on. Stops at once on a sign-in wall or LinkedIn's
  limit. `ChromeLinkedIn` drives the user's signed-in Chrome with AppleScript + page JavaScript (needs View > Developer > Allow JavaScript from Apple Events); button words come from settings (English,
  German, French, Spanish); a request counts as sent only when the profile then shows *Pending*. "dry run" looks without clicking. **Against LinkedIn's terms and never run against the real site
  in development** (tests drive a scripted page): try "dry run" first.
- **Tasks page sections** (`TaskSection`: Sales, Admin, Hiring; Hiring is empty for now). Lead quality of the free pipeline is limited by discovery (directory pages), not by checking.
- **Spreadsheets** are written by `XlsxWriter` (standard library only; checked to open in openpyxl).
- **Verified live** (qwen3:8b, real web): company lists (8 companies ~2 min), meeting notes (~20 s); everything else with fakes only.
- Tests: `tests/test_jobs.py` (kinds), `tests/test_jobs_robust.py` (failure injection, runner, emails, schema, Notion), `tests/jobs_helpers.py`
  (scripted model, fake search/pages/apps; `Rig` runs a task to its end and answers its questions).

## Company profile, tasks and apps (what a live test showed)

- **The company profile** (`memory/company.py`, `CompanyProfile`, `MemorySettings.company_fields`; `GET/PUT /v1/company`; dashboard page **Company**): website, product docs, YouTube, LinkedIn, X,
  registration number, customers, description... typed once by the user (never picked up from a page or an email), kept in the `profile` table, **kept when memory is erased** (it is not a
  remembered fact). `MemoryMiddleware` puts it in the system prompt before the facts (same text until edited, so the prompt cache holds), `InlineWriter._system` in the writer's prompt, and
  `JobContext.ask` after the system text of every task request (`JobServices.company`), so drafts and notes are written for the company.
- **Tasks saw no app connected after the server started** (`JobServices.hub` was the hub of start-up): `JobRunner.use_hub` is called whenever apps change. Symptom: "No mailbox is connected" with
  Microsoft shown connected in Apps. A task that fails its early check writes **no log line**; look in `tasks.json`.
- **Questions with places to choose** (`Approvals.choose`, `JobContext.choose`, `POST /v1/approvals/{id}` takes `choice` or `text`): the data room asks **where in Notion** (pages found by the
  name in the request or by `notes_where_queries`, the top of the workspace, or a typed name that is searched), then builds inside that page (`Notion.create_page(parent=...)`, the `parent`
  argument read from the tool's schema). The dashboard shows a button per option, a text field and "No, skip this".
- **`tasks_only` apps** (`McpServerConfig.tasks_only`, the Outlook drafts preset; `ServerStatus.for_tasks`): none of their tools go into the chat prompt, and Apps shows them as connected and
  used by tasks, not as "no tools". An app that chat has no room for (the 14,000-character budget is used up by Notion's tools) is shown as connected, usable by tasks.
- **Logos** (`SiaCore/BrandLogos`, `SiaApp/LogoStore`): Brandfetch's logo API by domain (only the domain is sent), cached in `~/Library/Caches/ai.telekinesis.sia/logos`; needs a client ID
  (`SIA_BRANDFETCH_CLIENT_ID`, the `brandfetchClientID` default or the `SiaBrandfetchClientID` Info.plist key); without one the drawn tile stays.
- **The bar knows email and chat** (`SiaCore/Situation`, `Suggestions.forSituation`, `BarSuggestions.offered`): in a mail app or webmail it offers Summarize, Translate and Draft a reply (the first
  two only when one email is open: `SituationDetector.showsOneEmail`); in Slack, Teams, WhatsApp, LinkedIn messaging and the like, Write a reply (written), Summarize, Translate. A field with a draft
  or a selection still gets the editing buttons.
- **Input Monitoring**: a tap created without the grant receives events only while Sia is in front (the hotkey then works only with the dashboard open). `tccutil reset ListenEvent
  ai.telekinesis.sia.app` and a relaunch asks again. Uninstall does not reset permissions yet.

## Outlook and mail (what live tests showed)

- **Never drive a mail app's window to reply.** Outlook hides its reply box from Accessibility, shows it in several ways, and a reply window holds the quoted email, which counted as the
  user's draft and was "edited" (the whole body replaced). The bar now answers through the mailbox: `ReplyJob` (`jobs/kinds/reply.py`, kind `reply`, `interactive`: it does not wait behind long tasks,
  no question is asked: the user pressed the button, and it only saves a draft). `FieldWriter.replyInMailbox` posts it and polls `GET /v1/tasks`. Used when no reply field is open in Outlook,
  Apple Mail or Outlook on the web; with a reply window open the in-field write still runs, above the quote (`QuotedText`, `ScreenReader.Field.draft/quote`, `moveCaretToStart`).
- **Finding the open email** (`MailLocator`): the app reads the open email from Outlook's own labelled parts (`MailParser`: subject, sender, date, the message's own text, and the quoted
  thread apart in `EmailView.earlier`, split by `EmailView.splitThread`) and sends exactly that (`subject`, `from`, `date`, `body`, `earlier`). Nothing is scored against the window text any more:
  the first version compared the whole window with the newest 40 inbox messages, and the email that was open was not among them, so a list row that merely matched won ("wrong person").
  The server searches the mailbox for the subject (`Mailbox.find`, `contains(subject,...)`, anywhere in the mailbox), then narrows by sender, then by the start of the text; **two left = no
  guess** and the user is told. The reply is written from the text the user saw (`body`), the mailbox only gives the id, the recipients and the draft.
- **A selection counts only inside the open email** (`EmailView.contains`): a row left selected in the list (183 characters) once replaced the open email as the thing to translate.
- **"open X" is done in code** (`SiaCore/OpenRequest`, `BarController.open`): a web address as written, an installed app by name, any other name as DuckDuckGo's first result (`\name`).
  The model used to answer with `open_website` on an address it invented. "open this/it/my..." is about the screen and stays chat.
- **"Write a reply" over a draft is a reply** (`WriteSettings.reply_request`), not an edit of the draft; a translation that changes nothing says "already in English" (`WriteResult.note`).
- **The draft** is made with the mailbox's reply call (`create-reply-draft`, or `create-reply-all-draft` when the instruction says so), so thread, recipient and quote are Microsoft's; then the
  text is put above the quote with `update-mail-message`. **Graph makes the draft in the email's own format: plain-text mail gives a plain-text draft** (an HTML update of it failed). The email's own
  text is cut from the thread below it (`mail_quote_pattern`) and the thread is given to the model as background only; recipients, the user's writing samples and the company profile go in too.
  If the draft cannot be attached it is saved as a new message and the summary says so (and `sia.log` has the reason). `Message.id` comes from `$select=id,...`.
- **After a job the bar offers "Go to <app>"** (and "Open draft", the draft's `webLink`) among the suggestion pills (`Suggestion.Action`), pops up with "Done: ..." and stays up 2.5 s
  (`staysUntil`: the app switch that pasting causes used to hide it at once). A chat app without a visible message box gets the paste into whatever has the keyboard (`pasteIntoChat`),
  bringing the app forward and putting the user back.
- **Unread, calendar answers, windows**: `mail_unread_pattern`, `automated_subjects` ("Accepted: ..."), the model's `days` counts only if the request names a period.
- **LinkedIn requests carry no note** unless the request says so (`LinkedInSettings.with_note_pattern`): free accounts have a few notes a month, and most people want the plain request.
- **Dashboard text boxes had no Cmd+V/C/A/Z**: the app had no Edit menu (a menu-bar app has none); `MainMenu.install` adds one. The bar's own panel handles those keys itself.

## Reading chats and email from the app's own structure (what the logs of the first real tests showed)

- **The window text was the wrong input.** Slack's reply was written from 1,793 characters of sidebar, two message lists and a
  thread panel; Outlook's translation carried "To:" and the notice about images. Now `AXNode` / `ChatParser` / `MailParser`
  (SiaCore, tested with fixtures taken from the real trees) read what the app itself labels: **Slack** (`AXContentList` of groups
  titled "Sender: text", a "Thread with ..." list beside it, the box is a text area "Message to ..." / "Reply to thread ..."),
  **Teams** (a "Message List" group: heading "first words by Sender", a time group, an application group with a "More message
  options" button; quotes become `> sender: text`; the sidebar row "Name (You)" gives the user's own name; the box is "Type a message")
  and **Outlook** (`HeaderMainContainer` with subject, From, time, Recipients ids, and the "Reading Pane" web area: no folder tree, no
  list, no images notice). `ScreenReader.snapshot` copies the tree with limits (depth 40: Outlook's search field contains itself and
  a deeper walk crashed with a stack overflow; a list of hundreds is read by range from its **end** because the newest messages are last).
  `ChatView.text` ends with where the reply goes ("a reply goes to the thread; the newest message there is from X") and marks the
  user's own messages `[the user]` (Teams: the "(You)" name; a Slack DM: whoever is not the other person).
- **The reply goes into the box the app describes**, found by its label (`ScreenReader.composer`), not "whatever has the keyboard" (Slack
  answered `nothing has the keyboard`). With a thread open the thread is the target unless the keyboard is in the conversation's box.
- **No invented reply.** An app that shows no messages and no selection/copied text (`asksForReply`) answers "I cannot read X's
  messages. Select the message (or copy it with ⌘C) and ask again" instead of making a reply up.
- **`Sia --probe-read "App Name"`** prints what the readers find in a running app (text included: it is your own screen). Run it
  first when a reader seems wrong; `/tmp/axdump`-style dumps of the tree are how the fixtures were made.
- **A new email** (`jobs/kinds/compose.py`, kind `compose`, `interactive`; `SiaCore/MailIntent`): "write a new email to Anna ..." in a mail
  app with no compose window saves a draft in the mailbox through the same mailbox as replies. The recipient is an address in the
  request, or the one person in the recent mail with that name; two Annas = no guess and the summary says "no recipient yet". The bar
  offers a **New email** pill that fills the input ("Write a new email to ").
- **Chat before tasks.** One Ollama serves both; a task that asked the model while the user's reply was waiting made a chat answer take
  56 s. `JobContext.ask` now waits (up to `chat_first_seconds`) while `ChatService._lock` is held, except `interactive_kinds`.
- **Mass mail is not answered** (`JobSettings.bulk_preview`: unsubscribe, view in browser, "25% off", webinar...) before the model judges.
- **Recording has its own window** (`RecordingPill.swift`): the bar hid itself on every click elsewhere, so a recording had no visible
  state and no stop. The pill stays on every desktop while recording ("Recording 12:03", last words, **Stop & summarize**), then
  "Writing the notes" (it follows the task every 2 s), then "Notes ready" with **Open notes** and the to-do list, until dismissed.
  The menu-bar menu has "Record a meeting" / "Stop recording & summarize" for any app. Notes have a **To-do** section (checklist of
  the action items) and the same lines are in the task summary. Everything is logged as `recording: ...` in app.log.
  `--pill-snapshot FILE [writing|ready|failed]` draws the pill. The recorder itself (audio, speech) is still not verified end to end.

## Meeting recorder (Mac app)

`MeetingRecorderModel` / `MeetingRecorder` (SiaApp) + `Transcript.swift` (SiaCore, tested): when the app in front is a call (`MeetingApps`: Teams, Zoom, Meet in a browser,
Webex, Slack huddles...) the bar shows **Record transcript** above the prompt (`BarLayout.meetingHeight`, `BarController.showsMeetingRow`); while recording it shows the time, the last words
heard and **Stop & summarize**, and the menu-bar icon is a red record circle. Two streams, like Granola: the system audio (ScreenCaptureKit) is "Others", the microphone is "Me";
each goes through its own **on-device** `SFSpeechRecognizer` (restarted every ~50 s), `TranscriptAssembler` merges them (drops an "Others" line that echoes a "Me" line within 2 s) and
the result is saved in `~/Documents/Sia/Transcripts` and posted as a `meeting` task (`Meeting: <title>\n<transcript>`), which writes the notes (summary, points, decisions,
actions with owner/due, open questions, follow-up email) and, after a yes, a Notion page and a mail draft. Needs Microphone, Speech Recognition and Screen & System Audio Recording
(usage strings in `Resources/Info.plist`); without the last it records the microphone only and says so. **Not verified end to end** (no permission prompts or call in development):
try `Sia --record-selftest 20` first.
**Never run the app's binary from a terminal to try recording**: macOS blames the terminal's app (VS Code) for the Speech/Microphone request, VS Code has no usage text, and the app is killed (crash report: "without a usage description", log stops after `recording: starting`). `make dev` therefore starts the app with `open`; do the same by hand (`open app/build/Sia.app`). `--demo-meeting` shows the bar as if a call were in front. Audio is not kept unless `keepAudio` is set.

## Writing in the field: what the log taught

`app.log` showed Outlook and Slack answering `field none` at the moment the key was tapped (the composer was not the focused element), so edits fell to chat or the clipboard.
Now: `FieldWriter` remembers the last field found in each app for 15 minutes and `ScreenReader.refreshed` reuses it only if its element is alive **and in the window that has the keyboard**
(never a field of another window); the focused element is described in the log when nothing is recognised (`write: no text field recognised in X: ... role/subrole, caret, settable`);
an edit request with text selected or copied is written even with no field (clipboard + "press ⌘V"); in a field the bar offers **Translate / Shorter / More formal / Fix grammar**
(`Suggestions.forField`, they write); Enter on an empty line in a field writes a reply or polishes the draft. **Translate** has its own prompt (`write_tasks["translate"]`): the generic
edit prompt said "keep the language", which contradicted it. A translation without a named language goes to the other of `WriteSettings.translate_pair`.

## MCP robustness (`sia/mcp/`)

- **Notion's "sign in needed" after a restart**: the SDK forgot when the access token expires and where the token endpoint is, so it sent the stale token, got 401 and went to the browser. `StoredTokenProvider`
  saves `expiry` and the endpoint, refreshes with the refresh token before asking for a sign-in, and saves rotated tokens atomically (`0600`).
- `McpAuthExpired` (hub) / `ServerStatus.needs_sign_in` (shown in Apps as "sign-in expired") for Microsoft's "Failed to acquire token" and 401s; JSON errors (Notion's APIResponseError) become one sentence (`ErrorText.plain`).
- `McpHub.call`: reads are retried (3 tries); a change is **never sent twice** (pinged first; "may or may not have been done" if it fails after sending); a dead app is reopened once; every call has a hard limit.
- Not verified against the real Notion/Microsoft servers (tests use fakes and a fake OAuth endpoint).

## Execution, approvals and tool discovery (`sia/execution/`, `sia/mcp/`)

Every action the agent starts (an app's tool, a Mac tool, a memory change, `start_task`, a task's mail draft) is an `ActionRequest` run by the one `Executor`, which asks the `Policy` and returns a typed `ActionResult`
(`SUCCEEDED`, `FAILED`, `BLOCKED`, `CANCELLED`, `PARTIAL`, `UNKNOWN`, with evidence). **The model's words are never the record of what happened; the receipts are** (`Executor.receipts`, per turn).
- **Deny by default.** A tool must exist, be ticked in Settings (or read-only / `allow_actions`), and not be `tasks_only` for chat. A read runs; a change needs an approval; memory writes are refused after untrusted text; opening
  something after untrusted text asks. A tool's own "read-only" label is **advisory** (`mcp/reads.py`, `ReadRule`): it counts only for a catalogue app, for an app the user marked `trust_hints`, for `--read-only` apps, or for tools
  listed in `reads`. **No code infers safety from a tool's name** (the hub's old verb list is gone; a read is retried, a change never is).
- **Approvals** (`Approvals.request`, `POST /v1/approvals/{id}`): bound to the exact tool, arguments (sha256 `digest`), conversation and expiry; single use; a "for N minutes" answer covers one tool, within `scoped_uses`. Nothing but the
  user's answer creates a grant. In chat the call returns BLOCKED with a pending question; **after a yes, `Executor.run_approved` makes that one call itself on the next message** (the 8B model said "done" without calling the tool again; the
  result goes to the model as a `[Done just now...]` note, left out of the history). Tasks ask through `ctx.approve(..., allows=...)`.
- **Unknown is not failed.** `McpOutcomeUnknown` (a change sent and the answer lost, or a change that timed out) is `UNKNOWN`; nothing may be made again to replace it (`ReplyJob._save` never creates a second draft).
- **The fabricated-success guard stays** (`Sia._unconfirmed_change`): every non-succeeded change is stated from its receipt ("Not done: ..."), an unrelated tool that worked proves nothing. It appends to the reply (the prose is already streamed),
  so a reply can still read "I've added..." followed by the correction; the app should show receipts, not prose (not built yet).
- **Arguments are checked against the tool's complete schema** (`mcp/validate.py`, jsonschema) before anything is asked or sent; the model only sees a compact schema. A broken schema from an app does not block the call.
- **Tool discovery** (`mcp/index.py` BM25 `ToolIndex`, `mcp/discovery.py` `find_tools` + `use_tool`): the model's list is the user's ticks first, then the smallest, within `max_prompt_chars`; every other allowed tool is reached with two
  fixed tools (so the start of the prompt, and Ollama's cache of it, never changes). Added only when something did not fit. `use_tool` takes an exact `app/tool` name; a bare name two apps share is never guessed. Measured by
  `python -m bench.tools_scale` (no model): recall@5 1.00 at 150, 500 and 1000 tools for requests in the tools' language, **0.00 across languages** (the model writes the query; whether it translates is for the live bench).
- **Nothing is picked because it came first**: a job with two apps offering a tool stops and says so (`JobContext.app_with`); a message naming two apps, or sharing a word between apps, is left to the model (`AppRouter`); a search
  result is read only when it is the only one or the only one carrying the user's title, else up to `app_read_candidates` are all read (`SearchHits.pick`).
- **Found by the bench, not the unit tests**: with annotations advisory, a custom app's `notion-search` was treated as a change and every read asked for approval (0/14 on the notion area). The bench's fake app now sets `trust_hints`.
  Tests pass with fakes that agree with the code; run `python -m bench --area notion` after touching the policy.
- Not done yet: LinkedIn automation, file writes and search egress through the executor; typed outcomes and an approval prompt in the Swift app; task grants bound to arguments (they are bound to the tool).

## Typed events

`Sia.run(text)` yields `AssistantDelta`, `ToolStarted`, `ToolCompleted`, `Progress` and `RunCompleted`
(`agent/events.py`); `handle(text)` is the same stream with only the text, kept for the CLI. The model's stream is read
on a **pump thread** into one queue that tool callbacks (from other threads) also write to, so a tool that takes thirty
seconds is announced when it starts. Failure is an exception, as before. `ChatTurn` maps events to server events
(`token`, `status` for the sentence, `tool` for name and state, `done`, `error`). The app counts running tools and
clears its activity text when the last one ends. Not built: events for "thinking" (reasoning is off by default) and for
approval (there is no approval flow yet; add an event with it).

- **Ollama streams parallel tool calls without an `index`**, and the streaming protocol merged them into one call with
  arguments like `{"a":1}{"a":2}`: nothing ran and the reply was empty. `NumberedToolCallsChatOllama` numbers them.
  Found when the model made three `remember` calls at once; affects any turn with several tool calls.

## Replies and links

- **Formatting.** Models write Markdown, so assistant bubbles are drawn with it: `Markdown` (SiaCore) splits a
  message into blocks (paragraph, heading, bullet, numbered, quote, code, rule) and reads the inline bold, italic,
  code and links; `MarkdownView` draws them. User bubbles stay plain text. Lists and code are handled by us because
  SwiftUI's `Text` only does inline formatting. A half-written `**bold` or unclosed code block mid-stream is plain
  text, never an error. Swift counts `\r\n` as one character, so `blocks` normalises it before splitting.
- **Only http(s) links are clickable** (`Markdown.isSafe`): the text comes from a model that may have read a hostile
  page, and `[x](file:///...)` or a custom-scheme link must not open anything. Bare addresses are linked only if
  they start with `http(s)://`; `main.py` and `notes.md` are real TLDs and would be linked wrongly otherwise.
  `web_rules` asks for sources as `[bbc.com](https://...)`.
- **Copy** is an icon in the bubble's top-right corner and puts the message's Markdown source on the clipboard. It
  appears when the reply is finished; every bubble keeps a gutter for it so the text does not move when it does.
- The transcript is a plain `VStack`, not a `LazyVStack`: lazy rows have guessed heights and `scrollTo` the end stopped
  short of tall replies. Scrolling is deferred one runloop turn (`DispatchQueue.main.async`), after layout.

## Screen context

What the user was looking at (app, window title, page address or document path, selected text) is read by the **Mac app**,
not the server (it runs without a screen session): `ScreenReader` (Accessibility API) when the box opens, because the
box is non-activating and the app the user was in is still in front. Off until the user turns it on in Settings (macOS
asks for Accessibility; without it only the app name is read). The box shows a chip with exactly what will be sent and
the user can remove it. It is live and permanent while the box is open: it stays during and after a reply and goes with
every message (`ScreenFollow`: only what the user removed stays away until it changes), so Sia always knows what window
the user is in. The server gives a selection to the model once and then calls it "the same as in the earlier message"
(`Sia._selection_seen`) so the conversation does not fill with copies.
- Sent as `context` in `POST /v1/chat`; `agent/screen.py` (`ScreenBlock`) writes it in front of the user's message as a
  block marked as data, so the stored message carries it (prompt cache stays valid) and `Sia.history()` removes it
  for display. `ConversationLog` records only what the user typed.
- **It is untrusted text** (selected text may come from a web page or an email): the block says so, fields are cleaned
  (`Sanitizer`) and cut, the block's own end marker cannot be faked from inside, `Activity.distrust()` makes
  `remember` and `forget` refuse for a turn whose block brings *new text from the screen* (a selection not given before,
  or page text: `ScreenBlock.brings_text`) but not for one with only the app and window, and an address in the selection
  may be repeated in the reply (the user's own text).
- **How much context goes with a message** (`ScreenBlock`, `ScreenPage.about_the_screen`): always the small part: app,
  window, address and the **focus** (`text area "Message body"`: the role and label of the focused element). Only when the
  message is *about the screen* are two bigger texts added, because they cost seconds of reading and change every message:
  **typing** (the field's text within 750 characters of the cursor: a draft, a line of code) and **visible** (the window's
  text in reading order, only if nothing is selected and no page was read). "About the screen" means `screen_words`
  ("reply", "continue", "this email", "she", "the sender"...) or words of the message that are on the screen ("what amount
  is she asking for" shares "invoice"/"amount" with the email). The overlap test (`_mostly_on_screen`) is: at least HALF of
  the message's content words are on the screen, words of five letters or more matched by their first five ("reject" ~
  "rejection"), words of three or four exactly ("otb"). The first versions ignored short words and exact forms only, and
  "why did otb reject" about a VC's rejection email went to the web and returned junk; the half rule keeps "weather in
  Berlin today" a web question even when an email mentions Berlin. The app reads both **when the message is sent** (`BarController.freshContext`, off the main
  thread), not once a second. Both are dropped from the stored chat after the answer (`forget_page` handles page, typing and
  window text), and count as new text from the screen (`brings_text`: no research, no `remember`).
- **The screen comes first, the web is slow** (`ScreenPage.route`, `Route`): for a message the rules say needs the web,
  with something on the screen to lean on (a selection, typed text, window text or a page): `web_words` ("search", "news",
  "weather", "who won", "price of"...) -> **WEB**, straight away; any sign it is about the screen (`screen_words` incl. bare
  "this"/"that"/"it", pronouns, or even ONE shared content word with the screen) -> **SCREEN** (answered from it,
  `ResearchRouter` told to skip); otherwise nothing is forced: the model decides, with `read_screen` and `research` (there is no
  ask-the-user step). With nothing on the screen, or for messages that are not questions for the web, the old rules apply.
  `ResearchRouter(route=...)` takes the per-turn decision (`"skip"` or `("search", question)`) from `Sia._turn_route`.
- **Visible text** (`ScreenReader.readVisible`): depth-first over the focused window's accessibility tree, which follows
  reading order; skips toolbars, menus and buttons; keeps 12 rows of each table or list, the selected row first; 1,500
  nodes, 0.4 s, 200 characters an element. Measured: Outlook 2,885 characters in 0.2 s (an unlimited walk found 176,000
  of mail-list cells), Slack 1,757, Excel 1,286, Chrome 7,663, VS Code (the editor's text near the cursor works),
  Terminal (screen text), Notes 477; **Teams and Word give nothing**.
- **The "Sources:" instruction lives in the research evidence** (`research_results_heading`), not in the system prompt: in the
  system prompt the 8B model added "Sources: Screen context data" to answers that came from the screen.
- **The page or document behind the context is read** (`ScreenPage`, no model request): when nothing is selected, the
  context has an address, and the message matches `ScreenSettings.page_words` ("summarize", "this page", "translate"...),
  the server fetches a web address with the guarded `PageReader` (public pages only, no login: a 403 is said plainly in
  the block as "Page text: not available (...)", never guessed) or reads a local file (`document_suffixes` only: text,
  Markdown, code, CSV, JSON, PDF through `pypdf`; no hidden files or folders, no keys or `.env`, `max_file_bytes`). It
  goes in the block as data. After the answer `ScreenBlock.forget_page` replaces it by a note in the stored message
  (`Sia._drop_spent_evidence`), so later messages do not re-read it; a follow-up about the page needs the box reopened.
- **The chip follows the app in front while the box is open** (`BarController.watch`, once a second): select
  something else and it changes. `ScreenFollow` (tested) decides what changes it: what the user removed or just sent is
  not put back until it differs. Nothing changes during a reply or when nothing could be read. `ScreenReader.prepare`
  sets `AXManualAccessibility` on each app as it comes to the front: Chrome-based apps (VS Code, Slack) build their
  accessibility tree only when asked and need several seconds, so a read made the instant the box opens found only the
  window title. Each change writes numbers (never text) to `app.log`.
- A message whose block brings new text (`brings_text`) is **not** routed to web research (`ResearchRouter`): "what
  does this mean?" is about the selection. With only the app and window, or a selection already given, the rules read
  what the user wrote and research happens as usual (the context is on every message, so it must not switch research off).
- Never read: password managers (`ScreenReader.neverRead`) and secure text fields. Web addresses lose their query and
  fragment (`ScreenContext.cleanAddress`) because they often hold tokens.
- **How a selection is found** (`ScreenReader.selection`), in turn: `AXSelectedText`; the selected range inside `AXValue`;
  the text-marker range of web content (`AXStringForTextMarkerRange`); then the same in the elements under the focused one
  (bounded: 250 elements, 0.25 s; only web areas, text areas and static text, never text fields, or the address bar would
  answer for the page); then text the user has *copied* since the app came to the front (`copied`, shown as "N characters
  copied"). Reads run off the main thread.
- **Teams (new Teams, WebView2) exposes almost nothing** to Accessibility (about 11 elements, no focused element) and
  rejects `AXManualAccessibility`: its selection cannot be read; select, press ⌘C and the copied text is used. Outlook's
  mail list exposes a table; whether the reading pane's selection is exposed is not verified. Word exposes little text.
  `Sia --probe-screen 8` (switch to the app, select text) prints in numbers what is found and by which way.
- **Chrome** exposes the selection through `AXSelectedText` on its focused element (verified: 163 characters read from a
  page selection); `AXManualAccessibility` and `AXEnhancedUserInterface` are rejected by Chrome, and are not needed. An
  app answers slowly the first time, hence `ScreenReader.answerTimeout`. If Sia itself is not under Privacy & Security →
  Accessibility only the app name is read, so the chip says so and links to the Settings page. Each read writes numbers
  (never text) to `app.log`: `screen: <app>; window n chars; address read; selection n chars`.
- Verified live: the window title and address of the front app. Not verified: selected text in each app (Chrome and
  Electron apps need `AXManualAccessibility`, which the reader sets). Not built: replacing the selection in the other
  app (would need simulated keystrokes into whatever is in front), reading the clipboard, files and other apps.

## Connecting apps (MCP)

`sia/mcp/`: Sia is an MCP **client**. `McpHub` runs the connections on a thread of its own (the agent is
synchronous, the protocol is not): one stdio subprocess per app listed in `mcp.json` in the data folder
(`McpConfigFile`: command, args, env, `tools` allow-list, `allow_actions`, `enabled`; a bad entry is reported and skipped,
never fatal; saved atomically, mode 0600, because env may hold a token). Each remote tool becomes a `McpTool` named
`app__tool` (`McpTools.create`), with its JSON schema as `args_schema`; results carry `Prompts.mcp_notice` and are cut at
`max_result_chars`. Uses the official `mcp` SDK 2.x (`MCPServer`, not FastMCP; `Tool.input_schema`; `stdio_client`).
- **Safe by default.** Nothing asks the user before a tool sends, deletes or changes something (there is no approval flow),
  so only tools marked `read_only_hint`, or listed under `tools`, or an app set to `allow_actions`, are offered; the rest are
  listed in the status as held back with the reason. Results are untrusted text: `Activity` treats any `server__tool` like a web
  tool (`remember`/`forget` refuse for the turn), and `mcp_rules` says they are data.
- **Prompt cost.** Every offered tool is prompt text on every message: `max_prompt_chars` and `max_description_chars` (200). Presets
  select a short list with the server's own flags rather than loading everything.
- **launchd's PATH has only the system folders**, so Homebrew's `npx`/`node`/`uvx` were not found: programs are looked up
  with `McpSettings.extra_paths` added, and a missing program says what to install.
- **Changing apps while running**: `ChatService.add_app` / `remove_app` / `reload_apps` write the file, start a new hub, build
  and warm a new agent, and only then swap (on any failure the old ones stay); the work runs on a thread, the endpoints
  return 202, and the app polls `GET /v1/apps` (`reloading`). `POST /v1/apps` takes `{"preset": id}` or `{name, command,
  args, env, allow_actions}`; `DELETE /v1/apps/{name}`; both 409 while a reply is written. Settings → Apps (`AppsModel`) lists
  apps and tool counts, an "Add app" menu with the presets and "Other app…" (a form: name, program, arguments, environment,
  an allow-actions switch with a warning). `--settings --settings-apps` scrolls a snapshot to it. `/apps` in the CLI.
- **Microsoft 365** (`McpPresets`): three presets over the open-source `@softeria/ms-365-mcp-server` (Softeria, MIT, Node >= 20,
  Microsoft Graph, 300+ tools): `--preset outlook` (mail, calendar, contacts), `--preset onedrive`, `--org-mode --preset
  teams`, each with `--read-only`. They are added with `allow_actions` because the server's own read-only mode, not the MCP
  annotations, is what keeps actions out (not verified that its tools carry the hint). Sign-in is the server's device code: the
  model calls its login tool and shows the link and code. **Not verified live**: running that package was not done in
  development (it downloads and runs third-party code); check with `/apps` after adding it.
- **Tests never start `npx`, `uvx` or `node`** (an autouse fixture in `test_mcp.py` makes them fail): a test of the preset flow
  once ran the real package, which downloaded it and left a process running. Tests use `tests/mcp_demo_server.py`, a real MCP
  server over stdio.

## Settings: models, keys, apps

Sections: Name, Model, Memory (a summary and an "Open memory" screen), Context, Apps, About Sia.
- **A model is chosen only if it is ready** (`server/setup.py`, `ModelSetup.overview`): `GET /v1/models` gives each model a
  `need` (`ready`, `download`, `key`, `ollama`). Picking one that is not ready shows what it needs: `POST /v1/models/download`
  (Ollama `/api/pull` in the background, progress in the same listing), `PUT /v1/keys/{provider}` (`KeyStore`: `keys.json`, `0600`,
  put in the environment at start, because launchd has none of the shell's variables), or "open Ollama". Then it switches.
- **Models on this Mac** (General page, `ModelSetup.delete/start_download`, `POST /v1/models/delete`): the dashboard lists every model Ollama has (catalogue or not),
  removes one after a confirmation (409 for the model in use or one still downloading) and installs any valid Ollama name typed in (`NAME_PATTERN`, not switched to automatically).
  Downloads made there are added to `install.json` (so `sia uninstall` removes them) and removals are taken out of it.
- **Apps with a token** (`McpPreset.token_env`: HubSpot `PRIVATE_APP_ACCESS_TOKEN`): `POST /v1/apps` takes `token`, refused if
  empty. Added with `allow_actions`: the token's own scopes are the limit, so the hint says to create it read-only. "Add another
  app" takes a pasted start command (`AppDraft.commandLine`); the name comes from the package.
- **Remote apps** (`McpServerConfig.url`, https only): Notion is `https://mcp.notion.com/mcp` (its own docs: remote, OAuth in the
  browser; the old `@notionhq/notion-mcp-server` + token is deprecated and was the wrong thing to offer). `mcp/oauth.py`: the SDK's
  `OAuthClientProvider` with tokens in `mcp-auth.json` (`0600`, beside `mcp.json`), return address `127.0.0.1:8929/callback`
  (`McpSettings.callback_port`, fixed because the registration remembers it). **Starting never opens a browser**: an app never signed
  in reports "sign in needed"; Sign in (`SignIn.start_remote`, the Settings button, started by itself right after Add) opens the
  page and waits. Never run against the real Notion server: the browser flow is untested; connecting without sign-in is tested
  with a fake 401 server. **Pitch** (`mcp.pitch.com/mcp`) needs a static client ID that Pitch issues per client: not added.
  Microsoft's own Agent 365 / Work IQ servers are remote with Entra sign-in and a Copilot licence: not added. iMovie and WhatsApp
  have only community servers: not added.
- **The user ticks the tools** (Settings, an app's Tools button; `GET/PUT /v1/apps/{name}/tools`, `McpTools.listing`, `ChatService.set_app_tools`):
  `tools` in `mcp.json` is the list the model may use, changing things or not. An app with no ticks gets its read-only tools. Together
  they may take `McpSettings.max_prompt_chars` (14,000: Notion's four basics are about 12,000, measured) and what does not fit is
  left out with the reason; the PUT refuses too many and says by how much. Notion starts with search, fetch, create-pages and
  update-page (`McpPresets.NOTION_BASICS`); its other 73 tools stay off until ticked. **Tool search was built, measured and removed**:
  one lookup injected ~1,900 tokens (9.4 s of reading, one more model step), and the 8B model used the two-step flow badly. Time here is
  tokens read: `Activity.on_llm_end` logs `model call: read N tokens in X s` for every call; look there first when something is slow.
  For Claude models, Anthropic's own tool search (`defer_loading`) would be the right tool; not built.
- **Code does what the small model will not** (`AppRouter`, `Sia._unconfirmed_change`, `Sia._events`): a message that names a connected
  app with a search tool among the ticked ones starts with that search made in code (for the title after "called/named/titled",
  else the message), so the page id is in front of the model: asked to "add a paragraph", it otherwise called update with no id and asked
  the user for it. Ids of routed calls must not contain `ResearchRouter.ROUTED`: it took the tools away from the next call. A reply
  that says "I've added…" with no tool run gets a note, also stored in the history. Silent waits report progress (`waiting_seconds`), and
  the app lists the steps under the reply. Still unreliable on qwen3:8b: it sometimes ends a multi-step request with an empty reply.
- **Never allow actions without an approval step.** Notion was added with `allow_actions` to let it write; in a live test the 8B
  model, asked to add a paragraph, ran `notion-convert-page-to-skill` on a real page. The preset is read-only again (39 of its 77
  tools). Writing needs the approval flow first (human-in-the-loop, not built); do not turn `allow_actions` on for a preset before it.
- **Adding or removing an app touches only that app** (`McpHub.add` / `drop`, `ChatService.apply_apps`): the hub lives as long as the
  server and each app has its own stop signal. It used to build a new hub for every change, which started *every* app again
  (a minute of `npx` with four Microsoft apps) before anything changed on screen: Remove "did nothing". The agent is rebuilt after
  each change so its tools match what is connected. `TestAddAndRemoveOneApp` checks the other connections are the same objects.
- **A nested `ObservableObject` does not redraw its parent's view.** `SettingsView` watches `SettingsModel`, and `AppsModel` is inside
  it, so Remove / Add / sign-in changed state that no view was listening to: the list stayed as it was until something unrelated
  refreshed it (the server had finished in a second). `SettingsModel` forwards `apps.objectWillChange`. Do the same for any model
  put inside another.
- **Apps look the same** (`SettingsView.appRow`): every ready-made app is a row with Add; once added it shows Remove and a state
  (dashed circle: not added; spinner: connecting; green tick: connected with tools; orange warning: needs sign-in, could not
  connect, or connected with no tools offered). Nothing is added until Add is pressed. Pressing Add on an app that needs a token
  opens its field first; one that signs in starts the sign-in by itself.
- **Sign in is a button, not the model's job** (`mcp/signin.py`): for a local app, `POST /v1/apps/{name}/signin` runs its own
  program with `--login` (`McpPreset.signin_args`), picks the link and code out of its message, `GET` reports it, and the apps
  reconnect when it ends well. Never run against the real Softeria package (parsing tested with a stand-in). Apps still
  connecting are listed (`ChatService.apps`) so a slow first start (`npx` downloads, `startup_seconds` 60) is visible.
- **The prompt has a budget for apps' tools** (`McpSettings.max_prompt_chars`; `McpTools.compact` drops titles, defaults and long notes
  from argument lists): Microsoft 365's server alone is about 340,000 characters, and a plain "hi" took over a minute.
  `tests/test_agent.py::TestHiStaysFast` is the standing guard: "hi" through the agent stays under a prompt size, and a 150-tool
  stand-in app adds at most `WITH_APPS_EXTRA` and not all 150 are given. Do not raise those numbers to make a
  test pass.

## Context, memory of actions, and logs (what a live test showed)

- **An app's own page is read through the app, first.** `ScreenContext.address` on a connected app's site (the app's name is in the
  host: `Sia._app_open`) and a message about the page (`_about_open_page`, `ScreenSettings.app_page_words`) make `AppRouter` call the
  app's fetch tool with that address before the model is asked (0.4 s), skip web research (`_turn_route = "skip"`), and the block
  says "This is the user's open page in notion". Reading the address as a web page gave "JavaScript must be enabled", and the
  model then described a page from its own earlier words. `ScreenSettings.noise_pattern` drops such notices from window text.
  Results of routed calls (`appsearch-` ids) are replaced after the answer (`Prompts.app_spent`).
- **The stored reply carries what was done** (`agent/actions.py`, `ActionNote`): `[Actions in that reply: tool on target: ok|failed: ...]`
  is added to the last assistant message (`Sia._remember_actions`), so "yes", "expand it" and a restart know what happened;
  `history()` strips it.
- **Promises are kept** (`PromiseRetry`, `McpSettings.promise_pattern`): a reply that only says "let me fetch..." with no tool call is
  asked again once with `Prompts.act_now`. **Hints replace long tool descriptions** (`McpSettings.tool_hints`: Notion's update tool needs
  `command=insert_content`; its own 3,900-character description was cut to 200 and lost that).
- **Logs show every step at INFO**: screen context numbers, route, each tool (name, argument names; long or spoken text only as a length), duration,
  result size and the error text, what the model asked for, retries, the note stored. Never message text (that is DEBUG).
- **The chat keeps the steps** under the reply (`ChatModel` no longer clears them).

## Writing in other apps

**The hotkey is the Right Option key and the only thing it opens is the small bar** (see "macOS App"). **Nothing is written until the user asks in it**. If no
text field is found (apps that show Accessibility nothing), the bar still works and the text goes on the clipboard ("Press ⌘V"). Email: the body only,
greeting the named recipient, no subject.

Tap the write key (default Right Option; Settings → Writing) in any text field and the bar opens. `WriteKeyDetector` (SiaCore, like
`ChordDetector`: fires on release, spoiled by any other key or modifier) feeds `InlineWriteController`: `ScreenReader.focusedField` (text roles, or a
container with a text cursor and a settable value; never a password field, checkbox or button), the window text, `POST /v1/write`, then a paste.
- **Server** (`agent/writer.py`, `InlineWriter`): one model request, no tools, decided in code: the place from app/host/title words
  (`WriteSettings.places`: chat, social, email, code), the mode from the field (selection: rewrite; empty: reply to the conversation; starts with
  `instruction_starts` or `/g`: instruct; else polish the draft). Facts about the user and up to 3 of their own earlier drafts for that place go in the
  system prompt. The screen text is data. Nothing is sent: the text goes into the field and the user sends it.
- **Guidance bar** (`GuideBar`, `InlineWriteController.guide`): holding the key (0.35 s to 4 s, `WriteKeyDetector.Gesture.hold`) opens a small glass
  panel (a `ChatBoxPanel`: non-activating, takes typing, the field keeps its place) near the field; Enter sends `instruction` with the request
  (`edit`: change the text as asked; `guided`: write from the conversation as asked), the bar hides while text is pasted, then returns for the next round; Esc ends it.
- **Pasting** (`Paster`): clipboard (marked concealed, restored after) plus Command+A/V found in the current layout; paste, not typing, because a typed
  line break sends a chat message. **A write carries on in the window it was asked for**: clicking elsewhere hides the bar but not the write; if the field no longer has the keyboard when the text is ready,
  `ScreenReader.bringBack` brings its app and window forward and focuses the element (AXFrontmost, AXRaise, AXFocused), the text is pasted, and the user's previous app is activated again. If that fails the text is left on the clipboard and the bar pops up to say so. Untested against real apps (log line: "the user had moved; the field was brought back"). Esc cancels, Cmd+Z undoes.
- **The target is the app in front when Enter is pressed**, not when the bar opened (the bar never takes the front, and the user may have left that app). `NSHostingView.sizingOptions = []`: left alone, the hosting view resized the window from its top-left corner and the bar flowed down the screen.
- **Tests must never type into the user's apps.** `Sia --background --write-now SECONDS --only-app NAME` writes only if that app is in front. An early
  run without that guard pasted into the user's Chrome (a checkbox had focus: now refused) and TextEdit had not come to the front. Verified: field read,
  server answer (7 s), paste attempted; the paste in a real chat app (Slack, Discord, Teams, LinkedIn) is NOT verified.

## What the agent does in code, not by asking the model (qwen3:8b will not do these)

The loop is See (screen context, field, window text) -> Understand (`BarIntent`, memory, the last task) -> Act (tools, `InlineWriter`, in code where the model is weak) ->
Verify (`ActionNote`, the claim guard, "field shows it: yes", `changed: false`) -> Learn (`FactCapture`, writing samples, `TaskMemory`). The system prompt (`Prompts.system`) is
a short list of objectives, not behaviour rules: understand the objective and context; use tools to act rather than explain; retrieve missing information before asking; adapt when a step
fails; respect permissions; verify before claiming completion.

- **Rules are accelerators and guards; the model decides what they are unsure of.** Keyword lists (`screen_words`, `question_words`, ...) route only the obvious and enforce
  safety (nothing remembered after screen text, links the agent saw, no sending). Where they are unsure nothing is forced: there is **no ASK step any more** (it answered "what amount is due"
  with "I could not connect that to what is on your screen. Search online?"); the message goes to the model with the screen block, a line saying what more is on screen ("window text
  1,240 characters"), and a **`read_screen` tool** (`tools/screen.py`: selection, typing, window, page, from what the Mac app sent with the message) plus `research` and the apps' tools.
  `recall` also returns the last task ("do what we did last time"). **Verify**: a reply that claims a result ("I've taken care of it", "booked", "paid") when no tool ran gets a
  correction appended (`_unconfirmed_change`, now also with no app connected). Still deterministic on purpose: security, exact edits, memory commands, weather, `AppRouter`'s reading of the page the user has open.
- **A writing task is combined** (`Sia._gather_materials`, passed to `InlineWriter(gather=...)`): before the text is written, what the request needs is fetched in code: the weather and
  web facts (`Researcher.research`, so weather comes from Open-Meteo) when the request has words like weather/look up/latest/price, and a search in any connected app it names
  ("my Notion page called Trip"). The result goes into the writer's prompt as materials. "Write an email to Anna about the weather in Berlin" has the real numbers in it.
- **Several edits are done one at a time** (`InlineWriter.steps`: split only if every part starts with an editing verb): "remove the greeting and make it shorter" removes the greeting in
  code, then asks the model for "shorter" alone. An email's sign-off never carries a name the user did not give (`_without_invented_name`).
- **The last task is remembered** (`memory/tasks.py`, `TaskMemory`, key `last_task`): every write stores what was asked and what was written, and is also put into the conversation
  (`Sia._record_written_task`) so the chat knows ("what did you write?") and the dashboard shows it; the writer's prompt carries the last task (and its text if the new request says
  again/same/instead) so "the same email again but for Ben" works. Chat turns are stored as the last "chat" task and tool actions in the activity list carry the request that caused them.

- **Exact text edits** (`agent/textedit.py`, `TextEdit`): "delete the second/last/Nth paragraph|sentence|line", "delete the paragraph about X", "remove the greeting/sign-off",
  "replace X with Y", "delete everything", and "delete this" on a selection are done in `InlineWriter` with no model request (a deletion returns an empty text and the app
  presses Delete). Anything unclear (target not found, two equal matches) goes to the model. A model edit that comes back **unchanged** is asked once more
  (`write_tasks["edit_retry"]`, paragraphs numbered `[1]` for reference, the numbers stripped from the answer); still unchanged: `changed: false`, nothing is pasted and the bar says so.
- **Memory commands** (`agent/commands.py`, `MemoryCommands`, run at the top of `Sia.run`, answered by `Sia._say`): "remember (that) X", "remember this" (the selection or the field's text),
  "memorize", "note", "forget X" (one match only), "what do you remember/know about me". The user's own words, so allowed even when screen text came with the message; X becomes a
  statement about the user ("my dentist is Lee" -> "The user's dentist is Lee."); passwords, keys and card numbers are refused.
- **Where the user is** (opt-in, Settings → Context & writing → Use my location): `LocationProvider` (CoreLocation, reduced accuracy, one fix, reverse-geocoded by macOS to "City, Country", kept 30 min) sends `place` with each chat message (`POST /v1/chat`); coordinates never leave the app. The server uses it for weather with no place named, rewrites "near me / here / in my area" in the research question to the place (`Sia._localised`), and answers "where am I" in code (`MemoryCommands._where`). Off by default; with it off the remembered city ("I live in X", "my city is X") is used, else the user is asked. The permission prompt itself has not been seen in use (accessory app): untested.
- **Weather with no place** uses the place above, else the remembered city (`FactStore.by_slot("city")`), else asks which city instead of searching ("the weather" found some other city's).

## Memory that learns by itself

- **`FactCapture`** (`memory/capture.py`) reads the user's own messages in code (no model request) for "my name is", "I work at", "I live in", "I'm a
  <role>", "my wife is X", "I prefer/like/hate...", "always/never...", an email: stored as facts, shown as a "Remembered: ..." step. Facts have a `slot`
  (name, employer, city, role, relation:wife): a new one replaces the old. Skipped: questions, messages over `capture_max_chars`, code.
- **`ActivityLog`** (table `activity`): what Sia did (app tool, target, result; text written in another app), injected as "What you did for the user
  lately" (`MemoryMiddleware`, last 5 within 24 h) and searched by `recall`. **`WritingSamples`**: the user's own drafts per place, used as examples
  of their tone. `memory.db` is schema version 3 (a `slot` column is added to an older file).

## Mac tools

`tools/system.py`: `open_app`, `open_website`, `open_path`, `control_media` (`SystemTools.create`; macOS
only, off with `SIA_SYSTEM_TOOLS=false`; settings in `SystemSettings`, prompts in `Prompts`, with
`system_rules` added to the system prompt). They launch and press play; **none runs a command the model
wrote**. Terminal is just `open_app("Terminal")`. Programs run through `CommandRunner` (no shell, timeout),
so tests use a fake and never open anything.
- `AppOpener` rejects names with `/`, newlines or a leading `-`; `WebsiteOpener` takes only http(s);
  `PathOpener` needs an absolute path, resolves symlinks first, and refuses `blocked_suffixes` (`.app`,
  `.command`, `.sh`, `.pkg`, `.webloc`...) because opening those runs code.
- `MediaController` uses AppleScript, asks whether a player is running before talking to it (so it never
  launches one), and clamps volume 0-100. First use may show a macOS "control Music/Spotify" prompt.
- Sending, deleting, closing tabs and shutdown need a confirmation flow first (human-in-the-loop middleware); not built.

## Links

- **A link may appear in a reply only if the agent saw it.** `TrustedLinks` collects every address in the tool
  results and the user's message during a turn (`Activity.on_tool_end`; cleared by `begin_turn`); `LinkGuard` filters
  the reply as it streams, holding back a possible link until it can be decided: an unseen markdown link keeps its
  text, an unseen bare address disappears. Pages are the same if the site and path match (query and fragment ignored).
  The result must not depend on how the stream is cut (tested with random chunking). When something was removed the
  checkpoint's last AI message is rewritten too (`update_state` with the same id), so a restart or reopening cannot
  bring a made-up link back. The model was inventing real shops' domains with invented product paths.

## SiaBench (`bench/`, `python -m bench`)

How good is the agent at real work? 76 tasks in 8 areas (email, teams, linkedin, notion, context, memory, web, recovery) and 7 categories (context, tools, multistep, research,
memory, writing, recovery) run against a fresh server with a fake Notion MCP app (`bench/fake_notion.py`, real tool names) and checks on facts, tools used, languages, length and the pages
afterwards. Results go to `bench/results/*.json` (answers included): read the failing answers, not just the score. Baseline with qwen3:8b: 65% of tasks passed, then 79% after code fixes
(own-content search, no forced research with apps connected, first search result read, failed-step guard). Scores move by a task or two between runs (a small model is not deterministic): compare
categories over several runs, and add a task for every failure found by hand. The bench found real bugs the unit tests did not (`what's` read as a city, a made-up page summarised for a missing one).
Not measured yet: writing quality beyond proxies, Teams/LinkedIn reading in real apps, approval flows.

## Speed rules (measured; read before adding a model call)

A local 8B model reads the prompt at ~250 tokens/s and writes at ~20/s, and **Ollama keeps one cache of the start of the
prompt**. Anything that changes the start, or makes another request to the same model in between, makes the next
reply read everything again (seconds). Measured causes of slowness, all removed:
- **A second model request before or after the reply** (topic classifier, query planner, fact extractor, suggestion
  buttons): "hi" went from 0.4 s to 7-9 s. **Do not add side requests to the model.** Decide in code (`QuestionRules`).
- **Taking the tools out of the prompt for one call** changes the start of the prompt: +5-9 s on that reply and again
  on the next. `ResearchRouter` keeps the tools; only if the model asks for a second search is that one call redone
  without them.
- **Evidence left in the conversation**: every later message read ~2000 tokens of old search results again.
  `Sia._drop_spent_evidence` replaces a research result by `Prompts.research_spent` once the answer is written.
- **Evidence size**: first token after research is search (2-4 s) + reading the evidence (~170-250 tokens/s). Keep
  `ResearchSettings.total_chars`, `page_chars` and `code_chars` small.
- **The memory block** must be the same from message to message (most recent facts in id order), or the cache breaks.
- Search engines time out some of the time; `search_timeout_seconds` x `search_attempts` bounds the wait, all queries
  run at once.

## Research

- **Weather comes from Open-Meteo, not a search** (`tools/weather.py`, `WeatherReport`; free, no key): a question with a weather word and a named place
  ("whats the weather like in darmstadt") is answered by `Researcher.research` from one geocoding and one forecast request, with no web search or model request;
  search engines returned weather sites that answer programs with a 403. No place named (or not found): the normal search. `QuestionRules.needs_sources` now
  strips a leading greeting ("hey, ..." used to stop it), reads "what's" as "what", and knows weather, scores, prices and "how much/many" words.
`tools/research.py`, the `research` tool; **no model request is made inside it**. `agent/routing.py`:
`QuestionRules` decides from the message's words (`ResearchSettings.question_starts`, `question_words`,
`chat_patterns`) whether it asks for facts from the web, and `ResearchRouter` (first middleware) then calls `research`
itself: told to research, the 8B model answered a keyboard question from memory with sources it never read. Chat,
arithmetic, questions about the user and Mac commands are not researched; the rules err towards research.
`Researcher`: 1. search the question and its key words at once (`DuckDuckGoBackend`, `ddgs`; honest search only, no
spoofing); 2. rank (`_rank`): pages found by several searches, `SourceAuthority` bonus (official, reference, docs), an
address the user wrote first, login/video sites dropped, one language variant of a page (`/de/...`), `max_per_host`;
for questions with `authority_words` (health, law, money) a third search, at `authority_sites`, runs in the same round;
**searches and page reads are hedged** (`_gather`): once one result is in, the others get `grace_seconds`, then are left
out, because a slow or timing-out search or site otherwise decides the whole time; 3. read the best pages
together (`PageReader.fetch`) and keep the passages that match the question (`PassagePicker`) and the code that does
(`_code_section`: the model is told to copy it); 4. return it with ready-made `[host](url)` links.
- **Pages** are parsed by `trafilatura` (`PageExtractor`: main text as markdown, code as fenced blocks, escapes
  removed). Stack Overflow and sister sites answer a program with 403, so they are read through the public Stack
  Exchange API (`StackExchange`). Other pages that cannot be opened are listed by search title and snippet and labelled
  so. **Do not get around this**: no browser User-Agent, no guessing private APIs.
- Removed on purpose, because each cost seconds or code and none could be shown to help: topic classification, query
  planning, fact extraction with quote checks, product extraction and shop verification, places and shops, a second
  search round, Gemini search. A statement in the final answer is not checked against the pages.
- **Search engines** (`WebSettings.engines`): `ddgs` in its default "auto" mode tries every engine, including ones that
  hang on many networks (DuckDuckGo's HTML page), and took 7 s on some questions. `DuckDuckGoBackend` asks the fast list
  first (`yahoo,brave,startpage,mojeek`: from this network only Yahoo answered, in ~1 s, and not for every question),
  then "auto" if that found nothing. `ddgs` disables Bing and Google itself and quietly drops unknown names, so check
  `ddgs.engines.ENGINES['text']` after upgrading it. Direct requests to html.duckduckgo.com time out from some
  networks, so there is no direct client. Searches and pages are remembered for `cache_seconds` (`TtlCache`).
- **Free APIs besides the search engines** (`WikipediaBackend`, `StackExchange`): official, keyless, built for programs.
  Wikipedia is searched in the same round as the web (`Researcher(extras=...)`), ranks below the web's best pages,
  and fills in when the engines find nothing. GitHub repository search was tried and removed: its matches for
  natural questions were noise.
- **Parse one page at a time** (`PageExtractor.PARSING`): `lxml` under `trafilatura` aborts the whole process now and then
  ("Fatal Python error: Aborted") when several threads parse at once, and research reads its pages together. It crashed the
  test run about one time in three on real Wikipedia HTML and would have crashed the installed server. Downloads stay
  parallel; parsing (~30 ms a page) takes turns. Tests never touch the network (`tests/conftest.py` blocks all HTTP except
  to this computer): a question in a test is researched, and its real page reads were what triggered the crash.
- **Hostile pages** (learned from OpenClaw's web plugins): `Sanitizer` removes invisible characters (zero-width, direction
  overrides, the "tag" block) from page text, titles and snippets, and only `max_html_chars` of a page are parsed.
- Paid or keyed search APIs (Serper, Brave, Tavily...) were built and removed: the project is free and keyless.
- Answers are asked to be about 120 words (`web_rules`): writing is ~20 tokens/s, so length is time.

## Showing what the agent is doing

A reply can be silent for 30 s while it researches, which looks like a hang. `Activity` (`agent/activity.py`) is a
LangChain callback that turns `on_tool_start` into a sentence (`Prompts.tool_activity`, fields from the tool's
arguments) and `Researcher` reports its own steps through it. `Sia.handle(text, on_status=...)` forwards them,
`ChatTurn` sends `StatusEvent`s, the server streams `event: status`, and the app shows the text with the spinner
(`ChatModel.activity`, cleared by the first token). The listener is set per reply and cleared when it ends.

## Web search

`tools/web.py`: `read_webpage` and the `research` tool (`WebTools.create`, off with `SIA_WEB_SEARCH=false`; settings in
`WebSettings`, prompts in `Prompts`).
- **Page text is untrusted.** It is prefixed with `Prompts.untrusted_page_notice`, the system prompt gets
  `web_rules`, and the tools can only read: keep it that way until actions need confirmation.
- **`UrlGuard`** allows only http(s) hosts that resolve to public addresses, re-checked at every redirect
  (the client never follows redirects itself), so the agent cannot reach Sia's own server or the LAN.
- Pages are cut to `max_page_chars` (the context window is small).

## Signing and updates

- **Stable signature.** macOS ties Input Monitoring to the code signature, and an ad-hoc one changes
  with every build. `app/scripts/create_signing_identity.sh` makes a self-signed certificate once
  (login keychain, plus base64 for the GitHub secrets `SIA_SIGNING_P12` and
  `SIA_SIGNING_PASSWORD`); `build_app.sh` signs with "Sia Signing" (the certificate's name everywhere: the scripts' default and `release.yml`). A dev build made on a Mac without it is ad-hoc and macOS never lists it under Input Monitoring: run `app/scripts/create_signing_identity.sh` once (or import the certificate from another Mac). `check_signature.sh` (run by `build_app.sh` when `SIA_REQUIRE_SIGNING` is set) fails an ad-hoc build or one signed with a certificate other than the one in `app/signing-leaf.txt`. `KeyWatch` (SiaCore) holds the rule for when the key listener is made again (one made before the grant never receives keys). `tests/test_signing.py` and `KeyWatchTests` guard both. `release.yml`
  imports it with `import_signing_identity.sh` and sets `SIA_REQUIRE_SIGNING=1`, so an unsigned
  release fails. Verified: two builds, and a build from the imported-from-secret keychain, have the
  same designated requirement (`certificate leaf = H"..."`). Never create a second certificate.
- **The app's version** comes from `pyproject.toml`, stamped into Info.plist by `build_app.sh`.
- **Automatic updates** (`AutoUpdater`, `AutoUpdatePolicy`, `UpdatePreferences`; on by default, saved in
  UserDefaults): a timer asks every 10 minutes; a check runs at most every 6 hours, never with the chat box
  open, and only for a copy installed under `/Applications/`, so a developer's build never replaces itself.
- **Uninstall button** (Settings, red, confirms with an alert): runs the installed `sia uninstall`, then `uv tool uninstall sia`,
  detached (`UpdateInstaller.uninstall`; nothing is downloaded). Quit stays in the menu-bar icon.
- **Update button** (`SettingsModel.update`, `UpdateChecker`/`UpdateInstaller` in `Updates.swift`): asks the GitHub API only
  *whether* a newer release exists, then runs the installed `sia update` detached (`nohup`). The app never downloads
  code and never pipes anything into a shell (a test fails if the script contains `curl`, `http` or `| sh`).

## The update chain (`sia/installer/`: `trust`, `release`, `fetch`, `update`, `package`; `install.sh`)

Nothing downloaded is run until it has been authenticated against an identity that was already on the Mac.
- **Trust anchor**: the public certificate of "Sia Signing" is pinned in `trust.py` (`ReleaseTrust`; its SHA-1 equals
  `app/signing-leaf.txt`, a test checks it). It is never fetched with a release. The same key is written into `install.sh`
  (a test compares the two).
- **A release is `manifest.json` + `manifest.json.sig` + the files it lists** (`Sia.app.zip`, the wheel, `requirements.lock`).
  CI (`.github/workflows/release.yml`, step "Sign the release", after the version commit; `python -m sia.installer.package`)
  signs the canonical manifest with the key from the p12 secret (kept in memory) and verifies its own output the way a user's
  Sia would before anything is published. `ReleaseVerifier` checks the signature **before parsing**, then every file's size and
  SHA-256, and that the version is strictly newer (no downgrade).
- **`sia update [--check]`** (`UpdateTransaction`): authenticate, download only listed files over https from `release_hosts`
  (checked at every redirect), stage the app (`ditto`, `codesign --verify --deep --strict`, `certificate leaf = H"<pin>"`,
  Info.plist version equals the manifest), preflight the wheel in a throwaway venv (import the server and the CLI), then swap:
  stop the server, rename the app to `.Sia.app.previous`, put the new one in, `uv tool install --force -c requirements.lock
  wheel`, restart, and wait until `/v1/status` reports the new version. Any failure before the swap changes nothing; any
  failure after rolls back (app, previous cached wheel, restart, old version verified). Outcomes: `UP_TO_DATE`, `AVAILABLE`,
  `UPDATED`, `REJECTED`, `FAILED` (nothing changed), `ROLLED_BACK`, `ROLLBACK_FAILED` (says to run `install.sh`). One update at a
  time (`fcntl` lock). `ReleaseCache` keeps only the installed release's wheel and lock, for the rollback.
- **`install.sh`** (the first install, from the user's terminal) downloads the manifest, checks the signature with `openssl`,
  checks the wheel and the lock against it, and installs with `-c requirements.lock`; `SIA_SOURCE` installs unchecked and says so.
  `tests/test_install_script.py` runs the real script with a stand-in `uv`.
- **Known limits**: the first update from a copy installed before this existed has no cached previous wheel, so the Python
  package cannot be rolled back (the app and server still are); the updater replaces its own code while running; dependencies
  are pinned by version, not by hash (`requirements.lock` has no hashes); the first install trusts `install.sh` and uv's
  installer from astral.sh; no key-rotation design; never run against a real GitHub release or a real Mac.

## Logging

Logs go to a rotating file, never the terminal (the console is the chat). The default
location is `~/Library/Logs/sia/sia.log` on macOS, `$XDG_STATE_HOME/sia/sia.log`
(`~/.local/state/sia/`) on Linux, and `%LOCALAPPDATA%\sia\Logs` on Windows. When an
error appears in the chat it says where the log is, and the traceback is in the file.

At the default `INFO` level the log records startup, model loads, switches, interrupts, and
per-turn timing (first token, total, reply size). **It does not record what you or Sia
said.** Message text is only logged at `DEBUG`. Library warnings go to the file as well,
and third-party loggers are held at `WARNING`.

## Adding Tools

Tools are `BaseTool` subclasses. Put the logic in a plain class so it can be tested alone,
and keep the tool a thin wrapper that returns errors as text for the model to read:

```python
# src/sia/tools/weather.py
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field


class WeatherInput(BaseModel):
    """Arguments accepted by the weather tool."""

    city: str = Field(description="City name, e.g. 'Berlin'.")


class Weather(BaseTool):
    """Tool that reports the current weather for the agent."""

    name: str = "get_weather"
    description: str = "Get current weather for a city."
    args_schema: type[BaseModel] = WeatherInput

    def _run(self, city: str) -> str:  # pylint: disable=arguments-differ
        """Return the weather for ``city`` as text."""
        return f"Sunny in {city}"
```

Then register it in `Sia.__init__` (`src/sia/agent/agent.py`) and add tests:
```python
self._tools = [*web_tools, Weather()]
```

## Configuration

Defaults live in `SiaConfig` ([config.py](src/sia/config.py)). Override them from the
environment:

| Variable | Default | Meaning |
|----------|---------|---------|
| `SIA_MODEL` | `ollama:qwen3:8b` | Model, as `provider:model-name` |
| `SIA_OLLAMA_NUM_CTX` | `16384` | Context window. Ollama's default of 4096 truncates the prompt |
| `SIA_OLLAMA_KEEP_ALIVE` | `30m` | How long Ollama keeps the model loaded while idle |
| `SIA_OLLAMA_REASONING` | `false` | Let thinking models (Qwen3) think before answering; slower |
| `SIA_OLLAMA_RESERVED_TOKENS` | `4096` | Part of the window kept for the system prompt, tool schemas and the reply; the rest is the history budget |
| `SIA_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`. `DEBUG` also logs message text |
| `SIA_LOG_FILE` | platform default | Log file path |
| `SIA_SERVER_PORT` | `8927` | Port of the background server (always on `127.0.0.1`) |
| `SIA_DATA_DIR` | platform default | Directory for the server's token and address file |

In Python, pass a config: `Sia(config=SiaConfig(model="ollama:mistral"))`. To continue
an existing conversation with another agent, pass its memory: `Sia(memory=agent.memory)`.

- **System prompt and tool descriptions**: `Prompts` in [prompts.py](src/sia/prompts.py).
  Every text is kept short because a local model reads the prompt slowly.
- **Interrupts**: human-approval middleware is not built; add it in `Sia._middleware()` with the approval flow.

## Running Sia

### CLI Commands

Start the CLI:
```bash
sia
```

Startup shows a `loading model...` spinner while Ollama loads the model and evaluates the
prompt (about 12s cold, instant when the model is still loaded). Ctrl+C during a reply
cancels that reply; at the prompt it exits.

**Available Commands:**

| Command | Description |
|---------|-------------|
| `/help` | Show all available commands |
| `/list-models` | Show all available models by provider |
| `/current-model` | Display currently active model |
| `/set-model <model>` | Switch model. The new model is loaded first; if that fails the current one is kept. The conversation carries over |
| `/new` | Forget the conversation so far and start a new one |
| `/memory` | Show what Sia remembers about you |
| `/erase-memory yes` | Forget every fact and every stored conversation |
| `/exit` | Exit Sia |

### Model Configuration

Models use the format: `provider:model-name`

**Supported Providers:**
- `ollama`: Local models via Ollama (default)
- `anthropic`: Claude family models
- `openai`: GPT family models
- `google_genai`: Gemini models

**Examples:**
```bash
ollama:qwen3:8b             # Local Qwen3 (default)
ollama:llama3.1:8b          # Local Llama
anthropic:claude-opus-4-8   # Claude Opus
openai:gpt-4o               # GPT-4o
google_genai:gemini-3.5-flash  # Gemini Flash
```

### Python Usage

```python
from sia.agent import Sia

# With default model (ollama:qwen3:8b)
agent = Sia()

# With specific model
agent = Sia(model="anthropic:claude-opus-4-8")

# Handle user input; the agent remembers earlier messages
response = agent.handle("what is 5 + 3?")
for token in response:
    print(token, end="", flush=True)
```

## References
- [LangChain agents](https://docs.langchain.com/oss/python/langchain/agents)
- [LangGraph Concepts](https://python.langchain.com/docs/langgraph/)
- [Tool Building](https://python.langchain.com/docs/modules/tools/)