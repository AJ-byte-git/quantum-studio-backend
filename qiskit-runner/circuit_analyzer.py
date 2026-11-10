"""
Quantum Circuit Analyzer
========================

Runs one analysis operation on one circuit from the user's code, for
``/simulate``, ``/statevector``, ``/noise`` and ``/optimize`` (spec §12.4–§12.7),
and ``/inspect`` (the step-through State Inspector, V2 spec §4; ``inspector.py``).
``app.py`` calls ``run_analysis(request)`` inside a job process forked from the
warm pool (``pool.py`` / ``job.py``). It can also be run standalone for
debugging, with the request on stdin and the result on stdout.

request (a dict; one JSON object on stdin when standalone)::

    {
        "op":      "simulate" | "statevector" | "noise" | "optimize" | "inspect",
        "code":    "<python source>",
        "circuit": "<variable name>",
        "params":  { ... op-specific, already validated by app.py ... },
        "limits":  { "maxSimQubits": 20, "maxSvQubits": 16 }
    }

Limits arrive in the request rather than through environment variables
because the job process runs with a stripped environment.

result (a dict; one JSON object on stdout when standalone)::

    { "success": true,  "result": { ... } }
    { "success": false, "code": "<ERROR_CODE>", "error": "<message>" }

A failure may also carry ``line`` (a runtime error in the user's code, V2-F3),
``rule`` (``"compose-width"``, V2-F3) and, for ``UNBOUND_PARAMETERS``,
``parameters`` (the unbound names, V2-F1).
"""

import json
import math
import os
import sys

import numpy as np

from sandbox import (
    SandboxError,
    contains_op,
    gate_count,
    get_circuit,
    has_control_flow,
    instruction_lines,
    ops_dict,
    protect_stdout,
    run_user_code,
    two_qubit_count,
)

BASIS_GATES = ["rz", "sx", "x", "cx"]
SEED_TRANSPILER = 42

SV_MIN_PROBABILITY = 1e-12
SV_MAX_TERMS = 64

# thermal_relaxation model constants (spec §12.6), in microseconds
T1_US = 50.0
T2_US = 70.0


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _check_qubits(qc, cap: int, what: str):
    if qc.num_qubits > cap:
        raise SandboxError(
            "LIMIT_EXCEEDED",
            f"{what} is limited to {cap} qubits (circuit has {qc.num_qubits}).",
        )


def _with_measurements(qc):
    """Return ``(circuit_to_run, measurementsAdded)``; never mutates *qc*."""
    if contains_op(qc, {"measure"}):
        return qc, False
    measured = qc.copy()
    measured.measure_all()
    return measured, True


def _counts(result) -> dict:
    return {str(k): int(v) for k, v in result.get_counts().items()}


def _run_options(params: dict) -> dict:
    opts = {"shots": int(params.get("shots", 1000))}
    if params.get("seed") is not None:
        opts["seed_simulator"] = int(params["seed"])
    return opts


def _r6(x: float) -> float:
    # "+ 0.0" turns -0.0 into 0.0 so JSON never shows "-0.0"
    return round(float(x), 6) + 0.0


def _summary(qc) -> dict:
    return {
        "depth": int(qc.depth()),
        "gates": gate_count(qc),
        "twoQubitGates": two_qubit_count(qc),
        "ops": ops_dict(qc),
    }


# ─────────────────────────────────────────────────────────────────────────────
# Operations
# ─────────────────────────────────────────────────────────────────────────────

def op_simulate(qc, params, limits):
    from qiskit import transpile
    from qiskit_aer import AerSimulator

    _check_qubits(qc, limits["maxSimQubits"], "Simulation")
    run_qc, added = _with_measurements(qc)

    sim = AerSimulator()
    tqc = transpile(run_qc, sim, seed_transpiler=SEED_TRANSPILER)
    opts = _run_options(params)
    result = sim.run(tqc, **opts).result()

    return {
        "shots": opts["shots"],
        "numClbits": int(run_qc.num_clbits),
        "counts": _counts(result),
        "measurementsAdded": added,
    }


def op_statevector(qc, params, limits):
    from qiskit.quantum_info import Statevector

    _check_qubits(qc, limits["maxSvQubits"], "Statevector")

    unsupported = SandboxError(
        "UNSUPPORTED_CIRCUIT",
        "Statevector needs a circuit without mid-circuit measurements, resets, or classical control.",
    )
    # Control flow survives remove_final_measurements, so reject it up front.
    if has_control_flow(qc):
        raise unsupported

    before = qc.count_ops().get("measure", 0)
    stripped = qc.remove_final_measurements(inplace=False)
    removed = stripped.count_ops().get("measure", 0) < before

    if contains_op(stripped, {"measure", "reset"}):
        raise unsupported

    sv = Statevector(stripped)
    data = np.asarray(sv.data)
    probs = np.abs(data) ** 2

    idx = np.nonzero(probs > SV_MIN_PROBABILITY)[0]
    # highest probability first; ties broken by basis index for stable output
    idx = idx[np.lexsort((idx, -probs[idx]))]
    total = int(idx.size)

    n = stripped.num_qubits
    amplitudes = [
        {
            "basis": format(int(i), f"0{n}b") if n else "",
            "re": _r6(data[i].real),
            "im": _r6(data[i].imag),
            "probability": _r6(probs[i]),
        }
        for i in idx[:SV_MAX_TERMS]
    ]

    return {
        "numQubits": int(n),
        "measurementsRemoved": bool(removed),
        "amplitudes": amplitudes,
        "totalNonZero": total,
        "truncated": total > SV_MAX_TERMS,
    }


def _noise_model(model: str, p: float):
    from qiskit_aer.noise import (
        NoiseModel,
        ReadoutError,
        depolarizing_error,
        pauli_error,
        thermal_relaxation_error,
    )

    nm = NoiseModel(basis_gates=BASIS_GATES)
    one_q = ["rz", "sx", "x"]

    if model == "depolarizing":
        nm.add_all_qubit_quantum_error(depolarizing_error(p, 1), one_q)
        nm.add_all_qubit_quantum_error(depolarizing_error(p, 2), ["cx"])
    elif model in ("bit_flip", "phase_flip"):
        pauli = "X" if model == "bit_flip" else "Z"
        e1 = pauli_error([(pauli, p), ("I", 1 - p)])
        nm.add_all_qubit_quantum_error(e1, one_q)
        nm.add_all_qubit_quantum_error(e1.tensor(e1), ["cx"])
    elif model == "thermal_relaxation":
        t = -T1_US * math.log(1 - p)
        e1 = thermal_relaxation_error(T1_US, T2_US, t)
        nm.add_all_qubit_quantum_error(e1, one_q)
        nm.add_all_qubit_quantum_error(e1.tensor(e1), ["cx"])
    elif model == "readout":
        nm.add_all_qubit_readout_error(ReadoutError([[1 - p, p], [p, 1 - p]]))
    else:  # app.py validates first; this is a guard
        raise SandboxError("VALIDATION_ERROR", f"Unknown noise model '{model}'.")
    return nm


def op_noise(qc, params, limits):
    from qiskit import transpile
    from qiskit.quantum_info import hellinger_fidelity
    from qiskit_aer import AerSimulator

    _check_qubits(qc, limits["maxSimQubits"], "Noise simulation")
    model = params["model"]
    p = float(params["p"])

    run_qc, added = _with_measurements(qc)
    tqc = transpile(
        run_qc,
        basis_gates=BASIS_GATES,
        optimization_level=0,
        seed_transpiler=SEED_TRANSPILER,
    )

    noise_model = _noise_model(model, p)
    opts = _run_options(params)
    ideal = _counts(AerSimulator().run(tqc, **opts).result())
    noisy = _counts(AerSimulator(noise_model=noise_model).run(tqc, **opts).result())

    return {
        "model": model,
        "p": p,
        "shots": opts["shots"],
        "ideal": ideal,
        "noisy": noisy,
        "hellingerFidelity": _r6(hellinger_fidelity(ideal, noisy)),
        "measurementsAdded": added,
        "basisGates": sorted(BASIS_GATES),
    }


def op_optimize(qc, params, limits):
    from qiskit.transpiler import generate_preset_pass_manager

    level = int(params.get("level", 2))

    def compile_at(lvl):
        pm = generate_preset_pass_manager(
            optimization_level=lvl,
            basis_gates=BASIS_GATES,
            seed_transpiler=SEED_TRANSPILER,
        )
        return pm.run(qc)

    before = compile_at(0)
    after = before if level == 0 else compile_at(level)

    return {
        "level": level,
        "basisGates": sorted(BASIS_GATES),
        "before": _summary(before),
        "after": _summary(after),
    }


def op_inspect(qc, params, limits):
    """Every step of the circuit's unitary prefix (V2 spec §4; see ``inspector.py``)."""
    from inspector import inspect_circuit

    # The user code ran with line tracking on (analyze()): each step gets its line.
    try:
        lines = instruction_lines(qc)
    except Exception:  # never fail an inspection over the line data
        lines = None
    return inspect_circuit(qc, params, lines)


OPS = {
    "simulate": op_simulate,
    "statevector": op_statevector,
    "noise": op_noise,
    "optimize": op_optimize,
    "inspect": op_inspect,
}

# Ops that need each instruction's source line (sandbox line tracking, V2 spec §3).
TRACK_LINES_OPS = frozenset({"inspect"})


# ─────────────────────────────────────────────────────────────────────────────
# Entry point
# ─────────────────────────────────────────────────────────────────────────────

def analyze(request: dict) -> dict:
    op = OPS.get(request.get("op"))
    if op is None:
        raise SandboxError("VALIDATION_ERROR", f"Unknown operation '{request.get('op')}'.")

    limits = {"maxSimQubits": 20, "maxSvQubits": 16, **(request.get("limits") or {})}
    params = request.get("params") or {}

    namespace = run_user_code(request["code"], track_lines=request.get("op") in TRACK_LINES_OPS)
    qc = get_circuit(namespace, request["circuit"])

    try:
        return op(qc, params, limits)
    except SandboxError:
        raise
    except Exception as exc:  # Qiskit/Aer rejected the circuit (unbound parameters, opaque gates, …)
        raise SandboxError("UNSUPPORTED_CIRCUIT", f"{type(exc).__name__}: {exc}") from None


def _internal_error(exc: Exception) -> dict:
    return {"success": False, "code": "INTERNAL_ERROR",
            "error": f"Analyzer error: {type(exc).__name__}: {exc}"}


def run_analysis(request: dict) -> dict:
    """One request dict in, one result dict out (the job-process entry point)."""
    try:
        return {"success": True, "result": analyze(request)}
    except SandboxError as exc:
        out = {"success": False, "code": exc.code, "error": exc.message}
        if exc.line is not None:   # runtime error in the user's code (V2-F3)
            out["line"] = exc.line
        if exc.rule is not None:
            out["rule"] = exc.rule
        if exc.parameters is not None:   # UNBOUND_PARAMETERS (V2-F1)
            out["parameters"] = exc.parameters
        return out
    except Exception as exc:
        return _internal_error(exc)


def main():
    raw = sys.stdin.read()
    out = protect_stdout()
    try:
        request = json.loads(raw)
    except Exception as exc:
        body = _internal_error(exc)
    else:
        body = run_analysis(request)
    out.write(json.dumps(body))
    out.flush()
    # Skip interpreter teardown: threads left behind by user code cannot hang us.
    os._exit(0 if body["success"] else 1)


if __name__ == "__main__":
    main()
