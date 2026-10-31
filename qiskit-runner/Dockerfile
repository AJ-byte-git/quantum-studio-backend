# ─────────────────────────────────────────────────────────────────────────────
# qiskit-runner — Dockerfile
#
# Lightweight Python container that:
#   1. Receives user Python code via HTTP POST /extract
#   2. Executes it in an isolated subprocess
#   3. Walks each QuantumCircuit and converts it to:
#      • OpenQASM 2.0 text (for copy-paste / fallback display)
#      • quantum-viz.js JSON schema (for actual SVG rendering in the sidebar)
#   4. Returns structured JSON to the backend API
#
# Build:   docker compose build qiskit-runner
# Run:     docker compose --profile qiskit up qiskit-runner
# ─────────────────────────────────────────────────────────────────────────────

# ── Stage 1: base ─────────────────────────────────────────────────────────────
FROM python:3.12-slim AS base

# Prevent Python from writing .pyc files and enable unbuffered stdout/stderr
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# ── Stage 2: builder (install deps in a venv so the final image stays lean) ───
FROM base AS builder

WORKDIR /build

COPY requirements.txt .

# Install into a virtual environment so we can copy it cleanly to the final stage
RUN python -m venv /opt/venv && \
    /opt/venv/bin/pip install --no-cache-dir --upgrade pip && \
    /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

# ── Stage 3: runtime ─────────────────────────────────────────────────────────
FROM base AS runtime

# Copy only the venv from the builder — no build tools, no pip cache
COPY --from=builder /opt/venv /opt/venv

# Put the venv's Python and scripts on PATH
ENV PATH="/opt/venv/bin:$PATH"

# Create a non-root user for running the application
RUN groupadd --gid 1000 runner && \
    useradd  --uid 1000 --gid runner --shell /bin/bash --create-home runner

WORKDIR /app

# Copy application code
COPY circuit_extractor.py .
COPY app.py .

# Own everything by the non-root user
RUN chown -R runner:runner /app

USER runner

# Health check — hit the /health endpoint every 30s
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:5001/health')" || exit 1

EXPOSE 5001

# Run with gunicorn: 2 workers, 30s timeout per request
# The timeout kills any request that takes > 30s (covers runaway user code)
CMD ["gunicorn", \
     "--bind", "0.0.0.0:5001", \
     "--workers", "2", \
     "--timeout", "30", \
     "--access-logfile", "-", \
     "--error-logfile", "-", \
     "app:app"]
