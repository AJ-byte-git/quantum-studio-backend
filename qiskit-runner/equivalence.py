"""
equivalence — do two circuits do the same thing? (V2 spec §9, "F6")
===================================================================

The reusable API (the Chat agent's ``check_equivalence`` tool, V2-F7, calls it too):

    compare_circuits(qc_a, qc_b, *, layout_aware=True, pad_idle=False, ...) -> dict
    prepare_for_comparison(qc, lines=None) -> (stripped circuit, number removed)
    check_optimized(original, optimized, limits=None) -> selfCheck dict   (Optimize)
    op_equivalence(circuits, params, limits) -> dict                      (POST /equivalence)

Semantics (exact, ideal; no shots, no noise)
--------------------------------------------
- Both circuits become unitary matrices; ``equivalent`` is ``Operator.equiv``
  (equal up to a global phase). ``processFidelity`` is ``|tr(U†V)|² / d²``
  (Qiskit's ``process_fidelity`` for two unitaries): 1.0 when equivalent,
  0.0 for ``x`` against ``z``.
- ``prepare_for_comparison`` strips **final measurements, trailing resets and
  all barriers** first. A measurement or reset that is followed by more gates,
  or any control flow, → 422 ``VALIDATION_ERROR`` "Compare needs circuits
  without mid-circuit measurement (line N)".
- ≤ ``MAX_QUBITS`` (10) qubits (a 2^10 × 2^10 matrix), else 422 ``LIMIT_EXCEEDED``.
  Different qubit counts are a *result* (``equivalent: false``, ``reason``), not an error.
- Parameters: ``op_equivalence`` binds both circuits from the same ``parameterValues``
  (same name → same value). Missing values → 422 ``UNBOUND_PARAMETERS``.
- ``globalPhaseDiff`` (radians, B = e^{iφ}·A) is reported only when the circuits
  are equivalent and φ ≠ 0.

Layout (``layout_aware=True``, the default)
-------------------------------------------
A transpiled circuit carries ``circuit.layout`` (the initial placement of the
virtual qubits plus the permutation routing's SWAPs left behind). Its raw matrix
is *not* the program's: qubits are relabelled. The result is therefore built the
way ``Operator.from_circuit`` builds it (it applies the layout); the naive
``Operator(transpiled)`` does not, and gives a wrong answer for any routed circuit
(``test_equivalence.py`` proves both). With no layout this is the plain matrix.
``pad_idle=True`` (the Optimize self-check): when the transpiled circuit has more
qubits than the original (a device bigger than the program, ancillas appended
by the transpiler), the original is padded with idle qubits before comparing.

Speed
-----
``Operator(circuit)`` needs ~10 ms per gate at 10 qubits. The matrix comes from
Aer's unitary simulator with gate fusion instead (2–4× faster, ~1 s for a
typical 10-qubit circuit), falling back to ``Operator`` if Aer rejects the
circuit. Because the work grows as gates × 4^qubits, a cost estimate runs
first (``estimate_seconds``) and refuses jobs that would not fit the
budget: ``/equivalence`` gets ``LIMIT_EXCEEDED`` instead of an
``EXECUTION_TIMEOUT``, the Optimize self-check is skipped.
"""

import cmath
import math

import numpy as np

import thread_cap
from sandbox import SandboxError, instruction_lines

MAX_QUBITS = 10
IDLE_THRESHOLD = 1e-9          # |φ| below this is "no global phase difference"

# Cost model for the unitary simulation, calibrated at the container's 1-CPU cap
# (measured: ~6 ms per gate at 10 qubits, ~0.6 ms at 8, far less below):
#   seconds ≈ gates × (PER_GATE_S + PER_GATE_PER_ENTRY_S × 4^n)
# where ``gates`` is the size of the circuit after Aer's basis translation.
PER_GATE_S = 0.0001
PER_GATE_PER_ENTRY_S = 6e-9
COMPARE_BUDGET_S = 10.0        # /equivalence: refuse (LIMIT_EXCEEDED) above this estimate
SELF_CHECK_BUDGET_S = 1.5      # Optimize self-check: skip above this estimate (Optimize should feel instant)

_FLOW_NAMES = frozenset({"if_else", "for_loop", "while_loop", "switch_case", "box"})


class MidCircuitError(SandboxError):
    """A measurement, reset or control flow that is not at the end (422 ``VALIDATION_ERROR``)."""

    def __init__(self, kind: str, line, what: str = "Compare"):
        where = f" (line {line})" if line else ""
        super().__init__("VALIDATION_ERROR", f"{what} needs circuits without mid-circuit {kind}{where}.",
                         status=422)
        self.kind = kind
        self.at_line = line


# ─────────────────────────────────────────────────────────────────────────────
# Preparation
# ─────────────────────────────────────────────────────────────────────────────

def _flow_kind(op):
    from qiskit.circuit import ControlFlowOp

    if op.name == "measure":
        return "measurement"
    if op.name == "reset":
        return "reset"
    if op.name in _FLOW_NAMES or isinstance(op, ControlFlowOp):
        return "control flow"
    return None


def _line_of(lines, i):
    try:
        entry = lines[i]
        return entry.get("line") if isinstance(entry, dict) else None
    except Exception:  # noqa: BLE001 — never fail over the line data
        return None


def prepare_for_comparison(qc, lines=None, what: str = "Compare"):
    """
    ``(circuit, removed)``: *qc* without its barriers, final measurements and
    trailing resets (``removed`` counts the measurements and resets), or *qc*
    itself when there is nothing to strip. Layout, global phase and parameters
    are kept. A measurement/reset that is followed by anything on its qubit, or any
    control flow → :class:`MidCircuitError`, naming the source line when *lines*
    (``sandbox.instruction_lines`` of the same circuit; looked up if omitted) knows it.
    """
    data = qc.data
    blocked = set()
    drop = set()
    removed = 0
    for i in range(len(data) - 1, -1, -1):
        inst = data[i]
        name = inst.operation.name
        if name == "barrier":
            drop.add(i)
        elif name in ("measure", "reset") and not any(q in blocked for q in inst.qubits):
            drop.add(i)
            removed += 1
        else:
            blocked.update(inst.qubits)
    for i, inst in enumerate(data):
        if i in drop:
            continue
        kind = _flow_kind(inst.operation)
        if kind is not None:
            if lines is None:
                try:
                    lines = instruction_lines(qc)
                except Exception:  # noqa: BLE001
                    lines = []
            raise MidCircuitError(kind, _line_of(lines, i), what)
    if not drop:
        return qc, 0
    out = qc.copy_empty_like()
    for i, inst in enumerate(data):
        if i not in drop:
            out._append(inst)
    return out, removed


# ─────────────────────────────────────────────────────────────────────────────
# Unitaries
# ─────────────────────────────────────────────────────────────────────────────

def _aer_ready(qc):
    """*qc* translated for Aer's unitary simulator, with ``save_unitary`` appended."""
    from qiskit import transpile
    from qiskit_aer import AerSimulator

    if qc.num_qubits == 0:   # nothing to simulate: Operator handles it (a 1×1 phase)
        return None, qc
    sim = AerSimulator(method="unitary", fusion_enable=True, fusion_threshold=1, **thread_cap.aer_options())
    work = qc.copy()
    work.save_unitary()
    return sim, transpile(work, sim, optimization_level=0)


def estimate_seconds(size: int, num_qubits: int) -> float:
    """Estimated seconds to build one unitary of *size* gates on *num_qubits* qubits."""
    return size * (PER_GATE_S + PER_GATE_PER_ENTRY_S * 4 ** num_qubits)


def _matrix(qc, sim_and_circuit=None) -> np.ndarray:
    """The unitary of *qc* exactly as written (no layout applied), global phase included."""
    from qiskit.quantum_info import Operator

    try:
        sim, t = sim_and_circuit or _aer_ready(qc)
        if sim is None:
            return np.asarray(Operator(qc).data)
        return np.asarray(sim.run(t).result().get_unitary(t).data)
    except Exception:  # noqa: BLE001 — Aer rejected it (or no qubits): Qiskit's own conversion decides
        return np.asarray(Operator(qc).data)


def _inverse(pattern) -> list:
    return [int(i) for i in np.argsort(pattern)]


def _apply_layout(op, circuit):
    """
    *op* (the matrix of *circuit* as written) with the circuit's transpile layout
    applied: the steps of ``Operator.from_circuit`` (see the module doc), checked
    against it in ``test_equivalence.py``.
    """
    layout = getattr(circuit, "_layout", None)
    if layout is None:
        return op
    initial = layout.initial_layout
    final = getattr(layout, "final_layout", None)
    if initial is not None:
        input_qubits = [None] * len(layout.input_qubit_mapping)
        for q, p in layout.input_qubit_mapping.items():
            input_qubits[p] = q
        permutation = [int(i) for i in initial.to_permutation(input_qubits)]
        op = op.apply_permutation(permutation, True)
        if final is not None:
            op = op.apply_permutation(_inverse([int(i) for i in final.to_permutation(circuit.qubits)]), False)
        return op.apply_permutation(_inverse(permutation), False)
    if final is not None:
        return op.apply_permutation(_inverse([int(i) for i in final.to_permutation(circuit.qubits)]), False)
    return op


def circuit_operator(qc, layout_aware: bool = True, sim_and_circuit=None):
    """The ``Operator`` of *qc* (already stripped by ``prepare_for_comparison``)."""
    from qiskit.quantum_info import Operator

    op = Operator(_matrix(qc, sim_and_circuit))
    return _apply_layout(op, qc) if layout_aware else op


# ─────────────────────────────────────────────────────────────────────────────
# Comparison
# ─────────────────────────────────────────────────────────────────────────────

def _check_qubits(qc, which: str, cap: int):
    if qc.num_qubits > cap:
        raise SandboxError(
            "LIMIT_EXCEEDED",
            f"Compare is limited to {cap} qubits (circuit {which} has {qc.num_qubits}).",
        )


def _same_statistics(u, v, measured, tolerance: float = 1e-8) -> bool:
    """``V·U†`` has no weight between different outcomes of the *measured* qubits (see ``compare_circuits``)."""
    mask = 0
    for q in measured:
        mask |= 1 << int(q)
    w = v @ u.conj().T
    index = np.arange(w.shape[0])
    off_block = ((index[:, None] ^ index[None, :]) & mask) != 0
    leak = float(np.sum(np.abs(w[off_block]) ** 2)) / w.shape[0]
    return leak < tolerance


def _different_sizes(na: int, nb: int, ignored: bool) -> dict:
    def q(n):
        return f"{n} qubit" + ("" if n == 1 else "s")

    return {
        "equivalent": False,
        "processFidelity": None,
        "numQubits": [na, nb],
        "reason": f"A has {q(na)}, B has {q(nb)}",
        "measurementsIgnored": ignored,
    }


def _r(x: float, digits: int = 12) -> float:
    return round(float(x), digits) + 0.0   # "+ 0.0": never -0.0 in the JSON


def measured_qubits(qc) -> list:
    """Indices of the qubits *qc* measures (call it before ``prepare_for_comparison`` strips them)."""
    return sorted({qc.find_bit(q).index for inst in qc.data if inst.operation.name == "measure"
                   for q in inst.qubits})


def compare_circuits(qc_a, qc_b, *, layout_aware: bool = True, pad_idle: bool = False,
                     measured=None, max_qubits: int = MAX_QUBITS,
                     budget_s: float = COMPARE_BUDGET_S) -> dict:
    """
    Compare two parameter-free circuits (module doc). Returns::

        { equivalent: bool, processFidelity: float | None, numQubits: [a, b],
          measurementsIgnored: bool, globalPhaseDiff?: float, reason?: str }

    ``processFidelity`` is ``None`` (and ``reason`` says why) when the qubit
    counts differ. With *measured* (qubit indices; the Optimize self-check passes the
    qubits the program measures) ``equivalent`` means "the same measurement
    statistics for every input", not the same unitary: the transpiler may drop a
    diagonal gate (``rz``, ``z``, ``cz``…) just before a final measurement. That holds
    exactly when ``V·U†`` keeps every outcome subspace of the measured qubits (it is
    block-diagonal); ``globalPhaseDiff`` is not reported then. Raises ``SandboxError``: ``LIMIT_EXCEEDED`` (too many qubits,
    or too much work for *budget_s*), ``VALIDATION_ERROR`` (mid-circuit
    measurement, reset or control flow), ``UNBOUND_PARAMETERS``,
    ``UNSUPPORTED_CIRCUIT`` (Qiskit cannot build the unitary).
    """
    from qiskit.quantum_info import Operator

    _check_qubits(qc_a, "A", max_qubits)
    _check_qubits(qc_b, "B", max_qubits)
    if qc_a.parameters or qc_b.parameters:
        names = [p.name for p in list(qc_a.parameters) + list(qc_b.parameters)]
        raise SandboxError("UNBOUND_PARAMETERS",
                           f"This circuit has unbound parameters: {', '.join(dict.fromkeys(names))}",
                           parameters=list(dict.fromkeys(names)))

    same = qc_a is qc_b
    a, removed_a = prepare_for_comparison(qc_a)
    b, removed_b = (a, removed_a) if same else prepare_for_comparison(qc_b)
    ignored = bool(removed_a or removed_b)
    na, nb = a.num_qubits, b.num_qubits
    if na != nb and not (pad_idle and na < nb):
        return _different_sizes(na, nb, ignored)

    ready_a = _aer_ready(a)
    ready_b = ready_a if same else _aer_ready(b)
    estimate = estimate_seconds(ready_a[1].size(), na) + (0 if same else estimate_seconds(ready_b[1].size(), nb))
    if estimate > budget_s:
        raise SandboxError(
            "LIMIT_EXCEEDED",
            f"These circuits are too large to compare quickly ({max(na, nb)} qubits, "
            f"about {ready_a[1].size() + ready_b[1].size()} gates after translation). Try fewer gates or qubits.",
        )

    op_a = circuit_operator(a, layout_aware, ready_a)
    op_b = op_a if same else circuit_operator(b, layout_aware, ready_b)
    if op_a.num_qubits < op_b.num_qubits:   # pad_idle: the program on the low qubits, idle ones above
        op_a = op_a.expand(Operator(np.eye(2 ** (op_b.num_qubits - op_a.num_qubits))))
    if op_a.dim != op_b.dim:
        return _different_sizes(op_a.num_qubits, op_b.num_qubits, ignored)

    overlap = complex(np.vdot(op_a.data, op_b.data))          # tr(A† B)
    dim = op_a.dim[0]
    fidelity = min(1.0, abs(overlap) ** 2 / dim ** 2)
    if measured:
        equivalent = _same_statistics(op_a.data, op_b.data, measured)
    else:
        equivalent = bool(op_a.equiv(op_b))
    out = {
        "equivalent": equivalent,
        "processFidelity": _r(fidelity),
        "numQubits": [na, nb],
        "measurementsIgnored": ignored,
    }
    if equivalent and not measured:
        phase = cmath.phase(overlap)
        if phase <= -math.pi + IDLE_THRESHOLD:
            phase = math.pi
        if abs(phase) > IDLE_THRESHOLD:
            out["globalPhaseDiff"] = _r(phase, 9)
    return out


# ─────────────────────────────────────────────────────────────────────────────
# The Optimize self-check
# ─────────────────────────────────────────────────────────────────────────────

def check_optimized(original, optimized, limits=None) -> dict:
    """
    ``{ status: "preserved" | "changed" | "skipped", processFidelity?, reason? }``
    for ``/optimize`` (``processFidelity`` only with ``changed``): the circuit as
    written (bound) against the transpiled one, layout-aware, ignoring global phase.
    A circuit that measures is judged by its measurement statistics (levels 2 and 3
    remove diagonal gates before a final measurement, so the unitary may legitimately
    differ); one that does not, by its unitary. It never raises: whatever stops the
    check becomes ``skipped`` with a short ``reason`` (the webview writes
    "Self-check skipped: <reason>").
    """
    cap = min(MAX_QUBITS, int((limits or {}).get("maxSvQubits", MAX_QUBITS)))
    try:
        measured = measured_qubits(original)
        if original.parameters or optimized.parameters:
            return {"status": "skipped", "reason": "the circuit has unbound parameters"}
        if original.num_qubits > cap or optimized.num_qubits > cap:
            return {"status": "skipped", "reason": f"more than {cap} qubits"}
        result = compare_circuits(original, optimized, layout_aware=True, pad_idle=True, measured=measured,
                                  max_qubits=cap, budget_s=SELF_CHECK_BUDGET_S)
    except MidCircuitError as exc:
        return {"status": "skipped", "reason": f"mid-circuit {exc.kind}"}
    except SandboxError as exc:
        if exc.code == "LIMIT_EXCEEDED":
            return {"status": "skipped", "reason": "circuit too large to check quickly. Use the Compare card instead"}
        return {"status": "skipped", "reason": "Qiskit cannot build this circuit's unitary"}
    except Exception as exc:  # noqa: BLE001 — a self-check must never fail an Optimize
        return {"status": "skipped", "reason": f"internal error ({type(exc).__name__})"}
    if result["processFidelity"] is None:
        return {"status": "skipped", "reason": "the qubit counts differ"}
    if result["equivalent"]:
        return {"status": "preserved"}
    return {"status": "changed", "processFidelity": result["processFidelity"]}


# ─────────────────────────────────────────────────────────────────────────────
# POST /equivalence
# ─────────────────────────────────────────────────────────────────────────────

def op_equivalence(circuits, params: dict, limits: dict) -> dict:
    """
    ``/equivalence``: ``circuits`` is ``[A, B]`` (the same object twice is fine).
    Order: qubit cap, mid-circuit check (with source lines), binding, comparison.
    """
    from binding import bind_parameters_many

    cap = min(MAX_QUBITS, int(limits.get("maxSvQubits", MAX_QUBITS)))
    qc_a, qc_b = circuits
    _check_qubits(qc_a, "A", cap)
    _check_qubits(qc_b, "B", cap)
    stripped_a, removed_a = prepare_for_comparison(qc_a)
    stripped_b, removed_b = (stripped_a, removed_a) if qc_b is qc_a else prepare_for_comparison(qc_b)
    bound_a, bound_b = bind_parameters_many([stripped_a, stripped_b], params.get("parameterValues"))
    if qc_b is qc_a:
        bound_b = bound_a
    result = compare_circuits(bound_a, bound_b, layout_aware=True, max_qubits=cap)
    # compare_circuits sees already-stripped circuits: report what *this* call ignored
    result["measurementsIgnored"] = bool(removed_a or removed_b)
    return result
