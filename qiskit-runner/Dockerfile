# ─────────────────────────────────────────────────────────────────────────────
# qiskit-runner — Dockerfile
#
# Lightweight Python container that:
#   1. Receives user Python code via HTTP POST (/extract, /simulate,
#      /statevector, /noise, /optimize)
#   2. Executes it in an isolated subprocess (sandbox.py)
#   3. /extract: returns QASM, a text drawing and metrics per QuantumCircuit
#      (circuit_extractor.py); analysis routes run Aer / quantum_info /
#      transpiler operations on one circuit (circuit_analyzer.py)
#   4. Returns structured JSON to the backend API
#
# Build:   docker compose build qiskit-runner
# Run:     docker compose --profile qiskit up qiskit-runner
# ─────────────────────────────────────────────────────────────────────────────

# ── Stage 1: base ─────────────────────────────────────────────────────────────
# Pinned patch release (matches the verified image); bump deliberately.
FROM python:3.12.16-slim AS base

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
COPY sandbox.py circuit_extractor.py circuit_analyzer.py ./
COPY app.py .

# Own everything by the non-root user
RUN chown -R runner:runner /app

USER runner

# Health check — hit the /health endpoint every 30s
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:5001/health')" || exit 1

EXPOSE 5001

# Run with gunicorn: 2 workers x 2 threads (gthread). Analysis requests block a
# thread for up to ANALYZE_TIMEOUT (20s); threads keep /extract responsive
# meanwhile. The 60s worker timeout is a backstop above the subprocess timeouts.
CMD ["gunicorn", \
     "--bind", "0.0.0.0:5001", \
     "--worker-class", "gthread", \
     "--workers", "2", \
     "--threads", "2", \
     "--timeout", "60", \
     "--access-logfile", "-", \
     "--error-logfile", "-", \
     "app:app"]
