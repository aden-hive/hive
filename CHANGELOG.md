# Release Notes

> Full, detailed release notes live in [`docs/releases/`](docs/releases/). The entries below summarize the architecturally significant releases; older entries follow.

## v1.0.16 — Pictures in Skills

**Fixed:** a skill can carry images and other binary files, uploaded as a zip or copied with `write_skill(source_path=...)`, and a queen's request to share one lists them by size; a zip made on a Mac no longer brings its `__MACOSX` and `.DS_Store` files along; a copied text file keeps its line endings on Windows. See [docs/releases/v1.0.16.md](docs/releases/v1.0.16.md).

## v1.0.15 — Notes in Time

**New:** a queen's memory notes reach her before she answers: by default she sees every note's name and description and opens the ones she needs (`memory_recall.mode` `"index"`), or a model's pick is waited for (`"wait"`); on 108 LongMemEval questions both answered 101 correctly, against 96 for the old background pick and 94 without notes. Settings → Memory chooses this and the model that writes notes, and running sessions follow at once. Every change to a memory note is kept in its folder's `log.jsonl`, the Memory page shows a note's history and restores any version or deleted note, and a note you write is yours: reflection won't change or delete it. A note's age counts from the last conversation that confirmed it. **Changed:** reflection and the timeline run on the worker model by default (`memory_reflection.model` `"worker"`); recall reads a per-queen index in about 30 ms instead of searching every turn; Hive waits on a long tool job for her, up to 10 minutes, instead of spending a model turn every 45 seconds; models other than Anthropic's are asked for parallel tool calls so task updates ride along with real work; saved model setups sit on the Models page. **Fixed:** a message sent while her tools run joins the conversation before her next response; a chat app gets text written before a tool call as the tool starts. See [docs/releases/v1.0.15.md](docs/releases/v1.0.15.md).

## v1.0.14 — Models and Skills

**New:** Configuration → Models chooses the models in use, adds Magpie or any OpenAI-compatible endpoint and manages API keys; `write_skill` takes a `scope` and works when a queen is alone with you, so she can write skills for herself, and one for every queen and colony (`scope="global"`) waits for your consent in that session's chat page. **Changed:** recall quotes the window carrying the most of the query, gives replies 500 characters and brings back more matching turns from a conversation that placed a hit. **Fixed:** a conversation's final reply reaches `search_messages` and recall; the stall check catches a queen who agrees to a change and doesn't make it; compaction summarises both halves of a split at once; `hive serve` on its own keeps the browser bridge alive; a chat channel's thread stays in its session; a model's key or `extra_body` no longer carries over to the next model picked for a slot. See [docs/releases/v1.0.14.md](docs/releases/v1.0.14.md).

## v1.0.13 — Letters Between Queens

**New:** queens write to each other with `message_queen`, each in a conversation that lasts, with chains of letters kept to `max_depth` hops and every hop logged in `queens/mail.jsonl` (`queen_mail`); a queen can be Claude Code itself, with all its tools, writing and written to like any other, paid for with an API key and shown read only on the org chart (`queen_mail.claude_code`). Running her on a Claude subscription takes `"auth": "subscription"` and is at your own risk. See [docs/releases/v1.0.13.md](docs/releases/v1.0.13.md).

## v1.0.12 — A Soul of Her Own

**New:** a queen keeps a soul, a short first-person record of who she has become, which she revises once a day from her chats and you approve change by change (`soul.queens.<id>`); her profile is a page of her own, where her persona is edited chapter by chapter; the org chart's positions can be added, removed and restored. **Changed:** a queen you made is on the team from the start. **Fixed:** a colony's queen no longer wakes up without her colony tools after her DM page is opened; a test run can no longer write into a real Hive home. See [docs/releases/v1.0.12.md](docs/releases/v1.0.12.md).

## v1.0.11 — MCP from the Terminal

**New:** agents can run an MCP server from the terminal (`hive mcp add --as-cli`, then `hive mcp run <server> ...`) instead of carrying its tools in every prompt, through [mcp2cli](https://github.com/knowsuchagency/mcp2cli) by Stephan Fitzpatrick (MIT); `worker_llm` and each queen's own model take `extra_body`. **Changed:** queens reflect on memory every few replies, not after every model call. **Fixed:** MCP servers on another Python version no longer crash when Hive runs from a uv-made virtualenv on Windows; Hive moved off the retired `claude-sonnet-4-20250514` (thanks, Omar Shalaby). See [docs/releases/v1.0.11.md](docs/releases/v1.0.11.md).

## v1.0.10 — Her Own Model

**New:** a queen can run on a model of her own (`queen_llm`), set from her profile in the dashboard; her running chats switch at once. **Fixed:** `hive serve` stops within seconds instead of waiting on last reflections and open dashboard streams. See [docs/releases/v1.0.10.md](docs/releases/v1.0.10.md).

## v1.0.9 — Ask the Judge

**New:** `ChannelHost.judge`, so a channel can ask the judge (the `judge` slot, e.g. TypeSafe Jev) its own yes/no question, for example whether the queen should speak up in a group where nobody addressed her. **Changed:** the stall check asks the judge through the same code; its behavior is unchanged. See [docs/releases/v1.0.9.md](docs/releases/v1.0.9.md).

## v1.0.8 — Turn Context

**New:** turn context, so an installed package can show a queen something before each of her turns (the `hive.turn_context` entry point). **Fixed:** recall of past conversations reads Chinese instead of matching time stamps and sender headers; a failed model call that a gateway returns as a reply stays out of chat apps and the stall check. See [docs/releases/v1.0.8.md](docs/releases/v1.0.8.md).

## v1.0.7 — Follow Through

**New:** the stall check (Settings → Developer, off by default): a judge model catches a queen who announced an action and ended her turn without it, and reminds her once; the Judge slot for it under AI Model; the Runtime logs drawer shows the server's log. **Changed:** no first-run wizard; without a model, the chat links to the model settings. **Fixed:** a key saved in `configuration.json` is no longer asked for on every refresh. See [docs/releases/v1.0.7.md](docs/releases/v1.0.7.md).

## v1.0.6 — Channels

**New:** channels, so a chat app can talk to queens from inside `hive serve` (each chat is a queen session, and the queen's replies, questions and attached files flow back); `hive-cred`, so a script fetches a credential when it uses it. **Changed:** the `credentials` tool no longer reveals secrets into the conversation. **Fixed:** a message that reached a queen while she was starting no longer starts a second one. See [docs/releases/v1.0.6.md](docs/releases/v1.0.6.md).

## v1.0.5 — Branch Anywhere

**New:** branch a conversation at any message: from a queen reply, or by editing a message you sent in a new branch; conversations title themselves with the worker model, and you can rename them. **Fixed:** creating a queen no longer answers with an error. See [docs/releases/v1.0.5.md](docs/releases/v1.0.5.md).

## v1.0.4 — Reasoning Remembered

**Fixed:** Qwen, DeepSeek and GLM get their own `reasoning_content` back on the later steps of a turn, so a tool loop no longer loses its thread; saving a provider in an installed Hive no longer fails with `ModuleNotFoundError`. See [docs/releases/v1.0.4.md](docs/releases/v1.0.4.md).

## v1.0.3 — The Right Version

**Fixed:** the dashboard showed `v0.1.0` whatever Hive was installed; it now shows Hive's version, from `core/pyproject.toml`. **New:** `hive --version`. See [docs/releases/v1.0.3.md](docs/releases/v1.0.3.md).

## v1.0.2 — The Whole App from PyPI

**Highlights:** `pip install "aden-hive[tools]"` installs all of Hive: `aden-tools` now ships the terminal, memory and chart tools that only worked from a checkout, and `aden-hive` ships the dashboard. Run `hive open`. Projects built on Hive get a starter [AGENTS.md](templates/derivative/AGENTS.md) for their coding agents. See [docs/releases/v1.0.2.md](docs/releases/v1.0.2.md).

## v1.0.1 — Build on Hive

**Highlights:** projects can build on Hive's primitives: depend on `aden-hive` and `from hive import AgentLoop, LiteLLMProvider, EventBus, ...`, with each name imported when first used. `AgentLoop(on_report=...)` lets any agent hand back a structured report. Hive's built-in tools moved to the `tools` extra, so a dependent project installs 83 packages instead of 123.

**Changed:** the packages are renamed `aden-hive` (was `framework`) and `aden-tools` (was `tools`); import names are unchanged. See [docs/releases/v1.0.1.md](docs/releases/v1.0.1.md).

## v1.0.0 — Colonies, Built-in Tools, and Measured Memory

**Highlights:** colonies rebuilt around execute-first: a queen does the work herself, then forks a **colony** that coordinates through a shared SQLite **tracker**, spawns worker clones with `run_worker`, and runs at scale with resumable **playbooks** and colony **skills**; **thirteen queens** (five new), and you choose who takes a job; Hive's own tools now **run in-process**, with no tool servers, plus your own Chrome through the `hive-browser` CLI; **bring-your-own-key** model setup with separate worker and vision models; **Sentinel** to keep colonies moving while you're away; a new dashboard; and Hive's first published **memory benchmark**: on [LongMemEval](docs/memory-benchmark.md), V1 answers 88.4% on S (up from 77.0%) and 82.0% on M, and we also report that the same model given the whole LongMemEval-S history scores 96.8%.

**Breaking:** V1 replaces v0.11's incubation phases, `run_parallel_workers` and `progress.db`, retires the bundled MCP server subprocesses (including `gcu-tools` and its `browser_*` tools), stops loading the bundled third-party integrations, and requires ripgrep. Sessions and the `~/.hive` layout migrate automatically. See [docs/releases/v1.0.0.md](docs/releases/v1.0.0.md).

## v0.11.0 — Action Plans, Charts, and a Cleaner Queen

**Highlights:** a persistent, file-backed **task plan** gives every Queen a structured plan that survives session reload; inline **charting** (ECharts/Mermaid via a new `chart_tools` MCP server); colony import/export; and a major consolidation of the Queen's tool surface (`file_ops`, `shell_tools`) and prompt. See [docs/releases/v0.11.0.md](docs/releases/v0.11.0.md).

## v0.10.0 — The Colony

**Breaking, ground-up architectural rewrite.** Old agents are not compatible. Hive moved from a compiled graph/DAG of nodes to **colonies of agents**: a persistent **Queen** (one of eight personas, picked by an LLM router) leads a **colony** of workers. There are no graphs, edges, nodes, or data buffers. The framework, agent loop, runtime, and worker layers were rewritten from the ground up. See [docs/releases/v0.10.0.md](docs/releases/v0.10.0.md) (and v0.10.1–v0.10.5 for follow-ups).

---

## v0.7.1

**Release Date:** March 13, 2026
**Tag:** v0.7.1

### Chrome-Native Browser Control

v0.7.1 replaces Playwright with direct Chrome DevTools Protocol (CDP) integration. The GCU now launches the user's system Chrome via `open -n` on macOS, connects over CDP, and manages browser lifecycle end-to-end -- no extra browser binary required.

---

### Highlights

#### System Chrome via CDP

The entire GCU browser stack has been rewritten:

- **Chrome finder & launcher** -- New `chrome_finder.py` discovers installed Chrome and `chrome_launcher.py` manages process lifecycle with `--remote-debugging-port`
- **Coexist with user's browser** -- `open -n` on macOS launches a separate Chrome instance so the user's tabs stay untouched
- **Dynamic viewport sizing** -- Viewport auto-sizes to the available display area, suppressing Chrome warning bars
- **Orphan cleanup** -- Chrome processes are killed on GCU server shutdown to prevent leaks
- **`--no-startup-window`** -- Chrome launches headlessly by default until a page is needed

#### Per-Subagent Browser Isolation

Each GCU subagent gets its own Chrome user-data directory, preventing cookie/session cross-contamination:

- Unique browser profiles injected per subagent
- Profiles cleaned up after top-level GCU node execution
- Tab origin and age metadata tracked per subagent

#### Dummy Agent Testing Framework

A comprehensive test suite for validating agent graph patterns without LLM calls:

- 8 test modules covering echo, pipeline, branch, parallel merge, retry, feedback loop, worker, and GCU subagent patterns
- Shared fixtures and a `run_all.py` runner for CI integration
- Subagent lifecycle tests

---

### What's New

#### GCU Browser

- **Switch from Playwright to system Chrome via CDP** -- Direct CDP connection replaces Playwright dependency. (@bryanadenhq)
- **Chrome finder and launcher modules** -- `chrome_finder.py` and `chrome_launcher.py` for cross-platform Chrome discovery and process management. (@bryanadenhq)
- **Dynamic viewport sizing** -- Auto-size viewport and suppress Chrome warning bar. (@bryanadenhq)
- **Per-subagent browser profile isolation** -- Unique user-data directories per subagent with cleanup. (@bryanadenhq)
- **Tab origin/age metadata** -- Track which subagent opened each tab and when. (@bryanadenhq)
- **`browser_close_all` tool** -- Bulk tab cleanup for agents managing many pages. (@bryanadenhq)
- **Auto-track popup pages** -- Popups are automatically captured and tracked. (@bryanadenhq)
- **Auto-snapshot from browser interactions** -- Browser interaction tools return screenshots automatically. (@bryanadenhq)
- **Kill orphaned Chrome processes** -- GCU server shutdown cleans up lingering Chrome instances. (@bryanadenhq)
- **`--no-startup-window` Chrome flag** -- Prevent empty window on launch. (@bryanadenhq)
- **Launch Chrome via `open -n` on macOS** -- Coexist with the user's running browser. (@bryanadenhq)

#### Framework & Runtime

- **Session resume fix for new agents** -- Correctly resume sessions when a new agent is loaded. (@bryanadenhq)
- **Queen upsert fix** -- Prevent duplicate queen entries on session restore. (@bryanadenhq)
- **Anchor worker monitoring to queen's session ID on cold-restore** -- Worker monitors reconnect to the correct queen after restart. (@bryanadenhq)
- **Update meta.json when loading workers** -- Worker metadata stays in sync with runtime state. (@RichardTang-Aden)
- **Generate worker MCP file correctly** -- Fix MCP config generation for spawned workers. (@RichardTang-Aden)
- **Share event bus so tool events are visible to parent** -- Tool execution events propagate up to parent graphs. (@bryanadenhq)
- **Subagent activity tracking in queen status** -- Queen instructions include live subagent status. (@bryanadenhq)
- **GCU system prompt updates** -- Auto-snapshots, batching, popup tracking, and close_all guidance. (@bryanadenhq)

#### Frontend

- **Loading spinner in draft panel** -- Shows spinner during planning phase instead of blank panel. (@bryanadenhq)
- **Fix credential modal errors** -- Modal no longer eats errors; banner stays visible. (@bryanadenhq)
- **Fix credentials_required loop** -- Stop clearing the flag on modal close to prevent infinite re-prompting. (@bryanadenhq)
- **Fix "Add tab" dropdown overflow** -- Dropdown no longer hidden when many agents are open. (@prasoonmhwr)

#### Testing

- **Dummy agent test framework** -- 8 test modules (echo, pipeline, branch, parallel merge, retry, feedback loop, worker, GCU subagent) with shared fixtures and CI runner. (@bryanadenhq)
- **Subagent lifecycle tests** -- Validate subagent spawn and completion flows. (@bryanadenhq)

#### Documentation & Infrastructure

- **MCP integration PRD** -- Product requirements for MCP server registry. (@TimothyZhang7)
- **Skills registry PRD** -- Product requirements for skill registry system. (@bryanadenhq)
- **Bounty program updates** -- Standard bounty issue template and updated contributor guide. (@bryanadenhq)
- **Windows quickstart** -- Add default context limit for PowerShell setup. (@bryanadenhq)
- **Remove deprecated files** -- Clean up `setup_mcp.py`, `verify_mcp.py`, `antigravity-setup.md`, and `setup-antigravity-mcp.sh`. (@bryanadenhq)

---

### Bug Fixes

- Fix credential modal eating errors and banner staying open
- Stop clearing `credentials_required` on modal close to prevent infinite loop
- Share event bus so tool events are visible to parent graph
- Use lazy %-formatting in subagent completion log to avoid f-string in logger
- Anchor worker monitoring to queen's session ID on cold-restore
- Update meta.json when loading workers
- Generate worker MCP file correctly
- Fix "Add tab" dropdown partially hidden when creating multiple agents

---

### Community Contributors

- **Prasoon Mahawar** (@prasoonmhwr) -- Fix UI overflow on agent tab dropdown
- **Richard Tang** (@RichardTang-Aden) -- Worker MCP generation and meta.json fixes

---

### Upgrading

```bash
git pull origin main
uv sync
```

The Playwright dependency is no longer required for GCU browser operations. Chrome must be installed on the host system.

---

## v0.7.0

**Release Date:** March 5, 2026
**Tag:** v0.7.0

Session management refactor release.

---

## v0.5.1

**Release Date:** February 18, 2026
**Tag:** v0.5.1

### The Hive Gets a Brain

v0.5.1 is our most ambitious release yet. Hive agents can now **build other agents** -- the new Hive Coder meta-agent writes, tests, and fixes agent packages from natural language. The runtime grows multi-graph support so one session can orchestrate multiple agents simultaneously. The TUI gets a complete overhaul with an in-app agent picker, live streaming, and seamless escalation to the Coder. And we're now provider-agnostic: Claude Code subscriptions, OpenAI-compatible endpoints, and any LiteLLM-supported model work out of the box.

---

### Highlights

#### Hive Coder -- The Agent That Builds Agents

A native meta-agent that lives inside the framework at `core/framework/agents/hive_coder/`. Give it a natural-language specification and it produces a complete agent package -- goal definition, node prompts, edge routing, MCP tool wiring, tests, and all boilerplate files.

```bash
# Launch the Coder directly
hive code

# Or escalate from any running agent (TUI)
Ctrl+E  # or /coder in chat
```

The Coder ships with:

- **Reference documentation** -- anti-patterns, construction guide, and design patterns baked into its system prompt
- **Guardian watchdog** -- an event-driven monitor that catches agent failures and triggers automatic remediation
- **Coder Tools MCP server** -- file I/O, fuzzy-match editing, git snapshots, and sandboxed shell execution (`tools/coder_tools_server.py`)
- **Test generation** -- structural tests for forever-alive agents that don't hang on `runner.run()`

#### Multi-Graph Agent Runtime

`AgentRuntime` now supports loading, managing, and switching between multiple agent graphs within a single session. Six new lifecycle tools give agents (and the TUI) full control:

```python
# Load a second agent into the runtime
await runtime.add_graph("exports/deep_research_agent")

# Tools available to agents:
# load_agent, unload_agent, start_agent, restart_agent, list_agents, get_user_presence
```

The Hive Coder uses multi-graph internally -- when you escalate from a worker agent, the Coder loads as a separate graph while the worker stays alive in the background.

#### TUI Revamp

The Terminal UI gets a ground-up rebuild with five major additions:

- **Agent Picker** (Ctrl+A) -- tabbed modal screen for browsing Your Agents, Framework agents, and Examples with metadata badges (node count, tool count, session count, tags)
- **Runtime-optional startup** -- TUI launches without a pre-loaded agent, showing the picker on first open
- **Live streaming pane** -- dedicated RichLog widget shows LLM tokens as they arrive, replacing the old one-token-per-line display
- **PDF attachments** -- `/attach` and `/detach` commands with native OS file dialog (macOS, Linux, Windows)
- **Multi-graph commands** -- `/graphs`, `/graph <id>`, `/load <path>`, `/unload <id>` for managing agent graphs in-session

#### Provider-Agnostic LLM Support

Hive is no longer Anthropic-only. v0.5.1 adds first-class support for:

- **Claude Code subscriptions** -- `use_claude_code_subscription: true` in `~/.hive/configuration.json` reads OAuth tokens from `~/.claude/.credentials.json` with automatic refresh
- **OpenAI-compatible endpoints** -- `api_base` config routes traffic through any compatible API (Azure OpenAI, vLLM, Ollama, etc.)
- **Any LiteLLM model** -- `RuntimeConfig` now passes `api_key`, `api_base`, and `extra_kwargs` through to LiteLLM

The quickstart script auto-detects Claude Code subscriptions and ZAI Code installations.

---

### What's New

#### Architecture & Runtime

- **Hive Coder meta-agent** -- Natural-language agent builder with reference docs, guardian watchdog, and `hive code` CLI command. (@TimothyZhang7)
- **Multi-graph agent sessions** -- `add_graph`/`remove_graph` on AgentRuntime with 6 lifecycle tools (`load_agent`, `unload_agent`, `start_agent`, `restart_agent`, `list_agents`, `get_user_presence`). (@TimothyZhang7)
- **Claude Code subscription support** -- OAuth token refresh via `use_claude_code_subscription` config, auto-detection in quickstart, LiteLLM header patching. (@TimothyZhang7)
- **OpenAI-compatible endpoint support** -- `api_base` and `extra_kwargs` in `RuntimeConfig` for any OpenAI-compatible API. (@TimothyZhang7)
- **Remove deprecated node types** -- Delete `FlexibleGraphExecutor`, `WorkerNode`, `HybridJudge`, `CodeSandbox`, `Plan`, `FunctionNode`, `LLMNode`, `RouterNode`. Deprecated types (`llm_tool_use`, `llm_generate`, `function`, `router`, `human_input`) now raise `RuntimeError` with migration guidance. (@TimothyZhang7)
- **Interactive credential setup** -- Guided `CredentialSetupSession` with health checks and encrypted storage, accessible via `hive setup-credentials` or automatic prompting on credential errors. (@RichardTang-Aden)
- **Pre-start confirmation prompt** -- Interactive prompt before agent execution allowing credential updates or abort. (@RichardTang-Aden)
- **Event bus multi-graph support** -- `graph_id` on events, `filter_graph` on subscriptions, `ESCALATION_REQUESTED` event type, `exclude_own_graph` filter. (@TimothyZhang7)

#### TUI Improvements

- **In-app agent picker** (Ctrl+A) -- Tabbed modal for browsing agents with metadata badges (nodes, tools, sessions, tags). (@TimothyZhang7)
- **Runtime-optional TUI startup** -- Launches without a pre-loaded agent, shows agent picker on startup. (@TimothyZhang7)
- **Hive Coder escalation** (Ctrl+E) -- Escalate to Hive Coder and return; also available via `/coder` and `/back` chat commands. (@TimothyZhang7)
- **PDF attachment support** -- `/attach` and `/detach` commands with native OS file dialog. (@TimothyZhang7)
- **Streaming output pane** -- Dedicated RichLog widget for live LLM token streaming. (@TimothyZhang7)
- **Multi-graph TUI commands** -- `/graphs`, `/graph <id>`, `/load <path>`, `/unload <id>`. (@TimothyZhang7)
- **Agent Guardian watchdog** -- Event-driven monitor that catches secondary agent failures and triggers automatic remediation, with `--no-guardian` CLI flag. (@TimothyZhang7)

#### New Tool Integrations

| Tool                   | Description                                                                                                                                                            | Contributor        |
| ---------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------ |
| **Discord**            | 4 MCP tools (`discord_list_guilds`, `discord_list_channels`, `discord_send_message`, `discord_get_messages`) with rate-limit retry and channel filtering               | @mishrapravin114   |
| **Exa Search API**     | 4 AI-powered search tools (`exa_search`, `exa_find_similar`, `exa_get_contents`, `exa_answer`) with neural/keyword search, domain filters, and citation-backed answers | @JeetKaria06       |
| **Razorpay**           | 6 payment processing tools for payments, invoices, payment links, and refunds with HTTP Basic Auth                                                                     | @shivamshahi07     |
| **Google Docs**        | Document creation, reading, and editing with OAuth credential support                                                                                                  | @haliaeetusvocifer |
| **Gmail enhancements** | Expanded mail operations for inbox management                                                                                                                          | @bryanadenhq       |

#### Infrastructure

- **Default node type → `event_loop`** -- `NodeSpec.node_type` defaults to `"event_loop"` instead of `"llm_tool_use"`. (@TimothyZhang7)
- **Default `max_node_visits` → 0 (unlimited)** -- Nodes default to unlimited visits, reducing friction for feedback loops and forever-alive agents. (@TimothyZhang7)
- **Remove `function` field from NodeSpec** -- Follows deprecation of `FunctionNode`. (@TimothyZhang7)
- **LiteLLM OAuth patch** -- Correct header construction for OAuth tokens (remove `x-api-key` when Bearer token is present). (@TimothyZhang7)
- **Orchestrator config centralization** -- Reads `api_key`, `api_base`, `extra_kwargs` from centralized `~/.hive/configuration.json`. (@TimothyZhang7)
- **System prompt datetime injection** -- All system prompts now include current date/time for time-aware agent behavior. (@TimothyZhang7)
- **Utils module exports** -- Proper `__init__.py` exports for the utils module. (@Siddharth2624)
- **Increased default max_tokens** -- Opus 4.6 defaults to 32768, Sonnet 4.5 to 16384 (up from 8192). (@TimothyZhang7)

---

### Bug Fixes

- Flush WIP accumulator outputs on cancel/failure so edge conditions see correct values on resume
- Stall detection state preserved across resume (no more resets on checkpoint restore)
- Skip client-facing blocking for event-triggered executions (timer/webhook)
- Executor retry override scoped to actual EventLoopNode instances only
- Add `_awaiting_input` flag to EventLoopNode to prevent input injection race conditions
- Fix TUI streaming display (tokens no longer appear one-per-line)
- Fix `_return_from_escalation` crash when ChatRepl widgets not yet mounted
- Fix tools registration problems for Google Docs credentials (@RichardTang-Aden)
- Fix email agent version conflicts (@RichardTang-Aden)
- Fix coder tool timeouts (120s for tests, 300s cap for commands)

### Documentation

- Clarify installation and prevent root pip install misuse (@paarths-collab)

---

### Agent Updates

- **Email Inbox Management** -- Consolidate `gmail_inbox_guardian` and `inbox_management` into a single unified agent with updated prompts and config. (@RichardTang-Aden, @bryanadenhq)
- **Job Hunter** -- Updated node prompts, config, and agent metadata; added PDF resume selection. (@bryanadenhq)
- **Deep Research Agent** -- Revised node implementations with updated prompts and output handling.
- **Tech News Reporter** -- Revised node prompts for improved output quality.
- **Vulnerability Assessment** -- Expanded prompts with more detailed assessment instructions. (@bryanadenhq)

---

### Breaking Changes

- **Deprecated node types raise `RuntimeError`** -- `llm_tool_use`, `llm_generate`, `function`, `router`, `human_input` now fail instead of warning. Migrate to `event_loop`.
- **`NodeSpec.node_type` defaults to `"event_loop"`** (was `"llm_tool_use"`)
- **`NodeSpec.max_node_visits` defaults to `0` / unlimited** (was `1`)
- **`NodeSpec.function` field removed** -- `FunctionNode` is deleted; use event_loop nodes with tools instead.

---

### Community Contributors

A huge thank you to everyone who contributed to this release:

- **Richard Tang** (@RichardTang-Aden) -- Interactive credential setup, pre-start confirmation, email agent consolidation, tool registration fixes, lint and formatting
- **Pravin Mishra** (@mishrapravin114) -- Discord integration with 4 MCP tools
- **Jeet Karia** (@JeetKaria06) -- Exa Search API integration with 4 AI-powered search tools
- **Shivam Shahi** (@shivamshahi07) -- Razorpay payment processing integration
- **Siddharth Varshney** (@Siddharth2624) -- Utils module exports
- **@haliaeetusvocifer** -- Google Docs integration with OAuth support
- **Bryan** (@bryanadenhq) -- PDF selection, inbox agent fixes, Job Hunter and Vulnerability Assessment updates
- **@paarths-collab** -- Documentation improvements

---

### Upgrading

```bash
git pull origin main
uv sync
```

#### Migration Guide

If your agents use deprecated node types, update them:

```python
# Before (v0.5.0) -- these now raise RuntimeError
NodeSpec(node_type="llm_tool_use", ...)
NodeSpec(node_type="function", function=my_func, ...)

# After (v0.5.1) -- use event_loop for everything
NodeSpec(node_type="event_loop", ...)  # or just omit node_type (it's the default now)
```

If your agents set `max_node_visits=1` explicitly, they'll still work. The only change is the _default_ -- new agents without an explicit value now get unlimited visits.

To try the new Hive Coder:

```bash
# Launch Coder directly
hive code

# Or from TUI -- press Ctrl+E to escalate
hive tui
```
