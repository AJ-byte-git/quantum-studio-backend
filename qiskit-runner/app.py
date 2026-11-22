"""
qiskit-runner — Flask API
==========================

HTTP endpoints that the Quantum Studio backend proxies to (spec §12):

    POST /extract
        Body:    { "code": "<user python source>" }
        Returns: { success, circuits, error[, code] }   (see circuit_extractor.py)

    POST /simulate      { code, circuit, shots?, seed?, parameterValues? }
    POST /statevector   { code, circuit, parameterValues? }
    POST /noise         { code, circuit, model, p, shots?, seed?, parameterValues? }
    POST /optimize      { code, circuit, level?, parameterValues? }
    POST /inspect       { code, circuit, parameterValues? }   (V2 spec §4, inspector.py)
    POST /observable    { code, circuit, observable, parameterValues? }   (V2 spec §7, observable.py)
    POST /sweep         { code, circuit, observable, parameter, start, stop, points, parameterValues? }
    POST /equivalence   { code, circuitA, circuitB, parameterValues? }   (V2 spec §9, equivalence.py)
        Success: { success: true, circuit, result, meta: { elapsedMs, qiskit, aer } }
        Failure: { success: false, error, code }        (see circuit_analyzer.py)

    GET /health
        Returns: { "status": "ok", "qiskit": "<version>", "python": "<version>",
                   "pool": { "ready", "preloaded": [...], "inFlight", "max" },
                   "limits": { "execTimeoutS", "analyzeTimeoutS", "threads" } }
        (``limits``, V2-T: the Node API reads the timeouts to check that its own are longer)

Error codes → HTTP status: VALIDATION_ERROR 400, CIRCUIT_NOT_FOUND 404,
PAYLOAD_TOO_LARGE 413, EXECUTION_ERROR / EXECUTION_TIMEOUT /
UNSUPPORTED_CIRCUIT / LIMIT_EXCEEDED / NO_CIRCUITS / UNBOUND_PARAMETERS 422
(the last one, from every analysis op, also carries ``parameters``: the unbound names),
RUNNER_BUSY 503 (with ``Retry-After: 1``), anything else 500 INTERNAL_ERROR.

Security notes
--------------
- User code runs in a **brand-new process** forked from a warm forkserver
  that has Qiskit imported (``pool.py``, ``job.py``; V2 spec §2.2). Each
  process serves one request and exits; it runs in its own process group,
  which is killed when the job ends or times out: ``EXEC_TIMEOUT`` (5s) for
  /extract, ``ANALYZE_TIMEOUT`` (20s) for analysis. Never in-process
  ``exec()``, so runaway code cannot crash the Flask worker.
- At most ``MAX_CONCURRENT_JOBS`` (4) jobs run at once. A request waits up to
  2s for a slot, then gets 503 RUNNER_BUSY.
- The job process resets its environment to a stripped one. Limits it needs
  (``MAX_SIM_QUBITS``, ``MAX_SV_QUBITS``) travel in the job payload.
- The Docker container provides the outer isolation layer (memory cap, CPU
  limit, pids limit, read-only filesystem).
- BLAS / OpenMP / Aer thread pools are sized to the container's CPU quota
  (``thread_cap.py``, V2-T), not to the host's CPU count.
- This service should ONLY be reachable from the backend; it is NOT exposed
  to the internet.
"""

import math
import os
import re
import signal
import sys
import threading
from importlib.metadata import version as pkg_version

import thread_cap

# Before anything starts the forkserver (which imports numpy and Aer): their
# thread pools follow the container's CPU quota, not the host's CPU count (V2-T).
THREADS = thread_cap.apply()

from flask import Flask, jsonify, request  # noqa: E402 — after the thread cap on purpose

from device_catalog import DEVICE_NAMES, MAX_DEVICE_SHOTS, is_device_name
from pool import RunnerBusy, WarmPool

app = Flask(__name__)
# Hard cap on request bodies. 100,000 characters of code can grow to several
# hundred KB once JSON-escaped; anything beyond 2 MB is rejected outright.
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024

# ── Configuration ─────────────────────────────────────────────────────────────

EXEC_TIMEOUT = int(os.environ.get("EXEC_TIMEOUT", "5"))         # /extract, seconds
ANALYZE_TIMEOUT = int(os.environ.get("ANALYZE_TIMEOUT", "20"))  # analysis, seconds
MAX_SIM_QUBITS = int(os.environ.get("MAX_SIM_QUBITS", "20"))
MAX_SV_QUBITS = int(os.environ.get("MAX_SV_QUBITS", "16"))
MAX_CONCURRENT_JOBS = max(1, int(os.environ.get("MAX_CONCURRENT_JOBS", "4")))
MAX_DEVICE_JOBS = max(1, int(os.environ.get("MAX_DEVICE_JOBS", str(MAX_CONCURRENT_JOBS))))   # V2-F5: at most this many device-lane jobs at once (a subset of MAX_CONCURRENT_JOBS; since V2-T every analysis job runs there)
SLOT_WAIT_S = 2   # V2 spec §12 GA-1: wait up to 2s for a job slot, then 503 RUNNER_BUSY

MAX_CODE_CHARS = 100_000
MAX_SHOTS = 100_000
MAX_SAFE_INT = 2**53 - 1   # seeds must survive a round trip through JavaScript
MAX_PARAMETER_VALUES = 1000      # `parameterValues` entries (V2-F1; every analysis op since V2-F4)
MAX_PARAMETER_NAME_CHARS = 200
MAX_OBSERVABLE_CHARS = 1000      # /observable and /sweep `observable` (V2-F4; observable.py owns the rest of the rules)
MIN_SWEEP_POINTS = 2
MAX_SWEEP_POINTS = 50
NOISE_MODELS = ("depolarizing", "bit_flip", "phase_flip", "thermal_relaxation", "readout")
DEVICE_NOISE_MODEL = "device"   # V2-F5: the chip's measured errors; needs a device target
CIRCUIT_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

# Read from package metadata: the Flask process never imports Qiskit itself
# (only the forkserver and the job processes do).
QISKIT_VERSION = pkg_version("qiskit")
AER_VERSION = pkg_version("qiskit-aer")
IBM_RUNTIME_VERSION = pkg_version("qiskit-ibm-runtime")   # V2-F5: only its fake devices are used (no account, no network)

STATUS_BY_CODE = {
    "VALIDATION_ERROR": 400,
    "CIRCUIT_NOT_FOUND": 404,
    "PAYLOAD_TOO_LARGE": 413,
    "EXECUTION_ERROR": 422,
    "EXECUTION_TIMEOUT": 422,
    "UNSUPPORTED_CIRCUIT": 422,
    "LIMIT_EXCEEDED": 422,
    "NO_CIRCUITS": 422,
    "UNBOUND_PARAMETERS": 422,   # V2-F1 (/inspect); V2-F4 extends it to every analysis op
}

# The job process's whole environment (the same stripped set the V1 subprocess got).
JOB_ENV = {
    "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin"),
    "HOME": "/tmp",
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTHONUNBUFFERED": "1",
    **thread_cap.job_env(),   # V2-T: libraries user code loads later (e.g. scipy's OpenBLAS) are capped too
}

POOL = WarmPool(max_jobs=MAX_CONCURRENT_JOBS, wait_s=SLOT_WAIT_S, env=JOB_ENV, max_device_jobs=MAX_DEVICE_JOBS)

# Start the forkserver (imports Qiskit, ~1s) at worker start rather than on the
# first request. Skipped in job processes that re-import this file as
# __mp_main__ (only when it is run directly as the dev server).
if __name__ != "__mp_main__":
    threading.Thread(target=POOL.warm_up, name="pool-warm-up", daemon=True).start()


# ── Job runner ────────────────────────────────────────────────────────────────

def _run_job(kind: str, payload, timeout: int, device: bool = False):
    """
    Run one job in the warm pool. Returns ``(http_status, body, elapsed_ms)``.
    The body is the job's JSON, or a ``{ success: false, error, code }`` object
    for timeouts and crashes. Raises ``RunnerBusy`` when no slot frees up.
    ``device=True`` (V2-F5): the job uses the fake IBM devices, which live in the pool's device lane.
    """
    out = POOL.run(kind, payload, timeout, device=device)
    if out.busy:
        raise RunnerBusy()   # V2-T: it could not start at the pids cap; a retry soon will work
    if out.timed_out:
        return 422, {
            "success": False,
            "error": f"Execution timed out (>{timeout}s). Your code may contain an infinite loop.",
            "code": "EXECUTION_TIMEOUT",
        }, out.elapsed_ms

    body = out.result
    if isinstance(body, dict) and body.get("success") is True:
        return 200, body, out.elapsed_ms
    if isinstance(body, dict) and body.get("code") in STATUS_BY_CODE:
        # An error may override its code's usual status (V2-F4: the mid-circuit
        # measurement error is a 422 VALIDATION_ERROR, not a 400).
        status = body.pop("httpStatus", None)
        return (status if status in (400, 422) else STATUS_BY_CODE[body["code"]]), body, out.elapsed_ms
    if isinstance(body, dict) and body.get("error"):
        return 500, {**body, "code": "INTERNAL_ERROR"}, out.elapsed_ms

    if out.exitcode is not None and out.exitcode < 0:
        # Killed by a signal (segfault, abort, out of memory…): caused by the
        # user code, so a 422 like any other execution error. Deliberate change
        # from V1, which reported a 500 (or, for a segfault, a timeout).
        return 422, {
            "success": False, "error": _crash_message(-out.exitcode), "code": "EXECUTION_ERROR",
        }, out.elapsed_ms

    if out.start_error:
        error = f"Could not start a runner process: {out.start_error}"
    elif out.pool_lost:
        error = "The runner's process pool restarted while this job was running. Try again."
    else:
        error = f"Runner script failed (exit {out.exitcode}): {out.stderr}"
    return 500, {"success": False, "error": error, "code": "INTERNAL_ERROR"}, out.elapsed_ms


def _crash_message(signum: int) -> str:
    try:
        name = signal.strsignal(signum) or f"signal {signum}"
    except ValueError:
        name = f"signal {signum}"
    message = f"Your code crashed the Python process (signal {signum}, {name[:1].lower()}{name[1:]})."
    if signum == signal.SIGKILL:
        message += " It may have run out of memory."
    return message


def _busy_response(body_extra=None):
    """503 RUNNER_BUSY (V2 spec §2.2): every job slot stayed taken for SLOT_WAIT_S."""
    response = jsonify({
        "success": False, **(body_extra or {}),
        "error": "Runner busy, try again.", "code": "RUNNER_BUSY",
    })
    response.status_code = 503
    response.headers["Retry-After"] = "1"
    return response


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


def _require_circuit(body: dict, field: str = "circuit") -> str:
    name = body.get(field)
    if not isinstance(name, str) or not CIRCUIT_NAME_RE.fullmatch(name):
        raise ValidationError(f"`{field}` is required and must be a Python variable name.")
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


def _target(body):
    """
    Optional ``target`` (V2-F5): ``{ "type": "ideal" }`` or absent (today's behaviour) → None;
    ``{ "type": "device", "name": "<curated device>" }`` → that dict.
    """
    target = body.get("target")
    if target is None:
        return None
    if not isinstance(target, dict) or target.get("type") not in ("ideal", "device"):
        raise ValidationError("`target` must be { \"type\": \"ideal\" } or { \"type\": \"device\", \"name\": ... }.")
    if target["type"] == "ideal":
        return None
    name = target.get("name")
    if not is_device_name(name):
        raise ValidationError(f"`target.name` must be one of: {', '.join(DEVICE_NAMES)}.")
    return {"type": "device", "name": name}


def _device_shots(shots: int, target) -> int:
    """With a device target, shots are capped far below MAX_SHOTS (noisy simulation is slow): LIMIT_EXCEEDED."""
    if target is not None and shots > MAX_DEVICE_SHOTS:
        raise ValidationError(
            f"Device runs are limited to {MAX_DEVICE_SHOTS:,} shots (you asked for {shots:,}). "
            "Use fewer shots or the Ideal simulator.", "LIMIT_EXCEEDED")
    return shots


def _params_simulate(body):
    target = _target(body)
    params = {"shots": _device_shots(_int_in_range(body, "shots", 1, MAX_SHOTS, default=1000), target)}
    seed = _optional_seed(body)
    if seed is not None:
        params["seed"] = seed
    if target is not None:
        params["target"] = target
    return params


def _params_statevector(body):
    return {}


def _params_noise(body):
    target = _target(body)
    model = _one_of(body, "model", NOISE_MODELS + (DEVICE_NOISE_MODEL,))
    if model == DEVICE_NOISE_MODEL and target is None:
        raise ValidationError("The device noise model needs a device `target`.")
    params = {
        "model": model,
        "shots": _device_shots(_int_in_range(body, "shots", 1, MAX_SHOTS, default=1000), target),
    }
    if model != DEVICE_NOISE_MODEL:   # the chip's errors are measured: no guessed `p`
        params["p"] = _number_in_range(body, "p", 0, 0.5)
    seed = _optional_seed(body)
    if seed is not None:
        params["seed"] = seed
    if target is not None and model == DEVICE_NOISE_MODEL:
        params["target"] = target
    return params


def _params_optimize(body):
    params = {"level": _int_in_range(body, "level", 0, 3, default=2)}
    target = _target(body)
    if target is not None:
        params["target"] = target
    return params


def _parameter_values(body):
    """Optional ``parameterValues``: ``{ "<parameter name>": number }``, accepted by every analysis op (V2-F4)."""
    values = body.get("parameterValues")
    if values is None:
        return {}
    message = ("`parameterValues` must be an object mapping parameter names to numbers "
               f"(at most {MAX_PARAMETER_VALUES:,}).")
    if not isinstance(values, dict) or len(values) > MAX_PARAMETER_VALUES:
        raise ValidationError(message)
    for name, value in values.items():
        if not isinstance(name, str) or not 0 < len(name) <= MAX_PARAMETER_NAME_CHARS or not _is_number(value):
            raise ValidationError(message)
    return {"parameterValues": {name: float(value) for name, value in values.items()}}


def _params_equivalence(body):
    return {}


def _params_inspect(body):
    return {}


def _observable_text(body):
    text = body.get("observable")
    if not isinstance(text, str) or not text.strip():
        raise ValidationError("`observable` is required, e.g. \"ZZ\" or \"Z0 Z1\".")
    if len(text) > MAX_OBSERVABLE_CHARS:
        raise ValidationError(
            f"`observable` is too long ({len(text):,} characters; the limit is {MAX_OBSERVABLE_CHARS:,}).")
    return text


def _params_observable(body):
    return {"observable": _observable_text(body)}


def _params_sweep(body):
    observable = _observable_text(body)
    name = body.get("parameter")
    if not isinstance(name, str) or not 0 < len(name) <= MAX_PARAMETER_NAME_CHARS:
        raise ValidationError("`parameter` is required: the name of the parameter to sweep.")
    start, stop = body.get("start"), body.get("stop")
    if not _is_number(start) or not _is_number(stop):
        raise ValidationError("`start` and `stop` must be finite numbers.")
    if start == stop:
        raise ValidationError("`start` and `stop` must differ.")
    points = _int_in_range(body, "points", MIN_SWEEP_POINTS, MAX_SWEEP_POINTS)
    return {"observable": observable, "parameter": name, "start": float(start), "stop": float(stop),
            "points": points}


PARAM_PARSERS = {
    "simulate": _params_simulate,
    "statevector": _params_statevector,
    "noise": _params_noise,
    "optimize": _params_optimize,
    "inspect": _params_inspect,
    "observable": _params_observable,
    "sweep": _params_sweep,
    "equivalence": _params_equivalence,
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
        "pool": POOL.health(),
        "limits": {"execTimeoutS": EXEC_TIMEOUT, "analyzeTimeoutS": ANALYZE_TIMEOUT, "threads": THREADS},
    })


_DEVICES = None   # the curated list never changes while the process lives


@app.route("/devices", methods=["GET"])
def devices():
    """The curated fake IBM devices (V2-F5): name, qubits, native gates, snapshot date. Local data, no network."""
    global _DEVICES
    if _DEVICES is None:
        try:
            status, body, _elapsed_ms = _run_job("devices", None, ANALYZE_TIMEOUT, device=True)   # starts the device lane
        except RunnerBusy:
            return _busy_response()
        if status != 200:
            return jsonify(body), status
        _DEVICES = body.get("result")
    return jsonify({"success": True, "devices": _DEVICES, "meta": {"qiskit": QISKIT_VERSION, "ibmRuntime": IBM_RUNTIME_VERSION}})


@app.route("/extract", methods=["POST"])
def extract():
    """
    Extract quantum circuits and their metrics from user code (spec §12.3).
    A job process runs circuit_extractor.run_extraction() on the raw source.
    """
    try:
        code = _require_code(_require_body())
    except ValidationError as exc:
        return jsonify({
            "success": False, "circuits": [], "error": exc.message, "code": exc.code,
        }), STATUS_BY_CODE[exc.code]

    try:
        status, body, _elapsed_ms = _run_job("extract", code, EXEC_TIMEOUT)
    except RunnerBusy:
        return _busy_response({"circuits": []})
    if status != 200:
        body.setdefault("circuits", [])
    return jsonify(body), status


def _analysis_route(op: str):
    try:
        body = _require_body()
        code = _require_code(body)
        # /equivalence names two circuits (circuitA, circuitB); every other op one
        names = ({"circuitA": _require_circuit(body, "circuitA"), "circuitB": _require_circuit(body, "circuitB")}
                 if op == "equivalence" else {"circuit": _require_circuit(body)})
        params = {**PARAM_PARSERS[op](body), **_parameter_values(body)}
    except ValidationError as exc:
        return jsonify({"success": False, "error": exc.message, "code": exc.code}), \
            STATUS_BY_CODE[exc.code]

    payload = {
        "op": op,
        "code": code,
        **names,
        "params": params,
        "limits": {"maxSimQubits": MAX_SIM_QUBITS, "maxSvQubits": MAX_SV_QUBITS},
    }

    try:
        status, out, elapsed_ms = _run_job("analyze", payload, ANALYZE_TIMEOUT, device=True)   # V2-T: every analysis forks from the device lane (pool.py)
    except RunnerBusy:
        return _busy_response()

    if status != 200:
        return jsonify(out), status

    return jsonify({
        "success": True,
        **names,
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


@app.route("/inspect", methods=["POST"])
def inspect_steps():
    """Step-through State Inspector (V2 spec §4): every step of the circuit's unitary prefix."""
    return _analysis_route("inspect")


@app.route("/observable", methods=["POST"])
def observable():
    """⟨O⟩ for a Pauli observable on the (parameter-bound) circuit (V2 spec §7)."""
    return _analysis_route("observable")


@app.route("/sweep", methods=["POST"])
def sweep():
    """⟨O⟩ against one parameter (V2 spec §7)."""
    return _analysis_route("sweep")


@app.route("/equivalence", methods=["POST"])
def equivalence():
    """Do two circuits do the same thing? Exact, up to global phase, ≤ 10 qubits (V2 spec §9)."""
    return _analysis_route("equivalence")


# ── Development server ────────────────────────────────────────────────────────

if __name__ == "__main__":
    # Only used for local debugging; production uses gunicorn (see Dockerfile CMD)
    app.run(host="0.0.0.0", port=5001, debug=True)
