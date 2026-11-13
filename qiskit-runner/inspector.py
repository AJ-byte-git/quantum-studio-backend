"""
inspector — the step-through State Inspector (V2 spec §4, "F1")
===============================================================

``circuit_analyzer.py`` runs ``inspect_circuit()`` for ``POST /inspect``. One
request returns the state after **every** top-level instruction of one
circuit, so the extension can scrub through the steps without asking again.

Steps
-----
- **Step 0** is the initial state |0…0⟩, with ``index`` and ``op`` null. It
  carries the circuit's global phase (so the last step equals
  ``Statevector(qc)`` and the Analyze Statevector card).
- **Step k** (k ≥ 1) is the state *after* instruction ``qc.data[k-1]``.
  ``index`` is that instruction's position in ``qc.data``, the same index as
  ``/extract``'s ``lines`` and ``drawingMap``; ``op.line`` comes from ``lines``.
- One step per top-level instruction. A library or composite gate (``QFT(4)``
  composed in, a sub-circuit appended) is one step. ``barrier`` and ``delay``
  are steps with no state change, so the indices stay aligned.
- **Stop rule**: the run stops *before* the first ``measure``, ``reset``,
  control-flow block (``if_test``, ``for_loop``, ``while_loop``, ``switch``,
  ``box``) or any other instruction that is not unitary (``initialize``, which
  resets; an appended sub-circuit that measures; an opaque instruction).
  ``stoppedAt`` names it: ``{ index, name, line, reason }`` with *reason*
  ``"measure"`` | ``"reset"`` | ``"control-flow"`` | ``"non-unitary"`` |
  ``"unsupported"`` (a gate whose action cannot be computed: no matrix and no
  definition). The steps before it are complete.
- At most ``MAX_STEPS`` instructions are evaluated. ``truncated`` is true when
  the circuit has more (and none of the first ``MAX_STEPS`` stopped it). The
  instruction right after the cap is still checked, so a measurement there
  reports ``stoppedAt`` rather than ``truncated``.

Numbers
-------
- **Amplitudes**: the top ``TOP_AMPLITUDES`` by probability, only those with
  probability > ``MIN_PROBABILITY``, ties in basis-index order; values rounded
  to 6 decimals. ``basis`` is the bitstring in Qiskit's **little-endian**
  order: qubit 0 is the *rightmost* character. ``totalNonZero`` counts every
  basis state above the threshold, shown or not.
- **Bloch vectors**, one per qubit, from that qubit's 2×2 reduced density
  matrix, computed directly from the statevector (never a ``DensityMatrix``,
  which would be 4ⁿ entries: 268 MB per step at 12 qubits). For qubit q the
  amplitudes are viewed as an array of shape ``(2^(n-1-q), 2, 2^q)``; the
  middle axis is qubit q. With ``a0 = ψ[:, 0, :]`` and ``a1 = ψ[:, 1, :]``::

      ρ00 = Σ|a0|²    ρ11 = Σ|a1|²    ρ01 = Σ a0·conj(a1)
      x = 2·Re ρ01    y = −2·Im ρ01    z = ρ00 − ρ11
      purity = Tr ρ² = ρ00² + ρ11² + 2·|ρ01|²   (= (1 + |r|²) / 2)

  These are ⟨X⟩, ⟨Y⟩, ⟨Z⟩ = Tr(ρσ), the convention of Qiskit's
  ``plot_bloch_multivector``: |+⟩ → x = +1, |+i⟩ = S·H|0⟩ → y = +1,
  |0⟩ → z = +1. ``test_inspect.py`` checks them against ``partial_trace``.

Evolution
---------
One flat statevector is evolved instruction by instruction (the same tensor
contraction as ``Statevector.evolve``). Qiskit's own ``evolve`` turns every
gate into a dense matrix when it can: ``QFTGate(12).to_matrix()`` alone is a
4096 × 4096 complex matrix (268 MB, ~0.7 s). So a dense matrix is used only
for gates on at most ``DENSE_MAX_QUBITS`` qubits (or an explicit
``unitary`` gate, whose matrix the user already built); larger gates are
applied through their definition, recursively.
"""

import numpy as np
from qiskit.circuit import ControlFlowOp, Gate, Instruction

from sandbox import SandboxError

MAX_QUBITS = 12            # V2 spec §4.3
MAX_STEPS = 200            # instructions evaluated per request (V2 spec §4.3)
TOP_AMPLITUDES = 16        # V2 spec §4.2
MIN_PROBABILITY = 1e-6     # V2 spec §4.2
DENSE_MAX_QUBITS = 6       # larger gates go through their definition (see "Evolution")
MAX_DEFINITION_DEPTH = 32  # nesting of definitions followed before giving up
MAX_PARAMETER_NAMES = 1000 # names returned with UNBOUND_PARAMETERS
NAMES_IN_MESSAGE = 10      # names listed in the UNBOUND_PARAMETERS message

NO_STATE_CHANGE = frozenset({"barrier", "delay"})
FLOW_NAMES = frozenset({"if_else", "for_loop", "while_loop", "switch_case", "box"})


class _CannotApply(Exception):
    """The action of an instruction on the state cannot be computed."""


def _r6(x: float) -> float:
    # "+ 0.0" turns -0.0 into 0.0 so JSON never shows "-0.0"
    return round(float(x), 6) + 0.0


# ─────────────────────────────────────────────────────────────────────────────
# Which instructions the Inspector steps through
# ─────────────────────────────────────────────────────────────────────────────

def _is_unitary(op, depth: int = 0) -> bool:
    """True if *op* acts on its qubits as a unitary (a gate, or a composite of gates)."""
    name = op.name
    if name in ("measure", "reset") or name in FLOW_NAMES or isinstance(op, ControlFlowOp):
        return False
    if isinstance(op, Gate) or name in NO_STATE_CHANGE:
        return True
    if isinstance(op, Instruction):
        if depth >= MAX_DEFINITION_DEPTH:
            return False
        try:
            definition = op.definition
        except Exception:  # noqa: BLE001 — a definition that cannot be built is not steppable
            return False
        if definition is None:   # opaque instruction (e.g. a classical `store`)
            return False
        return all(not inst.clbits and _is_unitary(inst.operation, depth + 1) for inst in definition.data)
    # Other operation types (Clifford, AnnotatedOperation): unitary if they have a matrix.
    return callable(getattr(op, "to_matrix", None))


def _stop_reason(inst):
    """Why the Inspector stops before *inst* (a top-level CircuitInstruction), or None."""
    op = inst.operation
    name = op.name
    if name == "measure":
        return "measure"
    if name == "reset":
        return "reset"
    if name in FLOW_NAMES or isinstance(op, ControlFlowOp):
        return "control-flow"
    if name in NO_STATE_CHANGE:
        return None
    if inst.clbits or not _is_unitary(op):
        return "non-unitary"
    return None


# ─────────────────────────────────────────────────────────────────────────────
# Statevector evolution
# ─────────────────────────────────────────────────────────────────────────────

def _matrix(op, k: int):
    """The 2^k × 2^k matrix of *op*, or None if it has none."""
    to_matrix = getattr(op, "to_matrix", None)
    if not callable(to_matrix):
        return None
    try:
        mat = np.asarray(to_matrix(), dtype=complex)
    except Exception:  # noqa: BLE001 — "to_matrix not defined", unbound parameters, …
        return None
    dim = 1 << k
    return mat if mat.shape == (dim, dim) else None


def _apply_matrix(psi: np.ndarray, n: int, mat: np.ndarray, qargs) -> np.ndarray:
    """``mat`` applied to qubits *qargs* of the flat *n*-qubit statevector *psi* (a new array)."""
    k = len(qargs)
    if k == 0:   # e.g. GlobalPhaseGate
        return psi * mat[0, 0]
    # As Statevector._evolve_operator: tensor axis j is qubit n-1-j, and the
    # matrix's most significant index bit is qargs[-1].
    axes = [n - 1 - q for q in reversed(qargs)]
    perm = axes + [a for a in range(n) if a not in axes]
    tensor = np.transpose(psi.reshape((2,) * n), perm).reshape(1 << k, -1)
    tensor = (mat @ tensor).reshape((2,) * n)
    return np.transpose(tensor, np.argsort(perm)).reshape(-1)


def _evolve(psi: np.ndarray, n: int, op, qargs, depth: int = 0) -> np.ndarray:
    """*psi* after *op* on qubits *qargs* (positions in the statevector)."""
    name = op.name
    if name in NO_STATE_CHANGE:
        return psi
    k = len(qargs)
    dense = k <= DENSE_MAX_QUBITS or name == "unitary"
    if dense:
        mat = _matrix(op, k)
        if mat is not None:
            return _apply_matrix(psi, n, mat, qargs)
    try:
        definition = op.definition if isinstance(op, Instruction) else None
    except Exception:  # noqa: BLE001
        definition = None
    if definition is None:
        mat = None if dense else _matrix(op, k)   # last resort for a large gate
        if mat is not None:
            return _apply_matrix(psi, n, mat, qargs)
        raise _CannotApply(name)
    if depth >= MAX_DEFINITION_DEPTH:
        raise _CannotApply(name)
    if definition.global_phase:
        psi = psi * np.exp(1j * float(definition.global_phase))
    local = {bit: i for i, bit in enumerate(definition.qubits)}
    for inst in definition.data:
        if inst.clbits:
            raise _CannotApply(name)
        psi = _evolve(psi, n, inst.operation, [qargs[local[q]] for q in inst.qubits], depth + 1)
    return psi


# ─────────────────────────────────────────────────────────────────────────────
# What each step reports
# ─────────────────────────────────────────────────────────────────────────────

def bloch_vectors(psi: np.ndarray, n: int) -> list:
    """``[{x, y, z, purity}]`` per qubit, from the 2×2 reduced density matrices (see the module doc)."""
    out = []
    for q in range(n):
        view = psi.reshape(1 << (n - 1 - q), 2, 1 << q)
        a0 = view[:, 0, :]
        a1 = view[:, 1, :]
        p0 = float(np.vdot(a0, a0).real)
        p1 = float(np.vdot(a1, a1).real)
        r01 = complex(np.vdot(a1, a0))   # Σ a0 · conj(a1)
        out.append({
            "x": _r6(2.0 * r01.real),
            "y": _r6(-2.0 * r01.imag),
            "z": _r6(p0 - p1),
            "purity": _r6(p0 * p0 + p1 * p1 + 2.0 * (r01.real * r01.real + r01.imag * r01.imag)),
        })
    return out


def top_amplitudes(psi: np.ndarray, n: int):
    """``(amplitudes, totalNonZero)``: the top TOP_AMPLITUDES basis states above MIN_PROBABILITY."""
    probs = psi.real * psi.real + psi.imag * psi.imag
    keep = np.flatnonzero(probs > MIN_PROBABILITY)
    # Highest probability first; equal ones (to 12 decimals) in basis order.
    order = keep[np.argsort(-np.round(probs[keep], 12), kind="stable")][:TOP_AMPLITUDES]
    amplitudes = [
        {
            "basis": format(int(i), f"0{n}b") if n else "",
            "re": _r6(psi[i].real),
            "im": _r6(psi[i].imag),
            "probability": _r6(probs[i]),
        }
        for i in order
    ]
    return amplitudes, int(keep.size)


def _step(index, op, psi: np.ndarray, n: int) -> dict:
    amplitudes, total = top_amplitudes(psi, n)
    return {
        "index": index,
        "op": op,
        "amplitudes": amplitudes,
        "totalNonZero": total,
        "bloch": bloch_vectors(psi, n),
    }


def _line(lines, i):
    entry = lines[i] if lines is not None and i < len(lines) else None
    return entry.get("line") if isinstance(entry, dict) else None


def _qubit_labels(qc) -> list:
    """Names as the text drawing shows them: ``q_0`` (``reg_index``), or ``anc`` for a 1-qubit register."""
    labels = []
    for i, bit in enumerate(qc.qubits):
        regs = qc.find_bit(bit).registers
        if regs:
            reg, idx = regs[0]
            labels.append(reg.name if reg.size == 1 else f"{reg.name}_{idx}")
        else:
            labels.append(f"q_{i}")
    return labels


# ─────────────────────────────────────────────────────────────────────────────
# Parameters
# ─────────────────────────────────────────────────────────────────────────────

def _bind(qc, values):
    """
    *qc* with every parameter bound from *values* (name → number), or *qc*
    itself if it has none. Missing names raise 422 UNBOUND_PARAMETERS with the
    missing names in ``parameters``; names the circuit does not use are ignored.
    """
    params = list(qc.parameters)   # sorted by name (ParameterVector elements by index)
    if not params:
        return qc
    values = values if isinstance(values, dict) else {}
    missing = [p.name for p in params if p.name not in values]
    if missing:
        shown = ", ".join(missing[:NAMES_IN_MESSAGE])
        if len(missing) > NAMES_IN_MESSAGE:
            shown += f" and {len(missing) - NAMES_IN_MESSAGE} more"
        raise SandboxError(
            "UNBOUND_PARAMETERS",
            f"This circuit has unbound parameters: {shown}",
            parameters=missing[:MAX_PARAMETER_NAMES],
        )
    return qc.assign_parameters({p: float(values[p.name]) for p in params}, inplace=False)


# ─────────────────────────────────────────────────────────────────────────────
# Entry point
# ─────────────────────────────────────────────────────────────────────────────

def inspect_circuit(qc, params: dict, lines=None) -> dict:
    """
    The ``/inspect`` result for *qc* (see the module doc). *lines* is
    ``sandbox.instruction_lines(qc)`` (or None): it gives each step's ``line``.
    """
    n = qc.num_qubits
    if n > MAX_QUBITS:
        raise SandboxError(
            "LIMIT_EXCEEDED",
            f"The Inspector is limited to {MAX_QUBITS} qubits (circuit has {n}).",
        )
    # Binding keeps the instructions and their order, so `lines` still lines up.
    bound = _bind(qc, (params or {}).get("parameterValues"))

    psi = np.zeros(1 << n, dtype=complex)
    psi[0] = np.exp(1j * float(bound.global_phase)) if bound.global_phase else 1.0
    steps = [_step(None, None, psi, n)]
    position = {bit: i for i, bit in enumerate(bound.qubits)}

    stopped = None
    truncated = False
    data = bound.data
    for i, inst in enumerate(data):
        op = inst.operation
        reason = _stop_reason(inst)
        if reason is None and i >= MAX_STEPS:
            truncated = True
            break
        if reason is None:
            qargs = [position[q] for q in inst.qubits]
            try:
                psi = _evolve(psi, n, op, qargs)
            except _CannotApply:
                reason = "unsupported"
        if reason is not None:
            stopped = {"index": i, "name": op.name, "line": _line(lines, i), "reason": reason}
            break
        steps.append(_step(i, {"name": op.name, "qubits": qargs, "line": _line(lines, i)}, psi, n))

    return {
        "numQubits": int(n),
        "qubitLabels": _qubit_labels(bound),
        "numInstructions": len(data),
        "steps": steps,
        "truncated": truncated,
        "stoppedAt": stopped,
    }
