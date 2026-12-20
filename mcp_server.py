from typing import Literal
from mcp.server.mcpserver import MCPServer
import ollama
from nodes import (add_node, path_summary_collection, node_exists_in_db, convert_branch,
                   merge_preview as preview_nodes, merge_nodes, list_tips)

mcp = MCPServer("gitGPT")


def call_model(messages):
    reply = ollama.chat(model="qwen2.5:1.5b", messages=messages)
    return reply["message"]["content"]


@mcp.tool()
def chat(content: str, parent_id: str | None = None) -> dict:
    """Send a message and get a reply. Returns reply and node_id.
    Pass the returned node_id as parent_id on the next call to continue the conversation."""
    if parent_id is not None and not node_exists_in_db(parent_id):
        return {"error": f"parent_id '{parent_id}' not found"}
    curr = add_node(role="user", content=content, parent_id=parent_id)
    messages = path_summary_collection(curr.id)
    text = call_model(messages)
    assist = add_node(role="assistant", content=text, parent_id=curr.id)
    return {"reply": text, "node_id": assist.id}


@mcp.tool()
def branch(node_id: str) -> dict:
    """Mark a node as a branch point, computing a summary of the conversation up to that point.
    Use this before diverging the conversation in a new direction."""
    try:
        result = convert_branch(node_id)
    except ValueError as e:
        return {"error": str(e)}
    return {"status": "Branch created", "branch_id": result.branch_id}


@mcp.tool()
def rollback(node_id: str) -> dict:
    """Roll back to a previous message node. Returns the node_id to use as parent_id
    in the next chat call to resume the conversation from that point."""
    if not node_exists_in_db(node_id):
        return {"error": f"node_id '{node_id}' not found"}
    return {"status": "Ready to resume from this node", "node_id": node_id}


@mcp.tool()
def list_branches() -> list[dict]:
    """List the latest node of every branch, newest first.
    Use this to find node_ids to merge, or to resume from in a new session."""
    return list_tips()


@mcp.tool()
def merge_preview(node_a: str, node_b: str) -> dict:
    """Compare two branches before merging them. Does not change the conversation graph.
    Always call this first, show the user the similarities and differences, and ask whether
    to keep branch A, branch B, or both, and how to settle any contradiction."""
    try:
        return preview_nodes(node_a, node_b).model_dump()
    except ValueError as e:
        return {"error": str(e)}


@mcp.tool()
def merge(node_a: str, node_b: str, choice: Literal["a", "b", "both"], note: str | None = None) -> dict:
    """Merge two branches using the choice the user made after seeing merge_preview.
    Pass the same node_a and node_b, in the same order. Put any decision the user made about a
    contradiction in note. Use the returned node_id as parent_id in the next chat call."""
    try:
        merged = merge_nodes(node_a, node_b, choice, note)
    except ValueError as e:
        return {"error": str(e)}
    return {"status": "Merged", "node_id": merged.id, "content": merged.content}


if __name__ == "__main__":
    mcp.run()
