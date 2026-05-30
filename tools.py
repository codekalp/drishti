"""
MCP tool loader — single server, multi-cluster.

One kubectl-mcp-server container serves all clusters.  It receives a kubeconfig
that contains multiple contexts (one per cluster).  Every tool call passes a
`context` argument to select which cluster to target.

The kubeconfig at /app/clusters/merged.yaml is generated at container startup
by the entrypoint script.  Each clusters/*.yaml file becomes one context whose
name is the filename stem (e.g. clusters/k3s-lab.yaml → context "k3s-lab").
"""

import os
from pathlib import Path

from langchain_mcp_adapters.client import MultiServerMCPClient

MCP_URL = os.environ.get("MCP_URL", "http://kubectl-mcp:8080/mcp")
CLUSTERS_DIR = Path(os.environ.get("CLUSTERS_DIR", "/app/clusters"))

# Only expose core Kubernetes read/diagnostic tools.
# The MCP server bundles helm, istio, keda, cilium and many others — we filter
# them out so the LLM context isn't bloated with irrelevant tool schemas.
_ALLOWED_PREFIXES = (
    "get_",
    "list_",
    "describe_",
    "kubectl_",
    "check_",
    "detect_",
    "diagnose_",
    "analyze_",
    "audit_",
    "explain_",
    "node_",
    "health_",
    "compare_",
    "wait_",
)

_tools: list = []

# These tools have a bug in the kubectl-mcp-server output validator —
# they return an error for pods that have no logs (e.g. ImagePullBackOff).
# get_previous_logs and get_pod_status cover the same use cases reliably.
_BROKEN_TOOLS = {"get_logs"}


def _filter_tools(tools: list) -> list:
    return [
        t for t in tools
        if t.name.startswith(_ALLOWED_PREFIXES) and t.name not in _BROKEN_TOOLS
    ]


def list_clusters() -> list[str]:
    """Derive cluster names from kubeconfig filenames in clusters/."""
    try:
        return sorted(
            p.stem for p in CLUSTERS_DIR.iterdir()
            if p.suffix in (".yaml", ".yml") and p.stem != "merged"
        )
    except FileNotFoundError:
        return []


async def load_tools() -> list:
    """
    Called once at startup. Connects to the single kubectl-mcp container and
    fetches the filtered tool list.  The same tool list is reused for every
    request — the cluster is selected per-call via the `context` argument.
    """
    global _tools
    client = MultiServerMCPClient({"k8s": {"url": MCP_URL, "transport": "streamable_http"}})
    all_tools = await client.get_tools()
    _tools = _filter_tools(all_tools)
    print(f"[tools] {len(_tools)}/{len(all_tools)} tools loaded from {MCP_URL}")
    print(f"[tools] clusters available: {list_clusters()}")
    return _tools


def get_tools() -> list:
    return _tools
