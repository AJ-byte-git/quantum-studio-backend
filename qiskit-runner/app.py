"""
qiskit-runner — Flask API
==========================

Exposes a single HTTP endpoint that the Quantum Studio backend proxies to:

    POST /extract
        Body:  { "code": "<user python source>" }
        Returns: ExtractionResult JSON (see circuit_extractor.py)

    GET /health
        Returns: { "status": "ok", "qiskit": "<version>" }

Security notes
--------------
- User code runs in a **subprocess** with a 5-second timeout, NOT via
  in-process ``exec()``. This prevents runaway code from crashing the
  Flask worker.
- The Docker container itself provides the outer isolation layer (memory
  cap, CPU limit, no host filesystem access).
- This endpoint should ONLY be reachable from the internal Docker network;
  it is NOT exposed to the internet.
"""

import json
import subprocess
import sys
import os
import tempfile

from flask import Flask, request, jsonify

import qiskit

app = Flask(__name__)

# ── Configuration ─────────────────────────────────────────────────────────────

# Maximum seconds a user's code is allowed to run
EXEC_TIMEOUT = int(os.environ.get("EXEC_TIMEOUT", "5"))

# Maximum output size from the subprocess (bytes)
MAX_OUTPUT = 5 * 1024 * 1024  # 5 MB

# Path to the extractor script (same directory)
EXTRACTOR_SCRIPT = os.path.join(os.path.dirname(__file__), "circuit_extractor.py")


# ── Routes ────────────────────────────────────────────────────────────────────

@app.route("/health", methods=["GET"])
def health():
    """Health check — used by Docker HEALTHCHECK and the backend readiness probe."""
    return jsonify({
        "status": "ok",
        "qiskit": qiskit.__version__,
        "python": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
    })


@app.route("/extract", methods=["POST"])
def extract():
    """
    Extract quantum circuits from user-submitted Python code.

    Request body (JSON):
        { "code": "from qiskit import QuantumCircuit\\nqc = QuantumCircuit(2)\\n..." }

    Response (JSON):
        {
            "success": true,
            "circuits": [ { "name", "qasm", "vizJson", "num_qubits", "num_gates", "framework" } ],
            "error": null
        }
    """
    # ── Validate input ────────────────────────────────────────────────────────
    body = request.get_json(silent=True)
    if not body or "code" not in body:
        return jsonify({
            "success": False,
            "circuits": [],
            "error": "Missing 'code' field in request body.",
        }), 400

    code = body["code"]

    if not isinstance(code, str) or len(code) == 0:
        return jsonify({
            "success": False,
            "circuits": [],
            "error": "The 'code' field must be a non-empty string.",
        }), 400

    # Reject absurdly large inputs before we even write them to a temp file
    if len(code) > 100_000:  # 100 KB — no legitimate student script is this big
        return jsonify({
            "success": False,
            "circuits": [],
            "error": "Code too large (>100 KB). Reduce the file size.",
        }), 413

    # ── Execute in a subprocess ───────────────────────────────────────────────
    # We pipe the code via stdin to circuit_extractor.py, which runs it in an
    # isolated namespace and returns JSON on stdout.
    try:
        result = subprocess.run(
            [sys.executable, EXTRACTOR_SCRIPT],
            input=code,
            capture_output=True,
            text=True,
            timeout=EXEC_TIMEOUT,
            # Security: restrict the subprocess environment
            env={
                "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin"),
                "HOME": "/tmp",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONUNBUFFERED": "1",
            },
        )
    except subprocess.TimeoutExpired:
        return jsonify({
            "success": False,
            "circuits": [],
            "error": f"Execution timed out (>{EXEC_TIMEOUT}s). "
                     f"Your code may contain an infinite loop.",
        }), 408

    # ── Parse subprocess output ───────────────────────────────────────────────
    if result.stdout:
        try:
            parsed = json.loads(result.stdout)
            return jsonify(parsed)
        except json.JSONDecodeError:
            pass

    # If we got here, the subprocess produced no valid JSON
    stderr_snippet = (result.stderr or "")[:500]
    return jsonify({
        "success": False,
        "circuits": [],
        "error": f"Extractor failed (exit {result.returncode}): {stderr_snippet}",
    }), 500


# ── Development server ────────────────────────────────────────────────────────

if __name__ == "__main__":
    # Only used for local debugging; production uses gunicorn (see Dockerfile CMD)
    app.run(host="0.0.0.0", port=5001, debug=True)
