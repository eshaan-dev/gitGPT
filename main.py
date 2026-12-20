from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel
import ollama
import logging
from typing import Literal
from nodes import (add_node, path_summary_collection, node_exists_in_db, convert_branch,
                   merge_preview, merge_nodes, list_tips)


app = FastAPI()
logging.basicConfig(level=logging.DEBUG)
logger = logging.getLogger(__name__)

class BranchRequest(BaseModel):
     node_id: str
class Turn(BaseModel):
    content: str
    parent_id: str | None = None
class PreviewRequest(BaseModel):
    node_a: str
    node_b: str
class MergeRequest(PreviewRequest):
    choice: Literal["a", "b", "both"]
    note: str | None = None


def call_model(messages):
    last = messages[-1]["content"]
    reply = ollama.chat(model="qwen2.5:1.5b", messages=messages)
    return reply["message"]["content"]


@app.post('/chat')
def chat(turn: Turn):
    if turn.parent_id is not None and not node_exists_in_db(turn.parent_id):
        raise HTTPException(status_code=404, detail="parent_id not found")
    curr = add_node(role="user", content=turn.content, parent_id = turn.parent_id)
    messages = path_summary_collection(curr.id)
    logger.info(f"parent_id={turn.parent_id}, history length={len(messages)}")
    logger.debug(f"MESSAGES SENT TO MODEL: {messages}")
    text = call_model(messages)
    assist = add_node(role="assistant", content=text, parent_id = curr.id)
    return {"reply": text, "node_id": assist.id}


@app.post('/branch')
def branch(branchreq: BranchRequest):
    try:
        new_node = convert_branch(branchreq.node_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"Status": "Branch created", "id": new_node.branch_id}


@app.get('/branches')
def branches():
    return list_tips()


@app.post('/merge/preview')
def preview(req: PreviewRequest):
    """Similarities and differences between two branches. Creates nothing in the graph."""
    try:
        return merge_preview(req.node_a, req.node_b)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post('/merge')
def merge(req: MergeRequest):
    """Commit the merge the user chose. Continue chatting from the returned node_id."""
    try:
        merged = merge_nodes(req.node_a, req.node_b, req.choice, req.note)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"node_id": merged.id, "content": merged.content}

@app.post('/visualize')
def visualize(messages):
    """build out a graph that shows the messages overall thing."""
    return
