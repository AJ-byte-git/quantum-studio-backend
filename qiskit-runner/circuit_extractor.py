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
5. **Drawing map** — ``drawingMap``, the characters of ``textDraw`` each
   instruction occupies (V2 spec §5; ``drawing_map.py``).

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
                "lines":           [ { "line": int, "callLines": [int],
                                       "bodyLines": [[<entry>|null]] } | null ],
                                                 # parallel to qc.data; callLines = every
                                                 # <user_code> frame, innermost first;
                                                 # bodyLines (control-flow ops only): one
                                                 # list per op.blocks, parallel to that
                                                 # block's data, entries shaped like these
                "drawingMap":      [ { "index": int,
                                       "spans": [ { "row", "colStart", "colEnd" } ] } ] | null
                                                 # 0-based rows/columns of textDraw,
                                                 # end-exclusive, in code points
                "creationLine":    int | null,   # line of `qc = QuantumCircuit(...)` (V2-F3)
                "diagnostics":     [ { "rule", "severity": "error"|"warning"|"info",
                                       "message", "line": int | null, "qubits": [int] } ]
                                                 # diagnostics.py (V2-F3)
                "parameters":      [ { "name": str } ]
                                                 # the free parameters in Qiskit's order
                                                 # (qc.parameters; ParameterVector elements as
                                                 # "θ[0]", "θ[1]", …), [] when none; at most
                                                 # MAX_PARAMETERS entries (V2-F4; binding.py)
            },
            ...
        ],
        "error": str | null,
        "code":  str,           # only on failure: EXECUTION_ERROR | NO_CIRCUITS | INTERNAL_ERROR
        "line":  int,           # only on a runtime EXECUTION_ERROR (not a syntax error)
        "rule":  str            # only for a compose/append width mistake: "compose-width"
    }
"""

import json
import os
import sys

from qiskit.qasm2 import dumps as qasm2_dumps

from binding import MAX_PARAMETER_NAMES, parameter_names
from diagnostics import run_diagnostics
from drawing_map import draw_with_map
from sandbox import (
    SandboxError, circuit_stats, creation_line, find_circuits, instruction_lines, protect_stdout,
    run_user_code,
)


def _failure(code: str, message: str, line: int | None = None, rule: str | None = None) -> dict:
    out = {"success": False, "circuits": [], "error": message, "code": code}
    if line is not None:      # a runtime error in the user's code (V2-F3); never for syntax errors
        out["line"] = line
    if rule is not None:      # which diagnostics rule the error is (V2-F3), e.g. "compose-width"
        out["rule"] = rule
    return out


def extract_circuits(code: str) -> dict:
    """Run *code*, then describe every ``QuantumCircuit`` it defines."""
    try:
        namespace = run_user_code(code, track_lines=True)
    except SandboxError as exc:
        return _failure(exc.code, exc.message, exc.line, exc.rule)

    circuits = []
    for var_name, qc in find_circuits(namespace):
        # QASM export — fails for circuits with control-flow ops (if_test etc.)
        try:
            qasm_str = qasm2_dumps(qc)
        except Exception:
            qasm_str = None

        # Same text as str(qc.draw(output="text")), plus where each instruction is in it.
        text_draw, drawing_map = draw_with_map(qc)

        # Skip only if we couldn't produce any output at all
        if qasm_str is None and text_draw is None:
            continue

        try:
            lines = instruction_lines(qc)
        except Exception:  # never fail an extraction over the line data
            lines = None
        stats = circuit_stats(qc)
        try:
            created = creation_line(qc)
        except Exception:
            created = None
        try:
            diagnostics = run_diagnostics(qc, stats, lines, created)
        except Exception:  # a bug in a rule must not fail the extraction
            diagnostics = []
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
            "drawingMap":      drawing_map,
            "creationLine":    created,
            "diagnostics":     diagnostics,
            "parameters":      [{"name": name} for name in parameter_names(qc)[:MAX_PARAMETER_NAMES]],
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
