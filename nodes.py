import os
import uuid
import sqlite3
import ollama
import logging
from pathlib import Path
from pydantic import BaseModel, ConfigDict

# Cache in front of SQLite. Always read through get_node(), never directly.
node_collection = {}

logger = logging.getLogger(__name__)

# Anchored to this file: MCP clients start the server from an arbitrary directory,
# and a relative path would give each of them a different database.
DB_PATH = os.environ.get("GITGPT_DB") or str(Path(__file__).with_name("gitgpt.db"))

def _init_db():
    con = sqlite3.connect(DB_PATH)
    con.execute("""
        CREATE TABLE IF NOT EXISTS nodes (
            id TEXT PRIMARY KEY,
            parent_id TEXT,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            branch_id TEXT,
            recent_summary TEXT,
            rolling_summary TEXT,
            distance INTEGER NOT NULL DEFAULT 0,
            merge_parent_id TEXT
        )
    """)
    # Databases created before merge existed don't have this column yet.
    columns = [row[1] for row in con.execute("PRAGMA table_info(nodes)")]
    if "merge_parent_id" not in columns:
        con.execute("ALTER TABLE nodes ADD COLUMN merge_parent_id TEXT")
    con.execute("""
        CREATE TABLE IF NOT EXISTS merge_previews (
            node_a TEXT NOT NULL,
            node_b TEXT NOT NULL,
            base_id TEXT,
            background TEXT NOT NULL,
            summary_a TEXT NOT NULL,
            summary_b TEXT NOT NULL,
            comparison TEXT NOT NULL,
            PRIMARY KEY (node_a, node_b)
        )
    """)
    con.commit()
    con.close()

def _save_node(node):
    """Plain INSERT: history is append-only, so an id collision must fail, not overwrite."""
    con = sqlite3.connect(DB_PATH)
    con.execute(
        "INSERT INTO nodes (id, parent_id, role, content, distance, merge_parent_id) VALUES (?,?,?,?,?,?)",
        (node.id, node.parent_id, node.role, node.content, node.distance, node.merge_parent_id)
    )
    con.commit()
    con.close()

def _save_branch(node_id, branch_id, summary):
    """Write a checkpoint once. Returns False if another process already wrote one."""
    con = sqlite3.connect(DB_PATH)
    cur = con.execute(
        "UPDATE nodes SET branch_id=?, recent_summary=?, rolling_summary=? WHERE id=? AND branch_id IS NULL",
        (branch_id, summary.recent_summary, summary.rolling_summary, node_id)
    )
    con.commit()
    con.close()
    return cur.rowcount == 1

def _load_node(node_id):
    con = sqlite3.connect(DB_PATH)
    row = con.execute(
        "SELECT id, parent_id, role, content, branch_id, recent_summary, rolling_summary, distance, merge_parent_id "
        "FROM nodes WHERE id=?", (node_id,)
    ).fetchone()
    con.close()
    if row is None:
        return None
    nid, parent_id, role, content, branch_id, recent, rolling, distance, merge_parent_id = row
    summary = Branch(recent_summary=recent, rolling_summary=rolling) if recent is not None else None
    node_collection[nid] = Node(id=nid, parent_id=parent_id, role=role, content=content, branch_id=branch_id,
                                summary=summary, distance=distance, merge_parent_id=merge_parent_id)
    return node_collection[nid]

def get_node(node_id):
    """Cache first, then SQLite, so nodes written by another process are still found."""
    return node_collection.get(node_id) or _load_node(node_id)

class Branch(BaseModel):
    recent_summary: str
    rolling_summary: str

class MergePreview(BaseModel):
    node_a: str
    node_b: str
    base_id: str | None
    background: str
    summary_a: str
    summary_b: str
    comparison: str

class Node(BaseModel):
    model_config = ConfigDict(frozen=False)
    id: str
    parent_id: str | None
    role: str
    content: str
    branch_id: str | None = None
    summary: Branch | None = None
    distance: int = 0
    merge_parent_id: str | None = None



_init_db()

def model_summary(message):
    reply = ollama.chat(model="qwen2.5:1.5b", messages=message)
    return reply["message"]["content"]

def add_node(parent_id, role, content):
    node_id = str(uuid.uuid4())[:8]
    distance = 0
    parent = get_node(parent_id)
    if parent is not None:
        if parent.distance == 10:
            summary_id = str(uuid.uuid4())[:8]
            summary_node = Node(id=summary_id, parent_id=parent_id, role="system", content=summarize(parent_id)[1])
            distance = 0
            _save_node(summary_node)
            node_collection[summary_id] = summary_node
            parent_id = summary_id
            logging.debug(f"SUMMARY NODE CONTENT: {summary_node.content}")
        else:
            distance = parent.distance + 1
    new_node = Node(id=node_id, parent_id=parent_id, role=role, content=content, distance = distance)
    logging.info(f"node={new_node.id} role={new_node.role} distance={new_node.distance} parent={new_node.parent_id}")
    _save_node(new_node)
    node_collection[node_id] = new_node
    return new_node

def node_exists_in_db(node_id: str):
    return get_node(node_id) is not None

def convert_branch(node_id: str):
    node = get_node(node_id)
    if node is None:
        raise ValueError(f"node '{node_id}' not found")
    if node.branch_id is not None:
        raise ValueError(f"node '{node_id}' already has branch '{node.branch_id}'")

    # Summarize first, mark second: if the model fails, the node is left untouched.
    recent, rolling = summarize(node_id)
    branch_id = str(uuid.uuid4())[:8]
    if not _save_branch(node_id, branch_id, Branch(recent_summary=recent, rolling_summary=rolling)):
        _load_node(node_id)
        raise ValueError(f"node '{node_id}' was just branched by another client")
    return _load_node(node_id)


def path_to_root(node_id: str):
    path = []
    while node_id is not None:
        node = get_node(node_id)
        path.append({"role": node.role, "content": node.content})
        node_id = node.parent_id
    return list(reversed(path))


def path_summary_collection(node_id: str, stop_at=frozenset()):
    """Messages from the nearest summary down to node_id, oldest first.
    Needs no length limit: add_node guarantees a system node at least every 11 messages.
    stop_at: ids to stop before (merge uses it to exclude history both sides share)."""
    path = []
    while node_id is not None and node_id not in stop_at:
        node = get_node(node_id)
        path.append({"role": node.role, "content": node.content})
        if node.summary is not None:
            path.append({"role": "system", "content": node.summary.rolling_summary})
            break
        if node.role == "system":
            break
        node_id = node.parent_id
    return list(reversed(path))


def summarize(node_id: str, stop_at=frozenset()):
    """Returns [recent, rolling]. recent = new messages only, rolling = previous summary + recent."""
    path = path_summary_collection(node_id, stop_at)
    system_messages = [m for m in path if m["role"] == "system"]
    recent_messages = [m for m in path if m["role"] != "system"]
    prev_rolling = system_messages[0]["content"] if system_messages else ""
    if not recent_messages:
        return [prev_rolling, prev_rolling]

    recent_prompt = [{"role": "user", "content": (
        "Summarize the following conversation in bullet points, "
        "keeping only the most important points:\n\n"
        + "\n".join(f'{m["role"]}: {m["content"]}' for m in recent_messages)
    )}]
    recent = model_summary(recent_prompt)

    if prev_rolling:
        rolling_prompt = [{"role": "user", "content": (
            "You have a running summary of a conversation so far:\n"
            + prev_rolling
            + "\n\nNew developments to merge in:\n"
            + recent
            + "\n\nCombine them into a single concise bullet-point summary, "
            "treating the running summary as more important."
        )}]
        rolling = model_summary(rolling_prompt)
    else:
        rolling = recent
    return [recent, rolling]


# ---------- merge ----------

def ancestors(node_id: str):
    """Every node reachable from node_id (itself included), through both kinds of parent."""
    seen = set()
    stack = [node_id]
    while stack:
        current = stack.pop()
        if current is None or current in seen:
            continue
        seen.add(current)
        node = get_node(current)
        stack += [node.parent_id, node.merge_parent_id]
    return seen


def find_merge_base(common):
    """The newest shared node: a common ancestor that is not the parent of another one.
    Repeated cross-merges can leave several; min() just makes the pick deterministic."""
    parents = set()
    for node_id in common:
        node = get_node(node_id)
        parents |= {node.parent_id, node.merge_parent_id}
    return min(common - parents, default=None)


def _load_preview(node_a, node_b):
    con = sqlite3.connect(DB_PATH)
    row = con.execute(
        "SELECT node_a, node_b, base_id, background, summary_a, summary_b, comparison "
        "FROM merge_previews WHERE node_a=? AND node_b=?", (node_a, node_b)
    ).fetchone()
    con.close()
    return MergePreview(**dict(zip(MergePreview.model_fields, row))) if row else None


def merge_preview(node_a: str, node_b: str):
    """Compare two branches without changing the graph.
    Saved, so the merge uses exactly the text the user was shown. It can't go stale:
    a node's history never changes once written."""
    for node_id in (node_a, node_b):
        if not node_exists_in_db(node_id):
            raise ValueError(f"node '{node_id}' not found")
    saved = _load_preview(node_a, node_b)
    if saved:
        return saved

    ancestors_a, ancestors_b = ancestors(node_a), ancestors(node_b)
    if node_a in ancestors_b or node_b in ancestors_a:
        raise ValueError("nothing to merge: one node already contains the other")
    common = ancestors_a & ancestors_b
    base_id = find_merge_base(common)

    background = ""
    if base_id is not None:
        base = get_node(base_id)
        # A /branch checkpoint already paid for this summary.
        background = base.summary.rolling_summary if base.summary else summarize(base_id)[1]
    summary_a = summarize(node_a, stop_at=common)[1]
    summary_b = summarize(node_b, stop_at=common)[1]
    comparison = model_summary([{"role": "user", "content": (
        "Two branches of the same conversation went in different directions.\n\n"
        "Branch A:\n" + summary_a
        + "\n\nBranch B:\n" + summary_b
        + "\n\nList their similarities, then their differences. "
        "Point out anything where they contradict each other."
    )}])

    preview = MergePreview(node_a=node_a, node_b=node_b, base_id=base_id, background=background,
                           summary_a=summary_a, summary_b=summary_b, comparison=comparison)
    con = sqlite3.connect(DB_PATH)
    # OR IGNORE: if two clients previewed at once, the first one saved wins for both.
    con.execute("INSERT OR IGNORE INTO merge_previews (node_a, node_b, base_id, background, summary_a, summary_b, "
                "comparison) VALUES (?,?,?,?,?,?,?)", tuple(preview.model_dump().values()))
    con.commit()
    con.close()
    return _load_preview(node_a, node_b)


def merge_nodes(node_a: str, node_b: str, choice: str, note: str | None = None):
    """Create a node with two parents. choice: "a", "b" or "both". note: the user's own decision."""
    if choice not in ("a", "b", "both"):
        raise ValueError("choice must be 'a', 'b' or 'both'")
    preview = merge_preview(node_a, node_b)

    # Assembled in code, not by the model, so nothing the user approved can be dropped.
    parts = ["Two branches of this conversation were merged. Continue from this context."]
    if preview.background:
        parts.append("Before the branches split:\n" + preview.background)
    if choice in ("a", "both"):
        parts.append("Branch A:\n" + preview.summary_a)
    if choice in ("b", "both"):
        parts.append("Branch B:\n" + preview.summary_b)
    if choice != "both":
        parts.append("The user kept only this branch and discarded the other one.")
    if note:
        parts.append("The user's decision, which overrides anything above:\n" + note)

    merged = Node(id=str(uuid.uuid4())[:8], parent_id=node_a, merge_parent_id=node_b,
                  role="system", content="\n\n".join(parts))
    _save_node(merged)
    node_collection[merged.id] = merged
    return merged


def list_tips():
    """The latest node of every branch. Asks SQLite directly so other processes' nodes show up."""
    con = sqlite3.connect(DB_PATH)
    rows = con.execute("""
        SELECT id, role, content FROM nodes WHERE id NOT IN (
            SELECT parent_id FROM nodes WHERE parent_id IS NOT NULL
            UNION SELECT merge_parent_id FROM nodes WHERE merge_parent_id IS NOT NULL
        ) ORDER BY rowid DESC
    """).fetchall()
    con.close()
    return [{"node_id": nid, "role": role, "content": content[:100]} for nid, role, content in rows]
