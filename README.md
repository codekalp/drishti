# drishti — Kubernetes Diagnostic AI Agent

drishti is an AI agent that diagnoses failing Kubernetes pods.
You describe a problem in plain English; drishti investigates the cluster
and tells you what's wrong, why, and how to fix it.

---

## Quick start

### Option A — you already have a cluster

```bash
git clone https://github.com/<you>/drishti.git && cd drishti

# 1. Drop your kubeconfig into clusters/ — the filename becomes the cluster name in the UI
cp /path/to/your/kubeconfig clusters/my-cluster.yaml

# 2. Configure credentials
cp .env.example .env
#    open .env and set OPENAI_API_KEY (DeepSeek key) and the two LANGFUSE_* keys
#    (generate Langfuse keys after the stack is up — see Langfuse first-time setup below)

# 3. Start the full stack
docker compose up -d

# 4. Verify everything is healthy
docker compose ps

# 5. Open the UI
open http://localhost:5000
```

### Option B — local lab with kind (no existing cluster)

```bash
git clone https://github.com/<you>/drishti.git && cd drishti

# 1. Install kind and kubectl (macOS)
brew install kind kubectl
# Linux: https://kind.sigs.k8s.io/docs/user/quick-start/#installation

# 2. Create a local cluster
kind create cluster --name drishti-lab

# 3. Export kubeconfig — rewrite 127.0.0.1 to the Docker bridge gateway
#    so kubectl-mcp (inside Docker) can reach the kind API server
GATEWAY=$(docker network inspect bridge --format '{{(index .IPAM.Config 0).Gateway}}')
kubectl config view --minify --flatten \
  | sed "s/127.0.0.1/$GATEWAY/g" \
  > clusters/kind-lab.yaml

# 4. Configure credentials
cp .env.example .env
#    open .env and set OPENAI_API_KEY

# 5. Start the full stack
docker compose up -d

# 6. Connect kind to the compose network so kubectl-mcp can reach it
KIND_CONTAINER=$(docker ps --filter name=drishti-lab-control-plane --format '{{.Names}}')
docker network connect drishti_default "$KIND_CONTAINER"

# 7. Deploy broken test apps
kubectl apply -f k8s/broken-apps/

# 8. Open the UI and ask: "why are the pods in broken-apps failing?"
open http://localhost:5000
```

### Langfuse first-time setup

Langfuse starts without API keys — generate them after the stack is up:

```bash
# 1. Open Langfuse and register
open http://localhost:4000
# Register → create a project → Settings → API Keys → copy Public Key + Secret Key

# 2. Paste the keys into .env
LANGFUSE_PUBLIC_KEY=pk-lf-...
LANGFUSE_SECRET_KEY=sk-lf-...

# 3. Restart drishti to pick them up
docker compose restart drishti
```

---

## Table of Contents

1. [How it works — High Level Design](#1-how-it-works--high-level-design)
2. [Code walkthrough — Low Level Design](#2-code-walkthrough--low-level-design)
3. [Containers and what they do](#3-containers-and-what-they-do)
4. [MCP — what it is and how to call it](#4-mcp--what-it-is-and-how-to-call-it)
5. [Observability — what we send to Langfuse](#5-observability--what-we-send-to-langfuse)
6. [MinIO — why it's there](#6-minio--why-its-there)
7. [Adding a new cluster](#7-adding-a-new-cluster)
8. [Running the stack](#8-running-the-stack)
9. [Broken apps — test scenarios](#9-broken-apps--test-scenarios)
10. [Folder structure](#10-folder-structure)

---

## 1. How it works — High Level Design

```
┌─────────────────────────────────────────────────────────────┐
│  Browser                                                    │
│  • cluster dropdown (GET /clusters)                         │
│  • type a question → POST /chat                             │
└──────────────────────────┬──────────────────────────────────┘
                           │ HTTP
                           ▼
┌─────────────────────────────────────────────────────────────┐
│  drishti  (FastAPI + LangGraph)                             │
│                                                             │
│  ReAct loop:                                                │
│    1. LLM thinks — do I need a tool?                        │
│    2. yes → call kubectl tool via MCP                       │
│    3. read the result → think again                         │
│    4. done → return answer to browser                       │
│                                                             │
│  Every step is traced to Langfuse                           │
└──────────────────────────┬──────────────────────────────────┘
                           │ HTTP (MCP protocol)
                           ▼
┌─────────────────────────────────────────────────────────────┐
│  kubectl-mcp  (one container, all clusters)                 │
│                                                             │
│  Translates AI tool calls → real kubectl commands           │
│  Reads a merged kubeconfig with one context per cluster     │
│  Runs --read-only — cannot mutate anything                  │
└──────────────────────────┬──────────────────────────────────┘
                           │ HTTPS (Kubernetes API)
                           ▼
┌─────────────────────────────────────────────────────────────┐
│  Kubernetes cluster (k3s, EKS, GKE, or any cluster)        │
└─────────────────────────────────────────────────────────────┘
```

**Key points:**
- drishti has no `kubectl` binary and no cluster credentials of its own
- the MCP server is the only thing that talks to Kubernetes — and it's read-only
- one MCP container serves all clusters via kubeconfig contexts
- adding a cluster = drop a kubeconfig file in `clusters/` and restart

---

## 2. Code walkthrough — Low Level Design

### The agent loop (ReAct)

ReAct = **Reason + Act**. The LLM alternates between thinking and running tools
until it has enough information to answer.

```
START
  │
  ▼
call_model  ◄──────────────────────────┐
  │                                    │
  │  LLM wants to call a tool?         │
  ├── yes ──► tools (ToolNode) ────────┘
  │
  └── no  ──► END  (return final answer)
```

Each box is a **node** in a LangGraph `StateGraph`.
The shared **state** is just a list of messages.
Every tool result and LLM reply gets appended to it.
On the next loop the LLM sees the full history — that's how it remembers what it already checked.

### What each file does

| File | Purpose |
|------|---------|
| `main.py` | FastAPI app — `/chat`, `/clusters`, `/health` endpoints. Validates requests with Pydantic, runs the agent, returns the reply. |
| `agent.py` | Builds the LangGraph graph. Injects `context=<cluster>` into every tool call automatically via `awrap_tool_call` so the LLM never has to think about it. |
| `llm.py` | Returns a `ChatOpenAI` pointing at DeepSeek. `temperature=0` for deterministic answers. |
| `tools.py` | Connects to the MCP server at startup, fetches all tools, filters down to core Kubernetes read tools only. |
| `prompts.py` | System prompt — agent persona, rules (read-only, no speculation, cite evidence). |
| `static/index.html` | Chat UI — cluster dropdown, message bubbles, markdown rendering. |
| `scripts/merge-kubeconfigs.py` | Runs inside the `kubectl-mcp` container at startup. Merges all `clusters/*.yaml` files into one kubeconfig with named contexts. |

### How cluster selection works

The old design ran one MCP container per cluster. The current design runs **one MCP
container for all clusters** — simpler, cheaper, easier to maintain.

```
clusters/k3s-lab.yaml  ─┐
clusters/prod.yaml      ├──► merge-kubeconfigs.py ──► merged kubeconfig
clusters/staging.yaml  ─┘                              with 3 named contexts

kubectl-mcp reads merged kubeconfig
LLM passes context=k3s-lab (or prod, or staging) on every tool call
```

The `context` argument is injected automatically in `agent.py` — the LLM just
asks for pods and drishti adds the right cluster behind the scenes.

### Key concepts explained simply

**Pydantic** — validates request/response shapes. `ChatRequest` checks the
incoming JSON has the right fields before your code runs. FastAPI uses it automatically.

**@asynccontextmanager** — runs startup code (load tools, build graph) before
the first request, and shutdown code (flush Langfuse) when the server stops.
The `yield` is where the app runs.

**MemorySaver** — stores the conversation history in RAM, keyed by `session_id`.
Same session = LLM remembers what it already looked at. New chat = fresh history.
Lost on container restart (use PostgresSaver/RedisSaver for persistence).

**awrap_tool_call** — a hook built into LangGraph's `ToolNode`. Our `inject_context`
function runs before every tool call and adds `context=<cluster>` to the args.
The LLM never has to know about it.

---

## 3. Containers and what they do

| # | Container | Port | Purpose |
|---|-----------|------|---------|
| 1 | `kubectl-mcp` | **8081**→8080 | Single MCP server for all clusters. Merges kubeconfigs at startup, exposes kubectl as AI tools. |
| 2 | `drishti` | **5000**→8000 | FastAPI AI agent + chat UI |
| 3 | `langfuse-web` | **4000**→3000 | Observability UI — traces, token counts, latency |
| 4 | `langfuse-worker` | internal | Processes trace events from Redis → ClickHouse |
| 5 | `postgres` | internal | Langfuse metadata (users, projects, API keys) |
| 6 | `clickhouse` | internal | Trace and span data (columnar DB, fast queries) |
| 7 | `redis` | internal | Job queue between langfuse-web and langfuse-worker |
| 8 | `minio` | **9091**→9000 | Object store for large trace payloads |
| — | `k3s` | 6443 | Local test cluster. Not in compose — joined to the network manually. |

![drishti chat UI](docs/screenshots/chat-ui.png)

---

## 4. MCP — what it is and how to call it

MCP (Model Context Protocol) is a standard for exposing tools to AI models over HTTP.
The server lists its tools (name + schema), and clients call them by name with arguments.

```
drishti                           kubectl-mcp                    k3s
───────                           ───────────                    ───
LLM says call get_pod_status  ──► runs kubectl describe pod  ──► Kubernetes API
                              ◄── returns text output        ◄──
LLM reads it and reasons
```

The `--read-only` flag in docker-compose blocks all mutating operations at the
server level — not in our code.

### Call it directly from the terminal

The MCP server is exposed at `http://192.168.1.200:8081`.
Responses use SSE (Server-Sent Events) — use `grep '^data:'` to extract the JSON.

```bash
# Step 1 — start a session
SESSION_ID=$(curl -s -X POST http://192.168.1.200:8081/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"curl","version":"1.0"}},"id":1}' \
  -D - 2>/dev/null | grep -i mcp-session-id | tr -d '\r' | awk '{print $2}')

# Step 2 — list tools
curl -s -X POST http://192.168.1.200:8081/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "mcp-session-id: $SESSION_ID" \
  -d '{"jsonrpc":"2.0","method":"tools/list","params":{},"id":2}' \
  | grep '^data:' | sed 's/^data: //' | python3 -m json.tool

# Step 3 — call a tool
curl -s -X POST http://192.168.1.200:8081/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "mcp-session-id: $SESSION_ID" \
  -d '{"jsonrpc":"2.0","method":"tools/call","params":{"name":"get_pods","arguments":{"namespace":"broken-apps","context":"k3s-lab"}},"id":3}' \
  | grep '^data:' | sed 's/^data: //'
```

### Tools available (filtered list — 113 of 281)

We filter the full tool list down to core Kubernetes read tools only.
Helm, Istio, Keda, Cilium, and other extension tools are excluded so the LLM
context isn't wasted on irrelevant schemas.

| Tool | kubectl equivalent |
|------|--------------------|
| `get_pods` | `kubectl get pods` |
| `get_pod_status` | `kubectl describe pod` |
| `get_previous_logs` | `kubectl logs --previous` |
| `get_events` | `kubectl get events` |
| `get_nodes` | `kubectl get nodes` |
| `get_deployments` | `kubectl get deployments` |
| `get_namespaces` | `kubectl get namespaces` |
| `get_services` | `kubectl get services` |
| `get_configmaps` | `kubectl get configmap` |

---

## 5. Observability — what we send to Langfuse

Every `/chat` request produces one trace in Langfuse with a tree of spans:

| Span | What it captures |
|------|-----------------|
| LLM span (one per LLM call) | Model, full prompt + history, reply, token counts, latency |
| Tool span (one per tool call) | Tool name, arguments, raw output, latency |
| Session | All spans from one browser tab linked by `session_id` |
| Tag | Cluster name — filter traces by cluster in the UI |

Open `http://192.168.1.200:4000` → Traces to see the full breakdown of any query.

---

## 6. MinIO — why it's there

Langfuse stores trace data in two places:
- **ClickHouse** — structured rows (metadata, token counts, timing)
- **MinIO** — raw blobs (the actual prompt text, tool output, LLM responses)

Large payloads don't fit in ClickHouse rows efficiently, so Langfuse uploads them
to MinIO and stores a reference. **Without MinIO, langfuse-worker crashes at startup.**

---

## 7. Adding a new cluster

Drop a kubeconfig file in `clusters/` and restart two containers. No code changes.

### Step 1 — Get the kubeconfig

```bash
# For any remote cluster
kubectl config view --minify --flatten > clusters/prod.yaml

# For k3s-in-Docker (like the lab setup)
docker exec k3s cat /etc/rancher/k3s/k3s.yaml \
  | sed 's/127.0.0.1/k3s/g' \
  | python3 -c "
import sys, yaml
cfg = yaml.safe_load(sys.stdin)
for c in cfg['clusters']:
    c['cluster'].pop('certificate-authority-data', None)
    c['cluster']['insecure-skip-tls-verify'] = True
print(yaml.dump(cfg))
" > clusters/prod.yaml
```

### Step 2 — Restart

```bash
docker compose restart kubectl-mcp drishti
```

`merge-kubeconfigs.py` picks up the new file automatically on restart.
The cluster appears in the UI dropdown — no other changes needed.

---

## 8. Running the stack

### Prerequisites

- Docker + Docker Compose v2
- DeepSeek API key

### Start everything

```bash
# 1. Add your kubeconfig
cp /path/to/kubeconfig clusters/k3s-lab.yaml

# 2. Set credentials
cp .env.example .env
# edit .env — set OPENAI_API_KEY

# 3. Start
docker compose up -d

# 4. Check everything is healthy
docker compose ps

# 5. Open the UI
open http://192.168.1.200:5000
```

### k3s lab setup (for local testing)

```bash
# Start k3s
docker run -d --name k3s --privileged -p 6443:6443 rancher/k3s:v1.32.5-k3s1 server

# Join it to the compose network
docker network connect drishti_default k3s

# Export kubeconfig
docker exec k3s cat /etc/rancher/k3s/k3s.yaml \
  | sed 's/127.0.0.1/k3s/g' \
  | python3 -c "
import sys, yaml
cfg = yaml.safe_load(sys.stdin)
for c in cfg['clusters']:
    c['cluster'].pop('certificate-authority-data', None)
    c['cluster']['insecure-skip-tls-verify'] = True
print(yaml.dump(cfg))
" > clusters/k3s-lab.yaml

# Deploy broken apps
kubectl --kubeconfig clusters/k3s-lab.yaml apply -f k8s/broken-apps/
```

### kind cluster setup (alternative — no Docker-in-Docker needed)

[kind](https://kind.sigs.k8s.io/) runs a Kubernetes cluster inside a single Docker container and is simpler to get running locally than k3s.

#### Prerequisites

```bash
# macOS
brew install kind kubectl

# Linux
curl -Lo ./kind https://kind.sigs.k8s.io/dl/v0.24.0/kind-linux-amd64
chmod +x ./kind && sudo mv ./kind /usr/local/bin/kind
```

#### Create the cluster

```bash
kind create cluster --name drishti-lab
```

kind writes the kubeconfig to `~/.kube/config` automatically and sets the current context to `kind-drishti-lab`.

#### Export kubeconfig for drishti

The kind API server listens on `127.0.0.1` which is unreachable from inside Docker containers.
Export a version that uses the container's gateway IP instead:

```bash
# Get the Docker bridge gateway (typically 172.17.0.1 or 172.18.0.1)
GATEWAY=$(docker network inspect bridge --format '{{(index .IPAM.Config 0).Gateway}}')

kubectl config view --minify --flatten \
  | sed "s/127.0.0.1/$GATEWAY/g" \
  > clusters/kind-lab.yaml
```

#### Join kind to the compose network (so kubectl-mcp can reach it)

```bash
# Get the kind control-plane container name
KIND_CONTAINER=$(docker ps --filter name=drishti-lab-control-plane --format '{{.Names}}')

docker network connect drishti_default "$KIND_CONTAINER"

# Restart to pick up the new kubeconfig
docker compose restart kubectl-mcp drishti
```

#### Deploy broken apps

```bash
kubectl apply -f k8s/broken-apps/
```

The cluster now appears as `kind-lab` in the drishti UI dropdown.

### Langfuse first-time setup

1. Open `http://192.168.1.200:4000`
2. Register → create project → Settings → API Keys
3. Copy keys to `.env`
4. `docker compose restart drishti`

### Day-to-day commands

```bash
docker compose logs -f drishti          # agent logs
docker compose logs -f kubectl-mcp      # MCP server logs
docker compose ps                       # health of all services
docker compose build drishti && docker compose up -d drishti  # rebuild after code changes
docker compose restart kubectl-mcp drishti  # pick up new kubeconfig files
```

---

## 9. Broken apps — test scenarios

The `k8s/broken-apps/` directory contains four deliberately broken deployments for testing drishti's diagnostic ability. Deploy them with:

```bash
kubectl apply -f k8s/broken-apps/
```

| Deployment | Failure mode | Root cause |
|---|---|---|
| `bad-image` | `ImagePullBackOff` | Image `myregistry.io/nonexistent-app:v99.0.0` does not exist |
| `memory-hog` | `CrashLoopBackOff` (OOMKilled) | Container requests 128 MB of RAM but limit is 32 Mi — OOMKiller terminates it immediately |
| `missing-config` | `CrashLoopBackOff` (exit 1) | App script exits when `DATABASE_URL` env var is absent — no Secret or ConfigMap provides it |
| `too-hungry` | `Pending` | Requests 999 Gi of memory — no node in a standard cluster has that much, so the pod is never scheduled |

These four scenarios cover the most common classes of pod failure you will encounter in real clusters:
bad image references, resource limit misconfigurations, missing environment/config, and unschedulable resource requests.

---

## 10. Folder structure

```
drishti/
│
├── clusters/                    ← one kubeconfig per cluster
│   └── k3s-lab.yaml             ← filename stem = cluster name in the UI
│
├── docs/
│   └── screenshots/             ← UI screenshots referenced in the README
│       └── chat-ui.png
│
├── config/
│   └── clickhouse/
│       └── config.d/
│           └── keeper.xml       ← enables ClickHouse built-in Keeper
│                                  (required for Langfuse migrations)
│
├── k8s/
│   └── broken-apps/             ← deliberately broken deployments for testing
│       ├── namespace.yaml
│       ├── bad-image.yaml       ← ImagePullBackOff
│       ├── memory-hog.yaml      ← OOMKilled CrashLoopBackOff
│       ├── missing-config.yaml  ← exit-1 CrashLoopBackOff (missing env var)
│       └── too-hungry.yaml      ← Pending (unschedulable resource request)
│
├── scripts/
│   └── merge-kubeconfigs.py     ← runs inside kubectl-mcp at startup,
│                                  merges all clusters/*.yaml into one file
│
├── static/
│   └── index.html               ← chat UI
│
├── agent.py                     ← LangGraph ReAct graph + context injection
├── llm.py                       ← DeepSeek via ChatOpenAI
├── main.py                      ← FastAPI routes
├── prompts.py                   ← system prompt
├── tools.py                     ← MCP tool loader + filter
│
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
├── .env                         ← secrets (gitignored)
└── .env.example
```
