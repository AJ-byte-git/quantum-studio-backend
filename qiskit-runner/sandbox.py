"""
sandbox — shared helpers for the qiskit-runner subprocess scripts
==================================================================

Used by ``circuit_extractor.py`` (``/extract``) and ``circuit_analyzer.py``
(``/simulate``, ``/statevector``, ``/noise``, ``/optimize``). Both run in a
short-lived job process forked from the warm pool (``pool.py`` / ``job.py``),
or as standalone scripts for debugging; nothing here is imported by the Flask
process itself.

Responsibilities
----------------
- ``isolate_stdio()``   in a job process: point fd 0/1 at /dev/null and fd 2
  at the parent's pipe, so user output (Python *and* C level) reaches nothing.
- ``protect_stdout()``  standalone scripts: keep user ``print()`` output out
  of the JSON channel on stdout.
- ``run_user_code()``   execute the user's source in a fresh namespace and turn
  every failure into a ``SandboxError`` with a machine-readable code.
- ``find_circuits()`` / ``get_circuit()``  locate ``QuantumCircuit`` variables.
- ``circuit_stats()``   the metric definitions from spec §3 / §12.3.
"""

import io
import os
import sys
import traceback
from contextlib import redirect_stderr, redirect_stdout

from qiskit import QuantumCircuit
from qiskit.circuit import ControlFlowOp

USER_FILENAME = "<user_code>"

# Operations that are not counted as "gates" (spec §3, Monitor "Gates")
NON_GATE_OPS = {"measure", "barrier", "reset", "delay"}


class SandboxError(Exception):
    """A failure with an error code from spec §12.2."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# ─────────────────────────────────────────────────────────────────────────────
# Output channel
# ─────────────────────────────────────────────────────────────────────────────

def isolate_stdio(stderr_fd: int):
    """
    fd-level output protection for a job process (``job.py``).

    The JSON result travels through its own pipe, so fd 1 has no reader:
    point fd 0 and fd 1 at /dev/null, so nothing the user code does, including
    writes from C extensions or ``os.write(1, …)``, reaches anything. fd 2
    becomes *stderr_fd*, the parent's pipe, so crashes still reach ``app.py``
    for diagnostics (as with the V1 subprocess) instead of the container log.
    """
    sys.stdout.flush()
    sys.stderr.flush()
    devnull = os.open(os.devnull, os.O_RDWR)
    os.dup2(devnull, 0)
    os.dup2(devnull, 1)
    os.close(devnull)
    os.dup2(stderr_fd, 2)


def protect_stdout():
    """
    Reserve the process's real stdout for the JSON result.

    Duplicates fd 1 to a private descriptor, then points fd 1 at /dev/null so
    nothing the user code does, including writes from C extensions or
    ``os.write(1, …)``, can corrupt the JSON. fd 2 is left alone so crashes of
    the script itself still reach ``app.py`` for diagnostics. Returns a text
    file object for the JSON result.
    """
    sys.stdout.flush()
    json_fd = os.dup(1)
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, 1)
    os.close(devnull)
    return os.fdopen(json_fd, "w", encoding="utf-8")


# ─────────────────────────────────────────────────────────────────────────────
# Code execution
# ─────────────────────────────────────────────────────────────────────────────

def _user_lineno(exc: BaseException):
    """Line number of the last traceback frame that belongs to the user code."""
    lineno = None
    for frame, line in traceback.walk_tb(exc.__traceback__):
        if frame.f_code.co_filename == USER_FILENAME:
            lineno = line
    return lineno


def run_user_code(code: str) -> dict:
    """
    Execute *code* in a fresh namespace and return that namespace.

    Python-level stdout/stderr are discarded (writing them to a buffer would
    let a print loop exhaust memory). Raises ``SandboxError("EXECUTION_ERROR")``
    for syntax errors, exceptions and ``exit()``.
    """
    try:
        compiled = compile(code, USER_FILENAME, "exec")
    except SyntaxError as exc:
        where = f" (line {exc.lineno})" if exc.lineno else ""
        raise SandboxError("EXECUTION_ERROR", f"SyntaxError: {exc.msg}{where}") from None
    except ValueError as exc:  # e.g. source contains null bytes
        raise SandboxError("EXECUTION_ERROR", f"ValueError: {exc}") from None

    namespace: dict = {}
    sink = open(os.devnull, "w", encoding="utf-8")
    try:
        with redirect_stdout(sink), redirect_stderr(sink):
            exec(compiled, namespace)  # noqa: S102 — isolation is the subprocess + container
    except SystemExit:
        raise SandboxError("EXECUTION_ERROR", "Code called exit()") from None
    except BaseException as exc:  # noqa: BLE001 — KeyboardInterrupt etc. are user errors too
        lineno = _user_lineno(exc)
        where = f" (line {lineno})" if lineno is not None else ""
        raise SandboxError("EXECUTION_ERROR", f"{type(exc).__name__}: {exc}{where}") from None
    finally:
        sink.close()
    return namespace


# ─────────────────────────────────────────────────────────────────────────────
# Circuit lookup
# ─────────────────────────────────────────────────────────────────────────────

def find_circuits(ns: dict) -> list:
    """``(name, circuit)`` pairs in definition order; names starting with ``_`` are skipped."""
    return [
        (name, value)
        for name, value in ns.items()
        if not name.startswith("_") and isinstance(value, QuantumCircuit)
    ]


def get_circuit(ns: dict, name: str) -> QuantumCircuit:
    value = ns.get(name)
    if not isinstance(value, QuantumCircuit):
        raise SandboxError(
            "CIRCUIT_NOT_FOUND",
            f"Circuit '{name}' not found. The code ran, but '{name}' is not a QuantumCircuit.",
        )
    return value


# ─────────────────────────────────────────────────────────────────────────────
# Metrics
# ─────────────────────────────────────────────────────────────────────────────

def contains_op(qc: QuantumCircuit, names) -> bool:
    """True if any instruction (including inside control-flow blocks) is named in *names*."""
    for inst in qc.data:
        op = inst.operation
        if op.name in names:
            return True
        if isinstance(op, ControlFlowOp):
            if any(contains_op(block, names) for block in op.blocks):
                return True
    return False


def has_control_flow(qc: QuantumCircuit) -> bool:
    return any(isinstance(inst.operation, ControlFlowOp) for inst in qc.data)


def gate_count(qc: QuantumCircuit) -> int:
    return sum(1 for inst in qc.data if inst.operation.name not in NON_GATE_OPS)


def two_qubit_count(qc: QuantumCircuit) -> int:
    return sum(
        1 for inst in qc.data
        if len(inst.qubits) == 2 and inst.operation.name != "barrier"
    )


def ops_dict(qc: QuantumCircuit) -> dict:
    return {str(k): int(v) for k, v in qc.count_ops().items()}


def circuit_stats(qc: QuantumCircuit) -> dict:
    """Metric definitions exactly as spec §3 / §12.3."""
    ops = ops_dict(qc)

    used = set()
    for inst in qc.data:
        if inst.operation.name == "barrier":
            continue
        for q in inst.qubits:
            used.add(qc.find_bit(q).index)

    return {
        "depth": int(qc.depth()),
        "gates": gate_count(qc),
        "tCount": ops.get("t", 0) + ops.get("tdg", 0),
        "twoQubitGates": two_qubit_count(qc),
        "ops": ops,
        "unusedQubits": [i for i in range(qc.num_qubits) if i not in used],
        "hasMeasurements": contains_op(qc, {"measure"}),
        "numClbits": int(qc.num_clbits),
    }
