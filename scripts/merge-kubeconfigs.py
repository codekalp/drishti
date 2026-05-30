"""
Merges all *.yaml kubeconfigs in /clusters into a single multi-context file.
Each filename stem becomes the context name (e.g. k3s-lab.yaml → context "k3s-lab").
Output is written to /tmp/merged-kubeconfig.yaml.
"""
import glob
import os
import sys
import yaml

CLUSTERS_DIR = "/clusters"
OUTPUT = "/tmp/merged-kubeconfig.yaml"

files = sorted(
    f for f in glob.glob(f"{CLUSTERS_DIR}/*.yaml") + glob.glob(f"{CLUSTERS_DIR}/*.yml")
    if not os.path.basename(f).startswith("merged")
)

if not files:
    print(f"[mcp-init] ERROR: no kubeconfig files found in {CLUSTERS_DIR}", flush=True)
    sys.exit(1)

merged = {
    "apiVersion": "v1",
    "kind": "Config",
    "clusters": [],
    "users": [],
    "contexts": [],
    "current-context": "",
}

for f in files:
    name = os.path.splitext(os.path.basename(f))[0]
    cfg = yaml.safe_load(open(f))

    cluster_entry = cfg["clusters"][0]
    cluster_entry["name"] = name

    user_entry = cfg["users"][0] if cfg.get("users") else {"name": name, "user": {}}
    user_entry["name"] = name

    context_entry = cfg["contexts"][0]
    context_entry["name"] = name
    context_entry["context"]["cluster"] = name
    context_entry["context"]["user"] = name

    merged["clusters"].append(cluster_entry)
    merged["users"].append(user_entry)
    merged["contexts"].append(context_entry)

    if not merged["current-context"]:
        merged["current-context"] = name

    print(f"[mcp-init] added context: {name}", flush=True)

yaml.dump(merged, open(OUTPUT, "w"))
print(f"[mcp-init] merged {len(files)} cluster(s) → {OUTPUT}", flush=True)
