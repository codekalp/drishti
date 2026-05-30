"""
LangGraph ReAct agent.

LangGraph models an AI agent as a graph of nodes connected by edges.
Each node is a Python function that reads the current state and returns
an update to it.  Edges decide which node to visit next.

The pattern used here is called ReAct (Reason + Act):
  - Reason: ask the LLM what to do next
  - Act:    execute a tool (kubectl call) based on what the LLM said
  - Repeat until the LLM has enough information to give a final answer

Graph shape:

    START
      │
      ▼
  call_model  ◄─────────────────────┐
      │                             │
      │  LLM returned tool_calls?   │
      ├── yes ──► tools ────────────┘   (ToolNode runs all requested tools)
      │
      └── no  ──► END   (LLM produced a plain text answer — we're done)

Multi-cluster: all clusters share one compiled graph and one MCP server.
The active cluster is stored in AgentState and injected into every tool call
automatically — the LLM never needs to know about the `context` argument.
"""

from typing import Annotated

from langchain_core.messages import SystemMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode, tools_condition
from typing_extensions import TypedDict

from llm import get_llm
from prompts import SYSTEM_PROMPT
from tools import get_tools


# ── State ─────────────────────────────────────────────────────────────────────
class AgentState(TypedDict):
    messages: Annotated[list, add_messages]


_app = None


def build_graph():
    """Called once at startup after load_tools()."""
    global _app

    tools = get_tools()
    llm_with_tools = get_llm().bind_tools(tools)

    # ── Node 1: call_model ────────────────────────────────────────────────────
    def call_model(state: AgentState):
        messages = [SystemMessage(content=SYSTEM_PROMPT)] + state["messages"]
        response = llm_with_tools.invoke(messages)
        return {"messages": [response]}

    # ── Node 2: tools ─────────────────────────────────────────────────────────
    # awrap_tool_call is ToolNode's built-in hook for intercepting every tool
    # call before execution.  We use it to inject context=<cluster> so the LLM
    # never has to pass it manually.
    async def inject_context(request, execute):
        cfg = request.runtime.config if request.runtime else {}
        cluster = cfg.get("configurable", {}).get("cluster", "")
        if cluster:
            patched_call = {**request.tool_call, "args": {**request.tool_call["args"]}}
            patched_call["args"].setdefault("context", cluster)
            request = request.override(tool_call=patched_call)
        return await execute(request)

    # ── Wire the graph ────────────────────────────────────────────────────────
    graph = StateGraph(AgentState)
    graph.add_node("call_model", call_model)
    graph.add_node("tools", ToolNode(tools, awrap_tool_call=inject_context))

    graph.add_edge(START, "call_model")
    graph.add_conditional_edges("call_model", tools_condition)
    graph.add_edge("tools", "call_model")

    # ── Checkpointer (session memory) ─────────────────────────────────────────
    # MemorySaver stores AgentState in RAM keyed by thread_id (= session_id).
    _app = graph.compile(checkpointer=MemorySaver())
    print("[agent] graph built")
    return _app


def get_app():
    return _app
