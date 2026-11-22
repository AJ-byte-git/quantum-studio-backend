# ─────────────────────────────────────────────────────────────────────────────
# qiskit-runner — Dockerfile
#
# Lightweight Python container that:
#   1. Receives user Python code via HTTP POST (/extract, /simulate,
#      /statevector, /noise, /optimize, /inspect, /observable, /sweep,
#      /equivalence; GET /devices)
#   2. Executes it in a fresh process forked from a warm forkserver that has
#      Qiskit preloaded (pool.py, job.py, sandbox.py); one process per request
#   3. /extract: returns QASM, a text drawing and metrics per QuantumCircuit
#      (circuit_extractor.py); analysis routes run Aer / quantum_info /
#      transpiler operations on one circuit (circuit_analyzer.py; the
#      step-through State Inspector is inspector.py; ⟨O⟩ and sweeps are
#      observable.py; two-circuit comparison and the Optimize self-check are
#      equivalence.py; every op binds parameterValues through binding.py)
#   4. Returns structured JSON to the backend API
#
# Build:   docker build --network host -t quantum-studio-backend-qiskit-runner ./qiskit-runner
#          (`docker compose build` can hang at pip where PyPI over IPv4 times out)
# Run:     docker compose --profile qiskit up -d qiskit-runner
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

COPY requirements.txt constraints.txt ./

# Install into a virtual environment so we can copy it cleanly to the final stage.
# constraints.txt (V2-T) pins every package, transitive ones (numpy, scipy,
# rustworkx, …) and pip included, so a rebuild gets the verified versions.
RUN python -m venv /opt/venv && \
    /opt/venv/bin/pip install --no-cache-dir --upgrade pip -c constraints.txt && \
    /opt/venv/bin/pip install --no-cache-dir -r requirements.txt -c constraints.txt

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
COPY sandbox.py circuit_extractor.py circuit_analyzer.py diagnostics.py drawing_map.py inspector.py \
     binding.py observable.py equivalence.py device_catalog.py devices.py device_preload.py job.py pool.py \
     thread_cap.py gunicorn_conf.py ./
COPY app.py .

# Byte-compile the runner's modules now. Each job process imports the
# extractor/analyzer modules itself, and with the read-only filesystem and
# PYTHONDONTWRITEBYTECODE nothing caches their bytecode, so every request would
# compile them from source again (~4.5 ms with the V2 line mapping). Python
# still reads these .pyc files.
RUN python -m compileall -q /app

# Own everything by the non-root user
RUN chown -R runner:runner /app

USER runner

# Health check — hit the /health endpoint every 30s
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:5001/health')" || exit 1

EXPOSE 5001

# Run with gunicorn: 1 worker x 16 threads (gthread).
# - One worker process: every worker would start its own forkserver (Qiskit
#   imported again, ~90 MB more), and MAX_CONCURRENT_JOBS is a semaphore inside
#   the process, so a single worker makes it the limit for the whole container.
# - 16 threads: up to MAX_CONCURRENT_JOBS (4) threads run jobs; the others wait
#   up to 2s for a slot (then 503 RUNNER_BUSY) or answer /health. With fewer
#   threads, a burst would queue inside gunicorn *before* reaching the
#   semaphore and wait longer than 2s; an idle thread costs almost nothing.
# - The 60s worker timeout stays as a backstop for a stuck worker process;
#   jobs are bounded by EXEC_TIMEOUT / ANALYZE_TIMEOUT in pool.py.
# - "python -m gunicorn", not the gunicorn script: multiprocessing re-runs the
#   parent's __main__ *script* in every forked job process; a "-m pkg.__main__"
#   main is skipped, so a job pays only for its own work.
# - No --preload: the forkserver must be started by the worker that uses it.
# - gunicorn_conf.py (V2-T) starts all 16 threads when the worker starts, so a
#   job that fills the pids cap cannot stop the worker from serving requests.
CMD ["python", "-m", "gunicorn", \
     "--config", "/app/gunicorn_conf.py", \
     "--bind", "0.0.0.0:5001", \
     "--worker-class", "gthread", \
     "--workers", "1", \
     "--threads", "16", \
     "--timeout", "60", \
     "--access-logfile", "-", \
     "--error-logfile", "-", \
     "app:app"]
