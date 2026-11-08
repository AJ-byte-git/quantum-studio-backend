"""
Quantum Circuit Extractor — Docker Edition
============================================

Executes user Python code (via ``sandbox``), discovers ``QuantumCircuit``
objects, and produces for each one:

1. **OpenQASM 2.0** text  — kept for reference / copy-paste (may be None for
   circuits using control-flow ops like if_test).
2. **Qiskit text draw** — ``qc.draw(output='text')``, always accurate, handles
   every circuit type including classical control flow.
3. **Metrics** — spec §3 / §12.3 (depth, T count, 2-qubit gates, …).
4. **Source lines** — ``lines``, the user-code line that produced each
   instruction (V2 spec §3; ``sandbox.instruction_lines``).

``app.py`` calls ``run_extraction()`` inside a job process forked from the
warm pool (``pool.py`` / ``job.py``). It can also be run standalone for
debugging, with the raw source on stdin and the JSON on stdout::

    echo "from qiskit import QuantumCircuit; qc = QuantumCircuit(2); qc.h(0); qc.cx(0,1)" | python circuit_extractor.py

Output Schema
-------------
::

    {
        "success": bool,
        "circuits": [
            {
                "name":            str,          # Python variable name
                "qasm":            str | null,   # OpenQASM 2.0 (null for control-flow circuits)
                "textDraw":        str | null,   # qc.draw(output='text')
                "num_qubits":      int,
                "num_gates":       int,          # excludes measure, barrier, reset, delay
                "framework":       "qiskit",
                "depth":           int,
                "tCount":          int,
                "twoQubitGates":   int,
                "numClbits":       int,
                "unusedQubits":    [int],
                "hasMeasurements": bool,
                "ops":             { name: count },
                "lines":           [ { "line": int, "callLines": [int] } | null ],
                                                 # parallel to qc.data; callLines = every
                                                 # <user_code> frame, innermost first
            },
            ...
        ],
        "error": str | null,
        "code":  str            # only on failure: EXECUTION_ERROR | NO_CIRCUITS | INTERNAL_ERROR
    }
"""

import json
import os
import sys

from qiskit.qasm2 import dumps as qasm2_dumps

from sandbox import (
    SandboxError, circuit_stats, find_circuits, instruction_lines, protect_stdout, run_user_code,
)


def _failure(code: str, message: str) -> dict:
    return {"success": False, "circuits": [], "error": message, "code": code}


def extract_circuits(code: str) -> dict:
    """Run *code*, then describe every ``QuantumCircuit`` it defines."""
    try:
        namespace = run_user_code(code, track_lines=True)
    except SandboxError as exc:
        return _failure(exc.code, exc.message)

    circuits = []
    for var_name, qc in find_circuits(namespace):
        # QASM export — fails for circuits with control-flow ops (if_test etc.)
        try:
            qasm_str = qasm2_dumps(qc)
        except Exception:
            qasm_str = None

        try:
            text_draw = str(qc.draw(output="text"))
        except Exception:
            text_draw = None

        # Skip only if we couldn't produce any output at all
        if qasm_str is None and text_draw is None:
            continue

        try:
            lines = instruction_lines(qc)
        except Exception:  # never fail an extraction over the line data
            lines = None
        stats = circuit_stats(qc)
        circuits.append({
            "name":            var_name,
            "qasm":            qasm_str,
            "textDraw":        text_draw,
            "num_qubits":      qc.num_qubits,
            "num_gates":       stats["gates"],
            "framework":       "qiskit",
            "depth":           stats["depth"],
            "tCount":          stats["tCount"],
            "twoQubitGates":   stats["twoQubitGates"],
            "numClbits":       stats["numClbits"],
            "unusedQubits":    stats["unusedQubits"],
            "hasMeasurements": stats["hasMeasurements"],
            "ops":             stats["ops"],
            "lines":           lines,
        })

    if not circuits:
        return _failure("NO_CIRCUITS", "No QuantumCircuit objects found in code.")

    return {"success": True, "circuits": circuits, "error": None}


def run_extraction(code: str) -> dict:
    """``extract_circuits()``, with a bug in the extractor itself reported as INTERNAL_ERROR."""
    try:
        return extract_circuits(code)
    except Exception as exc:  # a bug in the extractor, not in the user code
        return _failure("INTERNAL_ERROR", f"Extractor error: {type(exc).__name__}: {exc}")


# ─────────────────────────────────────────────────────────────────────────────
# Standalone entry point (debugging): raw source on stdin, JSON on stdout
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    source_code = sys.stdin.read()
    out = protect_stdout()
    result = run_extraction(source_code)
    out.write(json.dumps(result, indent=2))
    out.flush()
    # os._exit skips interpreter teardown, so threads or atexit hooks left
    # behind by user code cannot hang the process after the result is written.
    os._exit(0 if result["success"] else 1)
