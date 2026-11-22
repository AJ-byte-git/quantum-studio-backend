"""
Quantum Circuit Analyzer
========================

Runs one analysis operation on one circuit from the user's code, for
``/simulate``, ``/statevector``, ``/noise`` and ``/optimize`` (spec §12.4–§12.7),
``/inspect`` (the step-through State Inspector, V2 spec §4; ``inspector.py``),
``/observable`` and ``/sweep`` (⟨O⟩ and parameter sweeps, V2 spec §7; ``observable.py``),
and ``/equivalence`` (do two circuits do the same thing, V2 spec §9; ``equivalence.py``, which
also gives ``/optimize`` its ``selfCheck``).
``app.py`` calls ``run_analysis(request)`` inside a job process forked from the
warm pool (``pool.py`` / ``job.py``). It can also be run standalone for
debugging, with the request on stdin and the result on stdout.

request (a dict; one JSON object on stdin when standalone)::

    {
        "op":      "simulate" | "statevector" | "noise" | "optimize" | "inspect"
                   | "observable" | "sweep" | "equivalence",
        "code":    "<python source>",
        "circuit": "<variable name>",   # "equivalence": "circuitA" and "circuitB" instead
        "params":  { ... op-specific, already validated by app.py ...,
                     "parameterValues": { "<name>": number }   # every op, V2-F4 },
        "limits":  { "maxSimQubits": 20, "maxSvQubits": 16 }
    }

Limits arrive in the request rather than through environment variables
because the job process runs with a stripped environment.

result (a dict; one JSON object on stdout when standalone)::

    { "success": true,  "result": { ... } }
    { "success": false, "code": "<ERROR_CODE>", "error": "<message>" }

A failure may also carry ``line`` (a runtime error in the user's code, V2-F3),
``rule`` (``"compose-width"``, V2-F3) and, for ``UNBOUND_PARAMETERS``,
``parameters`` (the unbound names, V2-F1; every op since V2-F4), and
``httpStatus`` (an HTTP status override that ``app.py`` consumes, V2-F4).

Target (V2 spec §8, "F5"): ``simulate``, ``noise`` (model ``"device"``) and ``optimize`` take
``params["target"] = {"type": "device", "name": "<fake IBM device>"}`` (absent or ``{"type":
"ideal"}``: today's behaviour). The device side lives in ``devices.py``; every ideal field of
the result stays, and a device result adds ``device``, ``map`` and ``details``.

Parameters (V2-F4): ``analyze()`` binds ``params["parameterValues"]`` through
``binding.bind_parameters`` for simulate, statevector and noise (a circuit with
unbound parameters → 422 UNBOUND_PARAMETERS). ``/optimize`` transpiles the
*bound* circuit when values are given and the circuit unbound when none are
(today's V1/V2 behaviour; the gate counts then include the parametrised gates).
``/inspect``, ``/observable`` and ``/sweep`` bind themselves because they need
the unbound circuit for source lines (and ``/sweep`` binds one parameter per point).
"""

import json
import math
import os
import sys

import numpy as np

import thread_cap
from binding import bind_parameters
from device_catalog import MAX_DEVICE_OPTIMIZE_QUBITS, MAX_DEVICE_PROGRAM_QUBITS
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


def _device_name(params: dict):
    """The device the request targets, or None for the ideal simulator (app.py validated the shape)."""
    target = params.get("target")
    if isinstance(target, dict) and target.get("type") == "device":
        return target.get("name")
    return None


DEVICE_LEVEL = 1   # optimization level for Simulation and Noise on a device (Optimize: the user's level)


def _device_run(run_qc, name: str, shots: int, what: str, seed):
    """
    Route *run_qc* onto device *name* and simulate it with the chip's measured noise.
    Returns ``(device_counts, routed, baseline)``. Raises ``LIMIT_EXCEEDED`` before any
    simulation if the routed circuit is too wide or the estimate says it would not finish.
    """
    import devices

    routed = devices.route(run_qc, name, DEVICE_LEVEL, SEED_TRANSPILER)
    if devices.has_control_flow(routed.circuit):
        raise SandboxError("UNSUPPORTED_CIRCUIT",
                           f"{what} on a device does not support classical control flow yet. Use the Ideal simulator.")
    active, method = devices.check_cost(routed, name, shots)
    from qiskit_aer import AerSimulator

    sim = AerSimulator(noise_model=devices.noise_model(name, active), method=method, **thread_cap.aer_options())
    opts = {"shots": shots}
    if seed is not None:
        opts["seed_simulator"] = int(seed)
    counts = _counts(sim.run(devices.compact(routed, active), **opts).result())
    return counts, routed, devices.ideal_baseline(run_qc, name, DEVICE_LEVEL, SEED_TRANSPILER)


# ─────────────────────────────────────────────────────────────────────────────
# Operations
# ─────────────────────────────────────────────────────────────────────────────

def op_simulate(qc, params, limits):
    from qiskit import transpile
    from qiskit_aer import AerSimulator

    _check_qubits(qc, limits["maxSimQubits"], "Simulation")
    device = _device_name(params)
    if device:
        import devices

        devices.check_program(qc, device, MAX_DEVICE_PROGRAM_QUBITS, "Simulation")
        devices.check_shots(int(params.get("shots", 1000)))
    run_qc, added = _with_measurements(qc)

    sim = AerSimulator(**thread_cap.aer_options())
    tqc = transpile(run_qc, sim, seed_transpiler=SEED_TRANSPILER)
    opts = _run_options(params)
    result = sim.run(tqc, **opts).result()

    out = {
        "shots": opts["shots"],
        "numClbits": int(run_qc.num_clbits),
        "counts": _counts(result),
        "measurementsAdded": added,
    }
    if device:   # the same circuit on the chip: its counts next to the ideal ones
        from qiskit.quantum_info import hellinger_fidelity

        import devices

        counts, routed, baseline = _device_run(run_qc, device, opts["shots"], "Simulation", params.get("seed"))
        out["deviceCounts"] = counts
        out["hellingerFidelity"] = _r6(hellinger_fidelity(out["counts"], counts))
        out.update(devices.report(run_qc, routed, baseline, device))
    return out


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
    if model == "device":   # the chip's measured errors (V2 spec §8); the other models ignore `target`
        return _op_noise_device(qc, params)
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
    ideal = _counts(AerSimulator(**thread_cap.aer_options()).run(tqc, **opts).result())
    noisy = _counts(AerSimulator(noise_model=noise_model, **thread_cap.aer_options()).run(tqc, **opts).result())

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


def _op_noise_device(qc, params):
    """Noise with model ``"device"``: the circuit routed onto the chip, simulated with its measured errors."""
    from qiskit import transpile
    from qiskit.quantum_info import hellinger_fidelity
    from qiskit_aer import AerSimulator

    import devices

    name = _device_name(params)
    if name is None:
        raise SandboxError("VALIDATION_ERROR", "The device noise model needs a device target.")
    devices.check_program(qc, name, MAX_DEVICE_PROGRAM_QUBITS, "Noise simulation")
    opts = _run_options(params)
    devices.check_shots(opts["shots"])

    run_qc, added = _with_measurements(qc)
    ideal = _counts(AerSimulator(**thread_cap.aer_options()).run(transpile(run_qc, AerSimulator(), seed_transpiler=SEED_TRANSPILER), **opts).result())
    noisy, routed, baseline = _device_run(run_qc, name, opts["shots"], "Noise simulation", params.get("seed"))

    out = {
        "model": "device",
        "shots": opts["shots"],
        "ideal": ideal,
        "noisy": noisy,
        "hellingerFidelity": _r6(hellinger_fidelity(ideal, noisy)),
        "measurementsAdded": added,
        "basisGates": devices.device_info(name)["nativeGates"],
    }
    out.update(devices.report(run_qc, routed, baseline, name))
    return out


def op_optimize(qc, params, limits):
    from qiskit.transpiler import generate_preset_pass_manager

    level = int(params.get("level", 2))
    # Values given → transpile the bound circuit (rx(0) can vanish, so the counts
    # describe that point). None given → the circuit as written, parameters free:
    # the transpiler handles those, and the counts are the "structural" ones.
    if params.get("parameterValues"):
        qc = bind_parameters(qc, params["parameterValues"])

    device = _device_name(params)
    if device:
        return _op_optimize_device(qc, params, limits, device, level)

    def compile_at(lvl):
        pm = generate_preset_pass_manager(
            optimization_level=lvl,
            basis_gates=BASIS_GATES,
            seed_transpiler=SEED_TRANSPILER,
        )
        return pm.run(qc)

    before = compile_at(0)
    after = before if level == 0 else compile_at(level)

    from equivalence import check_optimized

    return {
        "level": level,
        "basisGates": sorted(BASIS_GATES),
        "before": _summary(before),
        "after": _summary(after),
        # V2-F6: the circuit as written (bound) against the optimized one, layout-aware
        "selfCheck": check_optimized(qc, after, limits),
    }


def _op_optimize_device(qc, params, limits, name: str, level: int):
    """
    Optimize with a device target: real layout and routing onto the chip. ``before`` is the
    circuit compiled for the chip's gates with every qubit connected to every other; ``after`` is
    what the chip needs (SWAPs, a deeper circuit). The self-check compares the *active* qubits of
    the routed circuit (not all 127) with the program, layout-aware.
    """
    import devices
    from equivalence import check_optimized

    devices.check_program(qc, name, MAX_DEVICE_OPTIMIZE_QUBITS, "Optimize")
    baseline = devices.ideal_baseline(qc, name, level, SEED_TRANSPILER)
    routed = devices.route(qc, name, level, SEED_TRANSPILER)
    if devices.has_control_flow(routed.circuit):
        self_check = {"status": "skipped", "reason": "mid-circuit control flow"}
    else:
        try:
            self_check = check_optimized(qc, devices.compact(routed), limits)
        except SandboxError:
            self_check = {"status": "skipped", "reason": "the routed circuit could not be reduced to its active qubits"}
    out = {
        "level": level,
        "basisGates": devices.device_info(name)["nativeGates"],
        "before": _summary(baseline),
        "after": _summary(routed.circuit),
        "selfCheck": self_check,
    }
    out.update(devices.report(qc, routed, baseline, name))
    return out


def op_inspect(qc, params, limits):
    """Every step of the circuit's unitary prefix (V2 spec §4; see ``inspector.py``)."""
    from inspector import inspect_circuit

    # The user code ran with line tracking on (analyze()): each step gets its line.
    try:
        lines = instruction_lines(qc)
    except Exception:  # never fail an inspection over the line data
        lines = None
    return inspect_circuit(qc, params, lines)


def op_observable(qc, params, limits):
    """⟨O⟩ for a Pauli observable (V2 spec §7; see ``observable.py``)."""
    from observable import op_observable as run

    return run(qc, params, limits)


def op_sweep(qc, params, limits):
    """⟨O⟩ against one parameter (V2 spec §7; see ``observable.py``)."""
    from observable import op_sweep as run

    return run(qc, params, limits)


def op_equivalence(circuits, params, limits):
    """Do two circuits do the same thing? (V2 spec §9; see ``equivalence.py``). *circuits* = [A, B]."""
    from equivalence import op_equivalence as run

    return run(circuits, params, limits)


OPS = {
    "simulate": op_simulate,
    "statevector": op_statevector,
    "noise": op_noise,
    "optimize": op_optimize,
    "inspect": op_inspect,
    "observable": op_observable,
    "sweep": op_sweep,
    "equivalence": op_equivalence,
}

# Ops that need each instruction's source line (sandbox line tracking, V2 spec §3).
TRACK_LINES_OPS = frozenset({"inspect", "observable", "sweep", "equivalence"})

# Ops that bind parameterValues themselves (they need the unbound circuit first).
# /optimize binds only when values are given (see op_optimize).
SELF_BINDING_OPS = frozenset({"inspect", "observable", "sweep", "optimize", "equivalence"})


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
    if request["op"] == "equivalence":   # two circuits from the same run (V2-F6)
        qc = [get_circuit(namespace, request["circuitA"]), get_circuit(namespace, request["circuitB"])]
    else:
        qc = get_circuit(namespace, request["circuit"])

    try:
        if request["op"] not in SELF_BINDING_OPS:
            qc = bind_parameters(qc, params.get("parameterValues"))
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
        if exc.status is not None:       # HTTP status override, read and removed by app.py (V2-F4)
            out["httpStatus"] = exc.status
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
