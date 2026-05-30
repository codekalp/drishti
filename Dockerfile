# ─────────────────────────────────────────────────────────────────────────────
#  drishti — AI agent container
#
#  Build:  docker compose build drishti
#  Run:    docker compose up -d drishti
# ─────────────────────────────────────────────────────────────────────────────

# Use the official slim Python image — no kubectl binary needed here because
# all kubectl work is delegated to the kubectl-mcp container over HTTP.
FROM python:3.11-slim

WORKDIR /app

# ── Install Python dependencies ───────────────────────────────────────────────
# Copy requirements first so Docker can cache this layer separately.
# The layer is only rebuilt when requirements.txt changes, not on every code edit.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ── Copy application source ───────────────────────────────────────────────────
COPY prompts.py llm.py tools.py agent.py main.py ./

# ── Copy static assets (chat UI) ─────────────────────────────────────────────
COPY static/ static/

# ── clusters/ directory ───────────────────────────────────────────────────────
# This directory is bind-mounted at runtime from the host via docker-compose.yml.
# It contains one kubeconfig file per cluster (e.g. k3s-lab.yaml, prod.yaml).
# Each file makes a new cluster available in the UI dropdown.
# The COPY below just creates an empty placeholder so the directory exists
# even if the bind mount is missing.
RUN mkdir -p clusters

# drishti listens on port 8000 inside the container.
# docker-compose.yml maps this to port 5000 on the host.
EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
