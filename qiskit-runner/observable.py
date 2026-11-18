"""
observable — ⟨O⟩ and parameter sweeps (V2 spec §7, "F4")
========================================================

``circuit_analyzer.py`` runs ``op_observable`` for ``POST /observable`` and
``op_sweep`` for ``POST /sweep``. Both are **exact and ideal**: the circuit's
statevector (no shots, no noise) and ``SparsePauliOp``.

Observable syntax (the runner owns the rules; the webview mirrors them in
``frontend/media/observable-parser.js`` for instant feedback)
-----------------------------------------------------------
A sum of terms. A term is an optional **real** coefficient (``2``, ``-0.25``,
``1e-3``) followed by a Pauli string in one of two forms, chosen automatically
(one form per expression, no mixing):

- **Dense label (Qiskit order)**, e.g. ``ZZ``, ``0.5*XX + 0.5*ZI``. One label
  per term, as many letters as the circuit has qubits; the **rightmost letter
  is qubit 0** (so on 2 qubits ``ZI`` is Z on qubit 1 and ``IZ`` is Z on qubit 0).
- **Sparse per-qubit factors**, e.g. ``Z0 Z1``, ``0.5*X0 - 0.25*Z1 Y2``: factors
  ``<P><qubit index>`` separated by spaces or ``*``; qubits not named get I.
  A qubit may appear once per term.

``P`` is one of ``I X Y Z`` (capitals). Coefficients and the sign between terms
are real: ``1j``/``-1j*…`` is rejected. Limits: input ≤ ``MAX_CHARS`` (1,000)
characters, ≤ ``MAX_TERMS`` (64) terms. Every problem is a 400
``VALIDATION_ERROR`` with a precise message, e.g. *Label 'ZZZ' has 3 letters but
the circuit has 2 qubits.*

Circuit rules
-------------
- ≤ ``MAX_QUBITS`` (16) qubits, or the runner's statevector cap
  (``MAX_SV_QUBITS``) if that is lower.
- **Final measurements and trailing barriers are removed.** A measurement is
  final when no later instruction (other than a barrier or another final
  measurement) touches its qubit: the same rule as Qiskit's
  ``remove_final_measurements``. A measurement, reset or control-flow block that
  is *not* final → 422 ``VALIDATION_ERROR`` "Observable needs a circuit without
  mid-circuit measurement (line N)".
- Every parameter needs a value (``binding.py``); ``/sweep`` leaves the swept
  one free and binds it point by point.

Numbers: ⟨O⟩ is reported as a real number rounded to 6 decimals, plus ``imag``
only if |Im ⟨O⟩| > 1e-9 (it never is for real coefficients: Pauli sums with real
coefficients are Hermitian).
"""

import math
import re

from qiskit.circuit import ControlFlowOp

from binding import bind_parameters, parameter_names
from sandbox import SandboxError, instruction_lines

MAX_CHARS = 1000
MAX_TERMS = 64
MAX_QUBITS = 16
MIN_POINTS = 2
MAX_POINTS = 50
IMAG_THRESHOLD = 1e-9
PAULIS = "IXYZ"
UNPROCESSABLE = 422      # mid-circuit measurement: the circuit, not the request shape, is at fault

_NUMBER = re.compile(r"(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_DENSE = re.compile(r"[A-Za-z]+")
_SPARSE = re.compile(r"([A-Za-z])([0-9]+)")
_FLOW_NAMES = frozenset({"if_else", "for_loop", "while_loop", "switch_case", "box"})


def _invalid(message: str) -> SandboxError:
    return SandboxError("VALIDATION_ERROR", message)


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _r6(x: float) -> float:
    # "+ 0.0" turns -0.0 into 0.0 so JSON never shows "-0.0"
    return round(float(x), 6) + 0.0


# ─────────────────────────────────────────────────────────────────────────────
# Parsing
# ─────────────────────────────────────────────────────────────────────────────

def _tokens(text: str) -> list:
    """``[(kind, text, position)]`` with kind ``num`` | ``word`` | ``+`` | ``-`` | ``*``."""
    out = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch.isspace():
            i += 1
        elif ch in "+-*":
            out.append((ch, ch, i))
            i += 1
        elif (m := _NUMBER.match(text, i)):
            if text[m.end():m.end() + 1] in ("j", "J"):
                raise _invalid("Complex coefficients are not supported: use real numbers only "
                               f"(found '{text[i:m.end() + 1]}').")
            out.append(("num", m.group(), i))
            i = m.end()
        elif (m := _WORD.match(text, i)):
            out.append(("word", m.group(), i))
            i = m.end()
        else:
            raise _invalid(f"Unexpected character '{ch}' at position {i + 1}.")
    return out


def _parse_terms(text: str) -> list:
    """``[(coefficient, [word, …])]``: the grammar of the module doc, before any circuit-size checks."""
    tokens = _tokens(text)
    if not tokens:
        raise _invalid("Enter an observable, e.g. ZZ or Z0 Z1.")
    terms = []
    i = 0
    while i < len(tokens):
        sign = 1.0
        if tokens[i][0] in "+-":
            sign = -1.0 if tokens[i][0] == "-" else 1.0
            i += 1
        coefficient = 1.0
        if i < len(tokens) and tokens[i][0] == "num":
            coefficient = float(tokens[i][1])
            if not math.isfinite(coefficient):
                raise _invalid(f"Coefficient '{tokens[i][1]}' is too large.")
            i += 1
            if i < len(tokens) and tokens[i][0] == "*":
                i += 1
        words = []
        while i < len(tokens) and tokens[i][0] == "word":
            words.append(tokens[i][1])
            i += 1
            if i < len(tokens) and tokens[i][0] == "*":
                i += 1
                if i >= len(tokens) or tokens[i][0] != "word":
                    raise _invalid("A '*' must be followed by a Pauli factor (e.g. Z0) or a label.")
        if not words:
            if i < len(tokens):
                kind, value, pos = tokens[i]
                raise _invalid(f"Unexpected '{value}' at position {pos + 1}: a term needs a Pauli label or factors.")
            raise _invalid("The expression ends without a Pauli label or factor.")
        terms.append((sign * coefficient, words))
        if i < len(tokens) and tokens[i][0] not in "+-":
            kind, value, pos = tokens[i]
            raise _invalid(f"Unexpected '{value}' at position {pos + 1}: separate terms with + or -.")
    if len(terms) > MAX_TERMS:
        raise _invalid(f"Too many terms ({len(terms)}); the limit is {MAX_TERMS}.")
    return terms


def _dense_label(word: str, n: int) -> str:
    bad = next((c for c in word if c not in PAULIS), None)
    if bad is not None:
        raise _invalid(f"Unknown Pauli letter '{bad}' in label '{word}': use the capital letters I, X, Y or Z.")
    if len(word) != n:
        raise _invalid(f"Label '{word}' has {_plural(len(word), 'letter')} but the circuit has "
                       f"{_plural(n, 'qubit')}. Qiskit labels need one letter per qubit "
                       "(rightmost = qubit 0), or write per-qubit factors like Z0 Z1.")
    return word


def _sparse_label(words: list, n: int) -> str:
    chars = ["I"] * n
    seen = set()
    for word in words:
        m = _SPARSE.fullmatch(word)
        letter, index = m.group(1), int(m.group(2))
        if letter not in PAULIS:
            raise _invalid(f"Unknown Pauli letter '{letter}' in '{word}': use the capital letters I, X, Y or Z.")
        if index >= n:
            valid = "only qubit 0 exists" if n == 1 else f"valid indices are 0–{n - 1}"
            raise _invalid(f"Qubit index {index} in '{word}' is out of range: the circuit has "
                           f"{_plural(n, 'qubit')} ({valid}).")
        if index in seen:
            raise _invalid(f"Qubit {index} appears more than once in one term ('{' '.join(words)}'). "
                           "Use one factor per qubit, or split the term.")
        seen.add(index)
        chars[n - 1 - index] = letter   # Qiskit labels: the rightmost letter is qubit 0
    return "".join(chars)


def parse_observable(text, n: int):
    """
    ``(labels, coefficients, form)`` for the observable *text* on *n* qubits:
    Qiskit dense labels (rightmost = qubit 0), real coefficients, and
    ``"dense"`` | ``"sparse"``. Raises 400 ``VALIDATION_ERROR`` (see the module doc).
    """
    if not isinstance(text, str) or not text.strip():
        raise _invalid("Enter an observable, e.g. ZZ or Z0 Z1.")
    if len(text) > MAX_CHARS:
        raise _invalid(f"The observable is too long ({len(text):,} characters; the limit is {MAX_CHARS:,}).")
    terms = _parse_terms(text)

    # One form per expression: a lone word of letters only is dense, letter + digits is sparse.
    forms = set()
    for _, words in terms:
        for word in words:
            if _SPARSE.fullmatch(word):
                forms.add("sparse")
            elif _DENSE.fullmatch(word):
                forms.add("dense")
            else:
                raise _invalid(f"Cannot read '{word}'. Write a dense label like ZZ, or per-qubit factors like Z0 Z1.")
    if len(forms) > 1:
        raise _invalid("This mixes dense labels (like ZZ) with per-qubit factors (like Z0). Use one form.")
    form = forms.pop()

    labels = []
    coefficients = []
    for coefficient, words in terms:
        if form == "dense":
            if len(words) != 1:
                raise _invalid(f"Found several labels in one term ('{' '.join(words)}'): "
                               "separate terms with + or -.")
            labels.append(_dense_label(words[0], n))
        else:
            labels.append(_sparse_label(words, n))
        coefficients.append(coefficient)
    return labels, coefficients, form


# ─────────────────────────────────────────────────────────────────────────────
# Circuit preparation
# ─────────────────────────────────────────────────────────────────────────────

def _check_qubits(qc, limits: dict, what: str):
    cap = min(MAX_QUBITS, int(limits.get("maxSvQubits", MAX_QUBITS)))
    if qc.num_qubits > cap:
        raise SandboxError("LIMIT_EXCEEDED",
                           f"{what} is limited to {cap} qubits (circuit has {qc.num_qubits}).")
    if qc.num_qubits == 0:
        raise _invalid("The circuit has no qubits, so there is nothing to measure an observable on.")


def _flow_kind(op):
    name = op.name
    if name == "measure":
        return "measurement"
    if name == "reset":
        return "reset"
    if name in _FLOW_NAMES or isinstance(op, ControlFlowOp):
        return "control flow"
    return None


def _final_indices(qc) -> set:
    """
    Indices into ``qc.data`` of the final measurements and barriers (see the
    module doc), or 422 if the circuit measures, resets or branches before the end.
    Works on the *unbound* circuit: binding keeps the instruction order.
    """
    data = qc.data
    blocked = set()
    drop = set()
    for i in range(len(data) - 1, -1, -1):
        inst = data[i]
        if inst.operation.name in ("measure", "barrier") and not any(q in blocked for q in inst.qubits):
            drop.add(i)
        else:
            blocked.update(inst.qubits)
    for i, inst in enumerate(data):
        kind = _flow_kind(inst.operation) if i not in drop else None
        if kind is None:
            continue
        try:
            entry = instruction_lines(qc)[i]
            line = entry.get("line") if isinstance(entry, dict) else None
        except Exception:  # noqa: BLE001 — never fail over the line data
            line = None
        where = f" (line {line})" if line else ""
        raise SandboxError(
            "VALIDATION_ERROR",
            f"Observable needs a circuit without mid-circuit {kind}{where}.",
            line=None, status=UNPROCESSABLE,
        )
    return drop


def _without(qc, drop: set):
    """A copy of *qc* without the instructions at the indices in *drop* (or *qc* itself)."""
    if not drop:
        return qc
    out = qc.copy_empty_like()
    for i, inst in enumerate(qc.data):
        if i not in drop:
            out._append(inst)
    return out


def _operator(labels, coefficients):
    import numpy as np
    from qiskit.quantum_info import SparsePauliOp

    return SparsePauliOp(labels, coeffs=np.asarray(coefficients, dtype=complex))


def _expectation(circuit, operator) -> complex:
    from qiskit.quantum_info import Statevector

    return complex(Statevector(circuit).expectation_value(operator))


# ─────────────────────────────────────────────────────────────────────────────
# Operations
# ─────────────────────────────────────────────────────────────────────────────

def op_observable(qc, params: dict, limits: dict) -> dict:
    """``/observable``: ⟨O⟩ of the (parameter-bound, final-measurement-free) circuit."""
    _check_qubits(qc, limits, "Observable")
    labels, coefficients, _form = parse_observable(params.get("observable"), qc.num_qubits)
    drop = _final_indices(qc)
    bound = bind_parameters(qc, params.get("parameterValues"))
    value = _expectation(_without(bound, drop), _operator(labels, coefficients))

    out = {"expectation": _r6(value.real), "numQubits": int(qc.num_qubits), "terms": len(labels)}
    if abs(value.imag) > IMAG_THRESHOLD:
        out["imag"] = _r6(value.imag)
    return out


def sweep_values(start: float, stop: float, points: int) -> list:
    """*points* evenly spaced values from *start* to *stop*, both included exactly."""
    step = (stop - start) / (points - 1)
    values = [start + i * step for i in range(points)]
    values[-1] = stop
    return values


def op_sweep(qc, params: dict, limits: dict) -> dict:
    """
    ``/sweep``: ⟨O⟩ at *points* values of one parameter (the others bound from
    ``parameterValues``). The observable and the stripped, partly bound circuit
    are built once; each point only binds one number and evolves the statevector
    (no transpile).
    """
    start, stop, points = params["start"], params["stop"], params["points"]
    if not MIN_POINTS <= points <= MAX_POINTS or start == stop:   # app.py checks first; a guard
        raise _invalid(f"A sweep needs {MIN_POINTS}–{MAX_POINTS} points and start ≠ stop.")
    _check_qubits(qc, limits, "Sweep")
    name = params["parameter"]
    names = parameter_names(qc)
    if name not in names:
        shown = ", ".join(names[:10]) + (f" and {len(names) - 10} more" if len(names) > 10 else "")
        raise _invalid(f"This circuit has no parameter named '{name}'."
                       + (f" Its parameters: {shown}." if names else " It has no parameters."))

    labels, coefficients, _form = parse_observable(params.get("observable"), qc.num_qubits)
    drop = _final_indices(qc)
    partial = bind_parameters(qc, params.get("parameterValues"), keep=[name])
    run = _without(partial, drop)
    operator = _operator(labels, coefficients)
    swept = next(p for p in run.parameters if p.name == name)

    out = []
    for value in sweep_values(float(start), float(stop), int(points)):
        bound = run.assign_parameters({swept: value}, inplace=False)
        out.append({"value": value, "expectation": _r6(_expectation(bound, operator).real)})
    return {"parameter": name, "points": out, "numQubits": int(qc.num_qubits), "terms": len(labels)}
