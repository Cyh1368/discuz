# Discuz - let an agentic team chat and discuss

Give an analyst and a skeptic the same brief and watch them challenge each other in a browser chatroom you run on your own machine. Set each agent's instructions, model, and tools in `room.toml` and run the team with Ollama. Jump into the discussion or message an agent privately. Afterward, the saved transcript shows what each agent said and which tools it used.

## Start a room

Use Python 3.11 or later. Start the Ollama app or run `ollama serve` in a separate terminal. [Download Ollama](https://ollama.com/download)

Run these commands from the repository directory.

```sh
ollama pull qwen3:4b
python3 -m chatroom --web
```

If you already have a compatible model, skip the pull and see [Choose a model](#choose-a-model). The app uses only the Python standard library.

Open http://127.0.0.1:8765. The default task asks whether Costco's membership growth and renewal rates can support its stock valuation. Click **Start agents** to watch the head of research, bullish analyst, bearish analyst, and risk analyst discuss it.

Select **Chat room** on the left to follow the group discussion. All agents start generating concurrently in each round. Each request includes the completed public messages available when it starts. An in-flight request keeps its existing context, and the next round starts after all agents finish. Ollama may queue requests depending on your server settings and available memory. [Ollama concurrency settings](https://docs.ollama.com/faq#how-does-ollama-handle-concurrent-requests)

Select an agent on the left to open its private thread. **Send privately** keeps the exchange in that thread. **Ask agent to post publicly** sends your instruction privately and posts the agent's generated reply to the room. For a public post, the agent sees the public discussion and that instruction. Earlier private messages stay out of its prompt. If the public room has already started and the post arrives too late for its final round, the app starts a follow-up round. A manual stop keeps discussion stopped. The local transcript records both kinds of conversation.

Click **Stop** to end the run when the stream next yields control. The run also ends at the message limit or when an agent successfully calls `finish_room`. If you send a message after the last replies have started, it may appear in the transcript without reaching an agent's prompt.

The browser server listens on loopback. To start a new room, press Ctrl+C in the terminal and run the launch command again.

```sh
cp room.toml room.local.toml
python3 -m chatroom --web --config room.local.toml --task "Your task here"
python3 -m chatroom --config room.local.toml
```

The last command opens the terminal interface. Set `room.interactive = true` to enter messages between batches of replies. Change the browser port with `--port` or choose a different run directory with `--runs-dir`.

## SEC-backed research mode

The research lead chooses tools based on the task. For the default Costco assignment, it can use `web_search` to look up the issuer and call `sec_filing_evidence` with its ticker and CIK. The tool checks the issuer match before fetching the latest matched annual or quarterly financials from EDGAR. The room records which agent requested evidence [E1]. Analysts build independent views. The lead identifies the main disagreement and asks the analysts to take a final position before closing with a checked memo. If there is no verified filing or a public post starts a follow-up, the lead still closes the discussion with a conclusion or names what remains undecided.

Open the linked primary filing in the room. Look in the run's `shared/` directory for `research-evidence.json` and `research-memo.md`. EDGAR needs no API key. For repeated institutional use, set `SEC_USER_AGENT` to your organization and contact email. [SEC access guidance](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data)

Change the task to research a different issuer. Set `research.lead` to choose the lead, which needs `sec_filing_evidence` in its tool list. Set `research.enabled = false` or remove the section for an unrestricted chat. The tool remains callable by any agent whose profile grants it. Tasks that need no SEC data can proceed without a filing.

## Configure agents

Add one `[[agents]]` block per agent. The public room’s right pane lists available tools and who can call them. Select an agent to see what its tools do.

```toml
[[agents]]
id = "editor"
label = "Editor"
instructions = """
Check the latest draft against the human's requirements.
Write revisions to shared/draft.md and explain your changes to the room.
"""
tools = ["list_files", "read_file", "write_file", "read_history"]

[agents.options]
temperature = 0.2
```

| Setting | Effect |
| --- | --- |
| `room.task` | Starting human message. `--task` overrides it for one run. |
| `room.max_messages` | Maximum completed agent replies in the main public discussion. Human messages, DMs, and explicit public posts are outside this budget. A late explicit post can start a separate follow-up with up to one reply per agent. |
| `room.max_tool_rounds` | Maximum tool-call batches per agent response. Set to zero to disable tools for the run. |
| `room.history_messages` | Zero sends all visible messages. A positive value sends the initial task, recent messages, and any messages the agent hasn’t seen yet. Enable `read_history` for older messages outside the window. |
| `ollama.url`, `ollama.timeout_seconds` | Ollama server URL and socket timeout. |
| `ollama.model`, `ollama.think`, `ollama.options` | Default model, optional thinking setting, and native Ollama generation options. Individual agents can override them. |
| `agents.id`, `agents.label`, `agents.instructions`, `agents.tools` | Unique ID, optional display name, system instructions, and tool allowlist. Omit the tools list for a text-only agent. |

If longer runs exceed the model's context window, adjust `num_ctx`, the message limit, or how much history each prompt includes. Agents with tools need a model that supports tool calling.

### Choose a model

Run `ollama list` to see the tags installed on your Ollama server. In [room.toml](room.toml), change the `model` line in the existing `[ollama]` section to one of those tags.

```toml
[ollama]
model = "qwen3.6:latest"
```

Agents inherit that model unless their own `[[agents]]` block has a `model` line. To give one agent a different model, add the line inside that agent's block, above `[agents.options]` if present.

```toml
[[agents]]
id = "reviewer"
model = "qwen3:4b"
instructions = "Review the draft and point out gaps."
```

Use the exact tags from `ollama list`. If the agent has tools enabled, choose a model that supports tool calling.

### Use an API key

Set `provider = "openai_compatible"` in the existing `[room]` section. Edit the provider section using the base URL and model name from a service that supports streaming Chat Completions.

```toml
[openai_compatible]
url = "https://openrouter.ai/api/v1"
model = "openai/gpt-4.1-nano"
api_key_env = "OPENROUTER_API_KEY"
```

Set the named environment variable in the terminal before launching the room. Keep the key out of the TOML file. The API backend sends the conversation to the configured provider. For per-agent overrides, use `api_model` and `[agents.api_options]`. To switch back, set `provider = "ollama"` and restart the app.

### Enable web search

The default agents use OpenRouter for `web_search`. Create an [OpenRouter API key](https://openrouter.ai/keys). Add `OPENROUTER_API_KEY=your-key` to `.env` in the repository directory and start the app from there. The app loads the file at startup. An existing shell variable takes precedence.

Ollama still runs the agents locally by default. Only their search queries go to OpenRouter. Each tool call uses GPT-4.1 Nano with up to one Parallel Turbo search and five results. OpenRouter charges for the search and model tokens. Expand the search entry in the chat to see its sources. To run the agents themselves on OpenRouter with the same key, set `room.provider = "openai_compatible"` in `room.toml`.

The browser UI bundles [WebTUI 0.1.10](https://github.com/webtui/webtui) locally. It renders without a CDN or a frontend build step.

## Files and tools

By default, each run gets its own directory under `runs/`.

```text
runs/room-…/
├── transcript.jsonl
├── shared/
└── agents/
    ├── head/
    ├── bull/
    ├── bear/
    └── risk/
```

- `list_files`, `read_file`, and `write_file` accept paths beginning with `own/` or `shared/`. Use the first prefix for an agent's private workspace and the second for files that other agents can access with the right tools. Put input files in the run's `shared/` folder before starting the agents.
- `write_file` creates nested directories and atomically replaces existing UTF-8 files. Each read or write is limited to 64 KiB. The built-in tools reject path traversal and symlinks. Their permissions cover file operations only. Leave the run directory under the app's control while agents work. The file restrictions apply to agents' tool calls and assume trusted local users and Python code.
- `read_history` retrieves up to 20 messages starting at a transcript message number, subject to recipient visibility.
- `finish_room` lets an authorized agent close the discussion after its final reply, subject to pending human interventions and the message limit.
- To add a custom tool, implement its handler and register its name, description, and argument fields in [chatroom/tools.py](chatroom/tools.py). Add its name to the agents that should have access. Custom handlers run as trusted Python code with the server’s permissions.

The app flushes each event to the JSONL transcript as it happens. Entries have timestamps and include messages, thread IDs, partial replies, tool calls and results, and the run's outcome. Each completed reply enters its own conversation history. The transcript and any files the agents create stay in the run directory.
