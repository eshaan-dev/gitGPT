# gitGPT

Version control for LLM conversations.

I kept running into the same problem with chat assistants: I'd have a good conversation going,
want to try a different direction, and the only way to do it was to keep typing and wreck the
thread I already had (or start over and lose all the context). Conversations already work a lot
like code history, so I gave them git.

Every message is a node with a pointer to its parent. From there you get:

- **branch**: start a new direction from any message. The old path stays where it was.
- **rollback**: jump back to any earlier message and keep going from there.
- **merge**: bring two branches back together. You see what each side added and where they
  disagree, then decide what to keep.

Everything runs locally on Ollama (`qwen2.5:1.5b` by default) and is saved to SQLite, so nothing
is lost when the server restarts. You can drive it from the terminal client, the HTTP API, or any
MCP client like Claude Code.

## Running it

You need [Ollama](https://ollama.com) and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/eshaan-dev/gitGPT.git
cd gitGPT
uv sync
ollama pull qwen2.5:1.5b
```

Ollama has to be running (open the app or run `ollama serve`).

### Terminal

Two terminals:

```bash
uv run fastapi dev main.py     # API on localhost:8000
uv run python parse.py         # chat client
```

The API docs are at `http://localhost:8000/docs` once the server is up.

Type normally to chat. Each reply prints its node id, which is how you refer to it later.

```
/branch            save a checkpoint at the current message
/rollback <id>     continue from an older message (this is how you start a new branch)
/branches          list the latest message on every branch
/merge <id>        merge that branch into the one you're on
exit               quit
```

For example:

```
You: What's a good first project for learning Rust?
Assistant: ... id: 3f9a1c2e
You: How about something with networking?
Assistant: ... id: 8b20d7f1
You: /rollback 3f9a1c2e
Next message continues from 3f9a1c2e
You: What about something with graphics instead?
Assistant: ... id: c41e9a07
You: /merge 8b20d7f1
```

The networking path and the graphics path both branch off `3f9a1c2e`. The merge shows what each
one covered, asks what to keep, and continues from the merged result.

### MCP (Claude Code, Claude Desktop, etc.)

```bash
claude mcp add gitgpt -- uv run --directory /absolute/path/to/gitGPT python mcp_server.py
```

Restart the client and just ask for it in plain English ("use gitgpt to plan a trip, branch it
into two options, then merge them"). The tools it gets:

```
chat(content, parent_id)            send a message, get the reply and its node_id
branch(node_id)                     checkpoint a message before going a new direction
rollback(node_id)                   check a message exists so you can continue from it
list_branches()                     latest message of every branch
merge_preview(node_a, node_b)       compare two branches, doesn't change anything
merge(node_a, node_b, choice, note) commit the merge (choice is a, b or both)
```

The tool descriptions tell the client to show you the preview and ask before it merges, so the
decision stays with you.

The API and the MCP server read and write the same database (`gitgpt.db` next to the code), so a
conversation started in one shows up in the other. Set `GITGPT_DB` to use a different file.

### HTTP API

| Endpoint | Body | Returns |
|---|---|---|
| `POST /chat` | `{"content", "parent_id"}` | `{"reply", "node_id"}`. Use `parent_id: null` to start a new conversation. |
| `POST /branch` | `{"node_id"}` | `{"Status", "id"}` |
| `GET /branches` | | the latest message of every branch |
| `POST /merge/preview` | `{"node_a", "node_b"}` | merge base, a summary of each side, and the comparison |
| `POST /merge` | `{"node_a", "node_b", "choice", "note"}` | `{"node_id", "content"}` |

An unknown `parent_id` on `/chat` returns 404. Anything else that can't be done (a node that
doesn't exist, a node that's already a branch, two branches with nothing to merge) returns 400 with
the reason.

## How it works

### Context stays small

A 1.5B model can't take a long history, so the model never sees the whole conversation. To build
a prompt, I walk up the parent pointers from the current message and stop at the first summary I
hit. Summaries come from three places:

1. **Automatically**, every 11 messages. `add_node` inserts a summary node that folds the new
   messages into the summary before it.
2. **When you branch.** `/branch` saves a summary at that message, so every branch started from it
   gets good context without recomputing it. Summaries are only made where they're actually useful
   instead of on every message.
3. **When you merge** (below).

That means a prompt is never more than 12 messages, no matter how long the conversation gets. The
tradeoff is that older messages only survive as summaries, which lose detail.

### Merge

A merge is two steps, so you're always in the loop:

1. **Preview.** It finds the most recent message both branches share (the merge base, same idea
   as git), summarizes what each branch added after that point, and asks the model to list the
   similarities, differences and anything contradictory.
2. **Merge.** You pick branch `a`, `b` or `both`, and can add a note to settle anything that
   conflicts. It creates a new message with two parents, so the history turns from a tree into a
   DAG, same as a git merge commit.

The preview gets saved, so what's merged is exactly what you looked at, not a fresh (different)
answer from the model. The merged text is put together in code instead of by the model, so
nothing you approved gets dropped. After that it acts like any other summary: the next messages
build on top of it.

### Storage

SQLite, one table for messages and one for merge previews. Messages are never edited once they're
written. The only thing that gets added later is a branch checkpoint, and that can only happen
once per message, even if two clients try at the same time. Each process keeps a cache in front of
the database. Since messages never change, the cache can't go out of date.

## Using a different model

The model is set to `qwen2.5:1.5b` in three places: `call_model` in `main.py` and `mcp_server.py`,
and `model_summary` in `nodes.py`. Pull another Ollama model and change all three. A bigger model
writes noticeably better summaries. You could also swap `call_model` for a hosted API.

## Project layout

```
nodes.py        the graph: storing messages, building context, summaries, branch, merge
main.py         FastAPI endpoints
mcp_server.py   the same features as MCP tools
parse.py        terminal client
test_nodes.py   tests
```

## Tests

```bash
uv run python -m unittest -v
```

The tests swap the model for a fake one whose "summary" is just the list of messages it was
given. That makes it easy to check exactly what context survived, and it means the tests don't
need Ollama.

## Limitations

- When Claude drives it over MCP, the replies still come from the local model. What you're really
  getting from MCP is the branching and context management.
- Model calls block. A merge preview takes around 10 seconds on my laptop.
- The small default model's summaries can be rough.
- No users or auth yet. It's meant to run locally.

## What's next

- Let you choose what matters from each branch when you merge, instead of only picking whole branches
- A graph view of the conversation (`/visualize` is still a stub)

## License

[MIT](LICENSE)
