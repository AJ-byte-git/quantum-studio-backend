"""
qiskit-runner — Flask API
==========================

HTTP endpoints that the Quantum Studio backend proxies to (spec §12):

    POST /extract
        Body:    { "code": "<user python source>" }
        Returns: { success, circuits, error[, code] }   (see circuit_extractor.py)

    POST /simulate      { code, circuit, shots?, seed? }
    POST /statevector   { code, circuit }
    POST /noise         { code, circuit, model, p, shots?, seed? }
    POST /optimize      { code, circuit, level? }
        Success: { success: true, circuit, result, meta: { elapsedMs, qiskit, aer } }
        Failure: { success: false, error, code }        (see circuit_analyzer.py)

    GET /health
        Returns: { "status": "ok", "qiskit": "<version>", "python": "<version>" }

Error codes → HTTP status: VALIDATION_ERROR 400, CIRCUIT_NOT_FOUND 404,
PAYLOAD_TOO_LARGE 413, EXECUTION_ERROR / EXECUTION_TIMEOUT /
UNSUPPORTED_CIRCUIT / LIMIT_EXCEEDED / NO_CIRCUITS 422, anything else 500
INTERNAL_ERROR.

Security notes
--------------
- User code runs in a **subprocess** (its own process group) with a timeout:
  ``EXEC_TIMEOUT`` (5s) for /extract, ``ANALYZE_TIMEOUT`` (20s) for analysis.
  Never in-process ``exec()``, so runaway code cannot crash a Flask worker.
- The subprocess gets a stripped environment. Limits it needs
  (``MAX_SIM_QUBITS``, ``MAX_SV_QUBITS``) are passed on stdin.
- The Docker container provides the outer isolation layer (memory cap, CPU
  limit, read-only filesystem).
- This service should ONLY be reachable from the backend; it is NOT exposed
  to the internet.
"""

import json
import math
import os
import re
import signal
import subprocess
import sys
import time
from importlib.metadata import version as pkg_version

from flask import Flask, jsonify, request

import qiskit

app = Flask(__name__)
# Hard cap on request bodies. 100,000 characters of code can grow to several
# hundred KB once JSON-escaped; anything beyond 2 MB is rejected outright.
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024

# ── Configuration ─────────────────────────────────────────────────────────────

EXEC_TIMEOUT = int(os.environ.get("EXEC_TIMEOUT", "5"))         # /extract, seconds
ANALYZE_TIMEOUT = int(os.environ.get("ANALYZE_TIMEOUT", "20"))  # analysis, seconds
MAX_SIM_QUBITS = int(os.environ.get("MAX_SIM_QUBITS", "20"))
MAX_SV_QUBITS = int(os.environ.get("MAX_SV_QUBITS", "16"))

MAX_CODE_CHARS = 100_000
MAX_SHOTS = 100_000
MAX_SAFE_INT = 2**53 - 1   # seeds must survive a round trip through JavaScript
NOISE_MODELS = ("depolarizing", "bit_flip", "phase_flip", "thermal_relaxation", "readout")
CIRCUIT_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

HERE = os.path.dirname(os.path.abspath(__file__))
EXTRACTOR_SCRIPT = os.path.join(HERE, "circuit_extractor.py")
ANALYZER_SCRIPT = os.path.join(HERE, "circuit_analyzer.py")

QISKIT_VERSION = qiskit.__version__
# Read from package metadata so the Flask workers don't have to import Aer.
AER_VERSION = pkg_version("qiskit-aer")

STATUS_BY_CODE = {
    "VALIDATION_ERROR": 400,
    "CIRCUIT_NOT_FOUND": 404,
    "PAYLOAD_TOO_LARGE": 413,
    "EXECUTION_ERROR": 422,
    "EXECUTION_TIMEOUT": 422,
    "UNSUPPORTED_CIRCUIT": 422,
    "LIMIT_EXCEEDED": 422,
    "NO_CIRCUITS": 422,
}

SUBPROCESS_ENV = {
    "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin"),
    "HOME": "/tmp",
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTHONUNBUFFERED": "1",
}


# ── Subprocess runner ─────────────────────────────────────────────────────────

def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _run_script(script_path: str, stdin_text: str, timeout: int):
    """
    Run *script_path* with *stdin_text* on stdin and parse its JSON stdout.

    Returns ``(http_status, body)``. The body is the script's JSON, or a
    ``{ success: false, error, code }`` object for timeouts and crashes.
    """
    proc = subprocess.Popen(
        [sys.executable, script_path],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=SUBPROCESS_ENV,
        cwd=HERE,
        start_new_session=True,   # own process group: a timeout kills user-spawned children too
    )
    try:
        stdout, stderr = proc.communicate(stdin_text, timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        proc.communicate()
        return 422, {
            "success": False,
            "error": f"Execution timed out (>{timeout}s). Your code may contain an infinite loop.",
            "code": "EXECUTION_TIMEOUT",
        }
    finally:
        _kill_group(proc)  # reap anything the user code left running

    body = None
    if stdout:
        try:
            body = json.loads(stdout)
        except json.JSONDecodeError:
            body = None

    if isinstance(body, dict) and body.get("success") is True:
        return 200, body
    if isinstance(body, dict) and body.get("code") in STATUS_BY_CODE:
        return STATUS_BY_CODE[body["code"]], body
    if isinstance(body, dict) and body.get("error"):
        return 500, {**body, "code": "INTERNAL_ERROR"}

    snippet = (stderr or "")[-500:]
    return 500, {
        "success": False,
        "error": f"Runner script failed (exit {proc.returncode}): {snippet}",
        "code": "INTERNAL_ERROR",
    }


# ── Validation ────────────────────────────────────────────────────────────────

class ValidationError(Exception):
    def __init__(self, message: str, code: str = "VALIDATION_ERROR"):
        super().__init__(message)
        self.message = message
        self.code = code


def _is_int(v) -> bool:
    if isinstance(v, bool):
        return False
    if isinstance(v, int):
        return True
    return isinstance(v, float) and math.isfinite(v) and v.is_integer()


def _is_number(v) -> bool:
    return not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v)


def _require_body() -> dict:
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise ValidationError("Request body must be a JSON object.")
    return body


def _require_code(body: dict) -> str:
    code = body.get("code")
    if not isinstance(code, str) or len(code) == 0:
        raise ValidationError("`code` is required and must be a non-empty string.")
    if len(code) > MAX_CODE_CHARS:
        raise ValidationError(
            f"Code too large (over {MAX_CODE_CHARS:,} characters). Reduce the file size.",
            "PAYLOAD_TOO_LARGE",
        )
    return code


def _require_circuit(body: dict) -> str:
    name = body.get("circuit")
    if not isinstance(name, str) or not CIRCUIT_NAME_RE.fullmatch(name):
        raise ValidationError("`circuit` is required and must be a Python variable name.")
    return name


def _int_in_range(body, field, lo, hi, default=None):
    v = body.get(field)
    if v is None:
        if default is None:
            raise ValidationError(f"`{field}` is required.")
        return default
    if not _is_int(v) or not lo <= v <= hi:
        raise ValidationError(f"`{field}` must be an integer from {lo:,} to {hi:,}.")
    return int(v)


def _optional_seed(body):
    v = body.get("seed")
    if v is None:
        return None
    if not _is_int(v) or abs(v) > MAX_SAFE_INT:
        raise ValidationError("`seed` must be an integer.")
    return int(v)


def _number_in_range(body, field, lo, hi):
    v = body.get(field)
    if not _is_number(v) or not lo <= v <= hi:
        raise ValidationError(f"`{field}` must be a number from {lo} to {hi}.")
    return float(v)


def _one_of(body, field, options):
    v = body.get(field)
    if v not in options:
        raise ValidationError(f"`{field}` must be one of: {', '.join(options)}.")
    return v


def _params_simulate(body):
    params = {"shots": _int_in_range(body, "shots", 1, MAX_SHOTS, default=1000)}
    seed = _optional_seed(body)
    if seed is not None:
        params["seed"] = seed
    return params


def _params_statevector(body):
    return {}


def _params_noise(body):
    params = {
        "model": _one_of(body, "model", NOISE_MODELS),
        "p": _number_in_range(body, "p", 0, 0.5),
        "shots": _int_in_range(body, "shots", 1, MAX_SHOTS, default=1000),
    }
    seed = _optional_seed(body)
    if seed is not None:
        params["seed"] = seed
    return params


def _params_optimize(body):
    return {"level": _int_in_range(body, "level", 0, 3, default=2)}


PARAM_PARSERS = {
    "simulate": _params_simulate,
    "statevector": _params_statevector,
    "noise": _params_noise,
    "optimize": _params_optimize,
}


# ── Routes ────────────────────────────────────────────────────────────────────

@app.errorhandler(413)
def body_too_large(_err):
    return jsonify({
        "success": False,
        "error": "Request body too large.",
        "code": "PAYLOAD_TOO_LARGE",
    }), 413


@app.route("/health", methods=["GET"])
def health():
    """Health check — used by Docker HEALTHCHECK and the backend readiness probe."""
    return jsonify({
        "status": "ok",
        "qiskit": QISKIT_VERSION,
        "python": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
    })


@app.route("/extract", methods=["POST"])
def extract():
    """
    Extract quantum circuits and their metrics from user code (spec §12.3).
    The raw source goes to circuit_extractor.py on stdin.
    """
    try:
        code = _require_code(_require_body())
    except ValidationError as exc:
        return jsonify({
            "success": False, "circuits": [], "error": exc.message, "code": exc.code,
        }), STATUS_BY_CODE[exc.code]

    status, body = _run_script(EXTRACTOR_SCRIPT, code, EXEC_TIMEOUT)
    if status != 200:
        body.setdefault("circuits", [])
    return jsonify(body), status


def _analysis_route(op: str):
    try:
        body = _require_body()
        code = _require_code(body)
        circuit = _require_circuit(body)
        params = PARAM_PARSERS[op](body)
    except ValidationError as exc:
        return jsonify({"success": False, "error": exc.message, "code": exc.code}), \
            STATUS_BY_CODE[exc.code]

    payload = json.dumps({
        "op": op,
        "code": code,
        "circuit": circuit,
        "params": params,
        "limits": {"maxSimQubits": MAX_SIM_QUBITS, "maxSvQubits": MAX_SV_QUBITS},
    })

    started = time.monotonic()
    status, out = _run_script(ANALYZER_SCRIPT, payload, ANALYZE_TIMEOUT)
    elapsed_ms = int((time.monotonic() - started) * 1000)

    if status != 200:
        return jsonify(out), status

    return jsonify({
        "success": True,
        "circuit": circuit,
        "result": out.get("result"),
        "meta": {"elapsedMs": elapsed_ms, "qiskit": QISKIT_VERSION, "aer": AER_VERSION},
    })


@app.route("/simulate", methods=["POST"])
def simulate():
    return _analysis_route("simulate")


@app.route("/statevector", methods=["POST"])
def statevector():
    return _analysis_route("statevector")


@app.route("/noise", methods=["POST"])
def noise():
    return _analysis_route("noise")


@app.route("/optimize", methods=["POST"])
def optimize():
    return _analysis_route("optimize")


# ── Development server ────────────────────────────────────────────────────────

if __name__ == "__main__":
    # Only used for local debugging; production uses gunicorn (see Dockerfile CMD)
    app.run(host="0.0.0.0", port=5001, debug=True)
