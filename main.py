import uuid
from contextlib import asynccontextmanager

from dotenv import load_dotenv

load_dotenv()  # reads .env into environment variables before anything else imports them

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from langchain_core.messages import AIMessage, HumanMessage
from langfuse import Langfuse
from langfuse.langchain import CallbackHandler
from pydantic import BaseModel

from agent import build_graph, get_app
from tools import list_clusters, load_tools

# Langfuse reads LANGFUSE_PUBLIC_KEY / SECRET_KEY / BASE_URL from the environment.
# This singleton must be created before the first CallbackHandler().
langfuse = Langfuse()


# ── Request / response shapes ─────────────────────────────────────────────────

class ChatRequest(BaseModel):
    message: str
    session_id: str = ""   # empty = start a new conversation
    cluster: str = ""      # which cluster to query; passed as `context` to tools


class ChatResponse(BaseModel):
    reply: str
    session_id: str        # send this back on every follow-up message
    cluster: str           # which cluster was used


# ── App startup / shutdown ────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    # 1. Connect to the kubectl-mcp container and discover its tools
    await load_tools()
    # 2. Build the LangGraph agent (needs tools loaded first)
    build_graph()
    yield
    # 3. Flush any buffered Langfuse traces before the container exits
    langfuse.flush()


app = FastAPI(title="drishti", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="static"), name="static")


# ── Routes ────────────────────────────────────────────────────────────────────

@app.get("/")
def index():
    return FileResponse("static/index.html")


@app.get("/clusters")
def clusters():
    """The UI calls this on page load to populate the cluster dropdown."""
    return {"clusters": list_clusters()}


@app.post("/chat", response_model=ChatResponse)
async def chat(request: ChatRequest):
    available = list_clusters()
    cluster = request.cluster if request.cluster in available else (available[0] if available else "")

    # Each conversation gets a unique ID.
    # The browser sends it back on every follow-up so the agent remembers context.
    session_id = request.session_id or str(uuid.uuid4())

    handler = CallbackHandler(trace_context={
        "trace_id": uuid.uuid5(uuid.NAMESPACE_DNS, session_id).hex,
        "session_id": session_id,
        "tags": [cluster],
    })

    try:
        result = await get_app().ainvoke(
            {"messages": [HumanMessage(content=request.message)]},
            config={
                # thread_id keys the MemorySaver — same session = same history
                # cluster is passed fresh every request so it's never stale
                "configurable": {"thread_id": session_id, "cluster": cluster},
                "callbacks": [handler],
            },
        )
    except Exception as exc:
        import traceback
        traceback.print_exc()
        # Clear the broken session so the next message starts fresh
        # instead of replaying a corrupt tool_calls / ToolMessage sequence.
        session_id = ""
        raise HTTPException(status_code=500, detail=str(exc))

    last_ai = next(
        (m for m in reversed(result["messages"]) if isinstance(m, AIMessage)), None
    )
    reply = last_ai.content if last_ai else "No response generated."

    return ChatResponse(reply=reply, session_id=session_id, cluster=cluster)


@app.get("/health")
def health():
    return {"status": "ok", "clusters": list_clusters()}
