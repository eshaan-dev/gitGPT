# gitGPT

Git-style version control for LLM conversations. Every message is a node with a parent
pointer. You can branch from any message, roll back, and merge two branches back together.
It runs on a local Ollama model (`qwen2.5:1.5b`) and stores everything in SQLite.

## Setup

```bash
ollama pull qwen2.5:1.5b
uv sync
```

## Use it from an MCP client (Claude Code, Claude Desktop, ...)

```bash
claude mcp add gitgpt -- uv run --directory /absolute/path/to/gitGPT python mcp_server.py
```

| Tool | What it does |
|---|---|
| `chat(content, parent_id?)` | Sends a message and returns the reply and its `node_id`. Pass that id as `parent_id` to continue. |
| `branch(node_id)` | Saves a checkpoint summary at a node before you go in a new direction. |
| `rollback(node_id)` | Checks a node exists so you can continue from it. |
| `list_branches()` | Lists the latest node of every branch. |
| `merge_preview(node_a, node_b)` | Shows what the two branches share, what each added, and where they disagree. Changes nothing. |
| `merge(node_a, node_b, choice, note?)` | Creates a merge node. `choice` is `a`, `b` or `both`. `note` records the user's decision. |

## Use it from the terminal

```bash
uv run fastapi dev main.py     # API on :8000
uv run python parse.py         # chat client
```

Client commands are `/branch`, `/branches`, `/rollback <id>`, `/merge <id>` (merges that
branch into the one you're on) and `exit`.

The API and the MCP server share one database, `gitgpt.db` next to the code. You can
change it with the `GITGPT_DB` environment variable.

## Tests

```bash
uv run python -m unittest -v
```

The tests fake the model, so they run without Ollama.
