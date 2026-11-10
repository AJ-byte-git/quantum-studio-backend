"""
Tests for diagnostics.py, bodyLines and the runtime-error line (V2-F3).

Run inside the runner image (or any environment with the runner's requirements)::

    docker run --rm -v "$PWD/qiskit-runner":/runner:ro --entrypoint python \
        quantum-studio-backend-qiskit-runner /runner/test_diagnostics.py

Every rule has cases in ``CASES``: ``(rule id, label, source, expected)``, where
*expected* lists the ``(circuit name, line, qubits)`` the rule must report and
an empty list means "must not trigger". The last check makes sure every
registered rule has at least one case of each kind, so a new rule cannot be
added without tests.
"""

import json
import sys
from textwrap import dedent

sys.path.insert(0, __file__.rsplit("/", 1)[0] or ".")

from circuit_extractor import extract_circuits   # noqa: E402
from diagnostics import RULES                    # noqa: E402

HEAD = "from qiskit import QuantumCircuit, QuantumRegister, ClassicalRegister\n"


def src(body: str) -> str:
    """HEAD is line 1; *body* starts at line 2."""
    return HEAD + dedent(body).lstrip("\n")


CASES = [
    # ── gate-after-measure ──────────────────────────────────────────────────
    ("gate-after-measure", "gate after measure", src("""
        qc = QuantumCircuit(2, 2)
        qc.h(0)
        qc.measure(0, 0)
        qc.x(0)
        qc.measure(1, 1)
        """), [("qc", 5, [0])]),
    ("gate-after-measure", "measure, reset, gate: fine", src("""
        qc = QuantumCircuit(1, 2)
        qc.h(0)
        qc.measure(0, 0)
        qc.reset(0)
        qc.h(0)
        qc.measure(0, 1)
        """), []),
    ("gate-after-measure", "final measure_all", src("""
        qc = QuantumCircuit(2)
        qc.h(0)
        qc.cx(0, 1)
        qc.measure_all()
        """), []),
    ("gate-after-measure", "feed-forward reset is fine", src("""
        qc = QuantumCircuit(1, 1)
        qc.h(0)
        qc.measure(0, 0)
        with qc.if_test((qc.clbits[0], 1)):
            qc.x(0)
        qc.h(0)
        """), []),
    ("gate-after-measure", "feed-forward on another qubit is fine (teleport)", src("""
        qc = QuantumCircuit(3, 2)
        qc.h(0)
        qc.measure([0, 1], [0, 1])
        with qc.if_test((qc.clbits[1], 1)):
            qc.x(2)
        with qc.if_test((qc.clbits[0], 1)):
            qc.z(2)
        """), []),
    ("gate-after-measure", "python for loop", src("""
        qc = QuantumCircuit(1, 1)
        qc.measure(0, 0)
        for i in range(2):
            qc.h(0)
        """), [("qc", 5, [0])]),
    ("gate-after-measure", "helper function", src("""
        def finish(c):
            c.h(0)
        qc = QuantumCircuit(2, 1)
        qc.measure(0, 0)
        finish(qc)
        """), [("qc", 3, [0])]),
    ("gate-after-measure", "for_loop body: second iteration", src("""
        qc = QuantumCircuit(1, 1)
        with qc.for_loop(range(2)):
            qc.h(0)
            qc.measure(0, 0)
        """), [("qc", 4, [0])]),
    ("gate-after-measure", "for_loop with one iteration", src("""
        qc = QuantumCircuit(1, 1)
        with qc.for_loop(range(1)):
            qc.h(0)
            qc.measure(0, 0)
        """), []),
    ("gate-after-measure", "nested if_test body", src("""
        qc = QuantumCircuit(1, 2)
        qc.measure(0, 0)
        with qc.if_test((qc.clbits[1], 1)):
            with qc.if_test((qc.clbits[1], 1)):
                qc.x(0)
        """), [("qc", 6, [0])]),
    ("gate-after-measure", "measured in only one branch: not certain", src("""
        qc = QuantumCircuit(1, 2)
        with qc.if_test((qc.clbits[1], 1)):
            qc.measure(0, 0)
        qc.h(0)
        """), []),
    ("gate-after-measure", "two circuits in one file", src("""
        a = QuantumCircuit(1, 1)
        a.measure(0, 0)
        a.h(0)
        b = QuantumCircuit(1, 1)
        b.h(0)
        b.measure(0, 0)
        """), [("a", 4, [0])]),
    ("gate-after-measure", "QFT appended over a measured qubit", src("""
        from qiskit.circuit.library import QFT
        qc = QuantumCircuit(3, 1)
        qc.measure(0, 0)
        qc.append(QFT(2), [1, 2])
        qc.append(QFT(2), [0, 1])
        """), [("qc", 6, [0])]),
    ("gate-after-measure", "register name in the message", src("""
        data = QuantumRegister(2, "data")
        qc = QuantumCircuit(data, ClassicalRegister(2, "out"))
        qc.measure(1, 0)
        qc.x(1)
        """), [("qc", 5, [1])]),

    # ── clbit-overwritten ───────────────────────────────────────────────────
    ("clbit-overwritten", "second measure into the same bit", src("""
        qc = QuantumCircuit(2, 1)
        qc.measure(0, 0)
        qc.measure(1, 0)
        """), [("qc", 4, [1])]),
    ("clbit-overwritten", "measure, if_test read, measure again", src("""
        qc = QuantumCircuit(2, 1)
        qc.measure(0, 0)
        with qc.if_test((qc.clbits[0], 1)):
            qc.x(1)
        qc.measure(1, 0)
        """), []),
    ("clbit-overwritten", "different bits", src("""
        qc = QuantumCircuit(2, 2)
        qc.measure(0, 0)
        qc.measure(1, 1)
        qc.measure_all()
        """), []),
    ("clbit-overwritten", "for_loop writes the same bit every iteration", src("""
        qc = QuantumCircuit(1, 1)
        with qc.for_loop(range(2)):
            qc.h(0)
            qc.measure(0, 0)
        """), [("qc", 5, [0])]),
    ("clbit-overwritten", "repeat-until-success while_loop", src("""
        qc = QuantumCircuit(1, 1)
        qc.h(0)
        qc.measure(0, 0)
        with qc.while_loop((qc.clbits[0], 1)):
            qc.h(0)
            qc.measure(0, 0)
        """), []),
    ("clbit-overwritten", "overwritten in a branch", src("""
        qc = QuantumCircuit(2, 2)
        qc.measure(0, 0)
        with qc.if_test((qc.clbits[1], 1)):
            qc.measure(1, 0)
        """), [("qc", 5, [1])]),

    # ── measure-untouched ───────────────────────────────────────────────────
    ("measure-untouched", "measured but never touched", src("""
        qc = QuantumCircuit(2, 2)
        qc.h(0)
        qc.measure([0, 1], [0, 1])
        """), [("qc", 4, [1])]),
    ("measure-untouched", "all measured qubits are used", src("""
        qc = QuantumCircuit(2, 2)
        qc.h(0)
        qc.cx(0, 1)
        qc.measure([0, 1], [0, 1])
        """), []),
    ("measure-untouched", "touched only inside a block", src("""
        qc = QuantumCircuit(2, 2)
        qc.h(0)
        qc.measure(0, 0)
        with qc.if_test((qc.clbits[0], 1)):
            qc.x(1)
        qc.measure(1, 1)
        """), []),
    ("measure-untouched", "touched by a library circuit", src("""
        from qiskit.circuit.library import QFT
        qc = QuantumCircuit(2, 2)
        qc.append(QFT(2), [0, 1])
        qc.measure([0, 1], [0, 1])
        """), []),

    # ── unused-qubit ────────────────────────────────────────────────────────
    ("unused-qubit", "unused qubit sits on the creation line", src("""
        qc = QuantumCircuit(3)
        qc.h(0)
        qc.cx(0, 1)
        """), [("qc", 2, [2])]),
    ("unused-qubit", "a barrier does not use a qubit", src("""
        qc = QuantumCircuit(2)
        qc.h(0)
        qc.barrier()
        """), [("qc", 2, [1])]),
    ("unused-qubit", "every qubit used", src("""
        qc = QuantumCircuit(2)
        qc.h(0)
        qc.cx(0, 1)
        """), []),
    ("unused-qubit", "circuit made in a helper", src("""
        def make():
            return QuantumCircuit(2)
        qc = make()
        qc.h(0)
        """), [("qc", 3, [1])]),
    ("unused-qubit", "library circuit: the QFT line", src("""
        from qiskit.circuit.library import QFT
        q = QFT(4)
        """), []),

    # ── depth ───────────────────────────────────────────────────────────────
    ("depth", "depth above 50", src("""
        qc = QuantumCircuit(1)
        for i in range(60):
            qc.h(0)
        """), [("qc", 2, [])]),
    ("depth", "depth of exactly 50", src("""
        qc = QuantumCircuit(1)
        for i in range(50):
            qc.h(0)
        """), []),

    # ── double-measure ──────────────────────────────────────────────────────
    ("double-measure", "same qubit twice into different bits", src("""
        qc = QuantumCircuit(1, 2)
        qc.h(0)
        qc.measure(0, 0)
        qc.measure(0, 1)
        """), [("qc", 5, [0])]),
    ("double-measure", "a gate in between", src("""
        qc = QuantumCircuit(1, 2)
        qc.measure(0, 0)
        qc.x(0)
        qc.measure(0, 1)
        """), []),
    ("double-measure", "same bit: left to clbit-overwritten", src("""
        qc = QuantumCircuit(1, 1)
        qc.measure(0, 0)
        qc.measure(0, 0)
        """), []),

    # ── measure-all-extra-register ──────────────────────────────────────────
    ("measure-all-extra-register", "measure_all next to existing bits", src("""
        qc = QuantumCircuit(2, 2)
        qc.h(0)
        qc.measure_all()
        """), [("qc", 4, [0])]),
    ("measure-all-extra-register", "measure_all on a circuit without bits", src("""
        qc = QuantumCircuit(2)
        qc.h(0)
        qc.measure_all()
        """), []),

    # ── condition-without-measure ───────────────────────────────────────────
    ("condition-without-measure", "condition on a bit nobody measured", src("""
        qc = QuantumCircuit(2, 1)
        with qc.if_test((qc.clbits[0], 1)):
            qc.x(1)
        """), [("qc", 3, [])]),
    ("condition-without-measure", "measured first", src("""
        qc = QuantumCircuit(2, 1)
        qc.measure(0, 0)
        with qc.if_test((qc.clbits[0], 1)):
            qc.x(1)
        """), []),
    ("condition-without-measure", "repeat-until-success: the loop body measures the bit", src("""
        qc = QuantumCircuit(1, 1)
        with qc.while_loop((qc.clbits[0], 0)):
            qc.h(0)
            qc.measure(0, 0)
        """), []),
    ("condition-without-measure", "while loop on a bit the body never measures", src("""
        qc = QuantumCircuit(2, 1)
        with qc.while_loop((qc.clbits[0], 0)):
            qc.h(0)
        """), [("qc", 3, [])]),
]

# bodyLines: (label, source, expected `lines` of the circuit named "qc")
FLOW_SRC = src("""
    qc = QuantumCircuit(3, 3)
    qc.h(0)
    qc.measure(0, 0)
    with qc.if_test((qc.clbits[0], 1)) as else_:
        qc.x(1)
        with qc.if_test((qc.clbits[1], 1)):
            qc.z(2)
    with else_:
        qc.y(1)
    with qc.for_loop(range(3)):
        qc.h(0)
        qc.cx(0, 1)
    body = QuantumCircuit(1)
    body.x(0)
    qc.while_loop((qc.clbits[2], 0), body, [2], [])
    """)


def L(line, bodies=None):
    out = {"line": line, "callLines": [line]}
    if bodies is not None:
        out["bodyLines"] = bodies
    return out


FLOW_EXPECTED = [
    L(3), L(4),
    L(5, [[L(6), L(7, [[L(8)]])], [L(10)]]),
    L(11, [[L(12), L(13)]]),
    L(16, [[L(15)]]),
]

failures = []


def check(label, ok, detail=""):
    print(("PASS  " if ok else "FAIL  ") + label + ("" if ok else f"\n      {detail}"))
    if not ok:
        failures.append(label)


def circuits_of(source):
    result = extract_circuits(source)
    if not result["success"]:
        return None, result
    return {c["name"]: c for c in result["circuits"]}, result


def run_cases():
    seen = {}
    for rule, label, source, expected in CASES:
        seen.setdefault(rule, [0, 0])[0 if expected else 1] += 1
        circuits, result = circuits_of(source)
        if circuits is None:
            check(f"{rule}: {label}", False, f"extraction failed: {result}")
            continue
        actual = sorted(
            (name, d["line"], d["qubits"])
            for name, c in circuits.items() for d in c["diagnostics"] if d["rule"] == rule
        )
        check(f"{rule}: {label}", actual == sorted(expected), f"expected {expected}, got {actual}")
    ids = [r[0] for r in RULES]
    for rule_id in ids:
        if rule_id in seen and seen[rule_id][0] and seen[rule_id][1]:
            continue
        check(f"every rule has a trigger and a clean case: {rule_id}", False, f"cases (trigger, clean): {seen.get(rule_id)}")
    check("every registered rule has both kinds of case", not any(
        rule_id not in seen or not (seen[rule_id][0] and seen[rule_id][1]) for rule_id in ids))


def run_messages():
    def messages(source, rule):
        circuits, _ = circuits_of(source)
        return [d["message"] for c in circuits.values() for d in c["diagnostics"] if d["rule"] == rule]

    check("message: gate-after-measure", messages(CASES[0][2], "gate-after-measure") == ["q0 is used after measurement"])
    check("message: custom register names", messages(CASES[13][2], "gate-after-measure") == ["data[1] is used after measurement"])
    check("message: unused-qubit (one)", messages(src("qc = QuantumCircuit(2)\nqc.h(0)\n"), "unused-qubit") == ["Qubit 1 unused"])
    check("message: unused-qubit (several)", messages(src("qc = QuantumCircuit(4)\nqc.h(0)\n"), "unused-qubit") == ["Qubits 1, 2, 3 unused"])
    check("message: depth", messages(CASES[[c[1] for c in CASES].index("depth above 50")][2], "depth") == ["Depth 60 — may be slow to simulate"])
    check("message: clbit-overwritten", messages(src("qc = QuantumCircuit(2, 1)\nqc.measure(0, 0)\nqc.measure(1, 0)\n"), "clbit-overwritten") == ["c0 is overwritten before it is read"])


def run_lines():
    circuits, result = circuits_of(FLOW_SRC)
    actual = circuits["qc"]["lines"]
    check("bodyLines: if/else + nested if + for_loop + user-built while body", actual == FLOW_EXPECTED,
          f"expected {json.dumps(FLOW_EXPECTED)}\n      got      {json.dumps(actual)}")
    check("creationLine", circuits["qc"]["creationLine"] == 2 and circuits["body"]["creationLine"] == 14)
    # a body line is also where a diagnostic inside the block points
    diag = [d for d in circuits["qc"]["diagnostics"] if d["rule"] == "gate-after-measure"]
    check("diagnostic inside a for_loop points to the body line", [(d["line"], d["qubits"]) for d in diag] == [(12, [0])], str(diag))
    # lines inside a block built by compose, and a long block must not break tracking
    many = src("qc = QuantumCircuit(2)\n" + "with qc.for_loop(range(2)):\n" + "".join("    qc.h(0)\n" for _ in range(80)) + "qc.cx(0, 1)\n")
    circuits, _ = circuits_of(many)
    lines = circuits["qc"]["lines"]
    check("80-instruction block does not break the record",
          lines[0]["line"] == 3 and len(lines[0]["bodyLines"][0]) == 80 and lines[0]["bodyLines"][0][79]["line"] == 83 and lines[1]["line"] == 84,
          json.dumps(lines)[:300])


LOOP_SRC = src("""
    qc = QuantumCircuit(2, 2)
    with qc.for_loop(range(3)):
        qc.h(0)
        with qc.if_test((qc.clbits[0], 1)) as else_:
            qc.break_loop()
        with else_:
            qc.x(1)
    with qc.while_loop((qc.clbits[1], 0)):
        qc.h(0)
        qc.measure(0, 1)
        with qc.if_test((qc.clbits[1], 1)):
            qc.continue_loop()
        qc.x(1)
    qc.measure(0, 0)
    with qc.switch(qc.clbits[0]) as case:
        with case(0):
            qc.x(1)
        with case(1):
            qc.y(1)
    with qc.box():
        qc.h(0)
        qc.cx(0, 1)
    sub = QuantumCircuit(1)
    sub.h(0)
    with qc.if_test((qc.clbits[0], 1)):
        qc.compose(sub, [1], inplace=True)
        qc.z(0)
    """)


def run_loops():
    circuits, _ = circuits_of(LOOP_SRC)
    lines = circuits["qc"]["lines"]
    expected = [
        L(3, [[L(4), L(5, [[L(6)], [L(8)]])]]),
        L(9, [[L(10), L(11), L(12, [[L(13)]]), L(14)]]),
        L(15),
        L(16, [[L(18)], [L(20)]]),
        L(21, [[L(22), L(23)]]),
        L(26, [[L(27), L(28)]]),
    ]
    check("bodyLines: placeholders in loops (else/break/continue), switch, box, compose in a block",
          lines == expected, f"expected {json.dumps(expected)}\n      got      {json.dumps(lines)}")


def run_errors():
    def run(source):
        return extract_circuits(source)

    r = run(src("qc = QuantumCircuit(2)\nother = QuantumCircuit(3)\nqc.compose(other, inplace=True)\n"))
    check("compose width: friendly message + line",
          r["code"] == "EXECUTION_ERROR" and r["error"] == "Can't compose a 3-qubit circuit onto 2 qubits (line 4)" and r["line"] == 4, str(r))
    check("compose width: rule compose-width", r.get("rule") == "compose-width", str(r))
    r = run(src("qc = QuantumCircuit(2)\nqc.append(QuantumCircuit(3).to_gate(), [0, 1])\n"))
    check("append width: friendly message + line + rule", r["error"] == "Can't append a 3-qubit instruction to 2 qubits (line 3)" and r["line"] == 3 and r.get("rule") == "compose-width", str(r))
    r = run(src("qc = QuantumCircuit(2)\nx = 1 / 0\n"))
    check("runtime error: line, no rule", r["error"] == "ZeroDivisionError: division by zero (line 3)" and r["line"] == 3 and "rule" not in r, str(r))
    r = run("qc = QuantumCircuit(2\n")
    check("syntax error: no line or rule field", r["code"] == "EXECUTION_ERROR" and r["error"].startswith("SyntaxError") and "line" not in r and "rule" not in r, str(r))
    r = run("x = 1\n")
    check("no circuits: no line field", r["code"] == "NO_CIRCUITS" and "line" not in r, str(r))


if __name__ == "__main__":
    run_cases()
    run_messages()
    run_lines()
    run_loops()
    run_errors()
    print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
    sys.exit(1 if failures else 0)
