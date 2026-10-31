"""
Quantum Circuit Extractor — Docker Edition
============================================

Executes user Python code, discovers ``QuantumCircuit`` objects, and produces:

1. **OpenQASM 2.0** text  — kept for reference / copy-paste (may be None for
   circuits using control-flow ops like if_test).
2. **Qiskit text draw** — ``qc.draw(output='text')``, always accurate, handles
   every circuit type including classical control flow.

This script is imported by ``app.py`` (Flask endpoint).  It can also be run
standalone via stdin for debugging::

    echo "from qiskit import QuantumCircuit; qc = QuantumCircuit(2); qc.h(0); qc.cx(0,1)" | python circuit_extractor.py

Output Schema
-------------
::

    {
        "success": bool,
        "circuits": [
            {
                "name":       str,          # Python variable name
                "qasm":       str | null,   # OpenQASM 2.0 source (null for control-flow circuits)
                "textDraw":   str | null,   # qc.draw(output='text') — always accurate
                "num_qubits": int,
                "num_gates":  int,          # excludes measure & barrier
                "framework":  "qiskit"
            },
            ...
        ],
        "error": str | null
    }
"""

import sys
import json
from io import StringIO
from contextlib import redirect_stdout, redirect_stderr

from qiskit import QuantumCircuit
from qiskit.qasm2 import dumps as qasm2_dumps


# ─────────────────────────────────────────────────────────────────────────────
# Full extraction pipeline
# ─────────────────────────────────────────────────────────────────────────────

def extract_circuits(code: str) -> dict:
    """
    Execute *code* in an isolated namespace, find all ``QuantumCircuit``
    objects, and return QASM text + Qiskit text draw for each.
    """
    # ── Execute user code ───────────────────────────────────────────────────
    namespace: dict = {}
    stdout_buf = StringIO()
    stderr_buf = StringIO()

    try:
        with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
            exec(code, namespace)  # noqa: S102
    except Exception as exc:
        return {
            "success": False,
            "circuits": [],
            "error": f"Execution error: {type(exc).__name__}: {exc}",
        }

    # ── Scan for QuantumCircuit objects ──────────────────────────────────────
    circuits = []
    for var_name, var_value in namespace.items():
        if var_name.startswith("_"):
            continue
        if not isinstance(var_value, QuantumCircuit):
            continue

        # QASM export — may fail for circuits with control-flow ops (if_test etc.)
        try:
            qasm_str = qasm2_dumps(var_value)
        except Exception:
            qasm_str = None

        # Text draw — always works, handles every circuit type including
        # control-flow ops (if_test, for_loop, switch) that QASM 2.0 cannot encode.
        try:
            text_draw = str(var_value.draw(output="text"))
        except Exception:
            text_draw = None

        # Skip only if we couldn't produce any output at all
        if qasm_str is None and text_draw is None:
            continue

        gate_count = sum(
            1
            for inst in var_value.data
            if inst.operation.name not in ("measure", "barrier", "reset")
        )

        circuits.append({
            "name":       var_name,
            "qasm":       qasm_str,
            "textDraw":   text_draw,
            "num_qubits": var_value.num_qubits,
            "num_gates":  gate_count,
            "framework":  "qiskit",
        })

    if not circuits:
        return {
            "success": False,
            "circuits": [],
            "error": "No QuantumCircuit objects found in code.",
        }

    return {"success": True, "circuits": circuits, "error": None}


# ─────────────────────────────────────────────────────────────────────────────
# Standalone entry point (for debugging)
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    source_code = sys.stdin.read()
    result = extract_circuits(source_code)
    print(json.dumps(result, indent=2))
    sys.exit(0 if result["success"] else 1)
