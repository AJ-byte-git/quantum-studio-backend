"""
Tests for ``equivalence.py``: ``/equivalence`` and the Optimize self-check (V2-F6).

Run inside the runner image (or any environment with the runner's requirements)::

    docker run --rm -v "$PWD/qiskit-runner":/runner:ro --entrypoint python \
        quantum-studio-backend-qiskit-runner /runner/test_equivalence.py

Covers: equivalent and different pairs, global phase, different qubit counts,
stripped measurements/barriers/final resets, the mid-circuit error with its
line, parameters bound in both circuits, the qubit and work limits, the
self-check on Optimize levels 0–3 for random circuits, **layout handling on
routed circuits (the layout-aware result equals ``Operator.from_circuit`` and
proves the original; the naive ``Operator(transpiled)`` does not)**, padding
for a device bigger than the program, the cost estimate, and the HTTP layer.
"""

import math
import random
import sys
from textwrap import dedent

sys.path.insert(0, __file__.rsplit("/", 1)[0] or ".")

import numpy as np                                            # noqa: E402
from qiskit import QuantumCircuit, transpile                  # noqa: E402
from qiskit.circuit.random import random_circuit              # noqa: E402
from qiskit.quantum_info import Operator, process_fidelity    # noqa: E402
from qiskit.transpiler import CouplingMap                     # noqa: E402

import circuit_analyzer as ca                                 # noqa: E402
import equivalence as eq                                      # noqa: E402
from circuit_analyzer import run_analysis                     # noqa: E402
from sandbox import SandboxError                              # noqa: E402

HEAD = "from qiskit import QuantumCircuit\nfrom qiskit.circuit import Parameter\nimport math\n"
BASIS = ["rz", "sx", "x", "cx"]

failures = []


def check(label, ok, detail=""):
    print(("PASS  " if ok else "FAIL  ") + label + ("" if ok else f"\n      {detail}"))
    if not ok:
        failures.append(label)


def src(body: str) -> str:
    """HEAD is lines 1–3; *body* starts at line 4."""
    return HEAD + dedent(body).lstrip("\n")


def compare(code, a="a", b="b", **params):
    return run_analysis({"op": "equivalence", "code": code, "circuitA": a, "circuitB": b, "params": params})


def result(code, a="a", b="b", **params):
    out = compare(code, a, b, **params)
    assert out["success"], out
    return out["result"]


def pair(a_body, b_body, n=1, nb=None, clbits=0):
    nb = n if nb is None else nb
    c = f", {clbits}" if clbits else ""
    return src(f"a = QuantumCircuit({n}{c})\n{dedent(a_body).strip()}\n"
               f"b = QuantumCircuit({nb}{c})\n{dedent(b_body).strip()}\n")


# ── the cases from the spec ──────────────────────────────────────────────────

def run_basic():
    r = result(pair("a.h(0)\na.h(0)", "pass"))
    check("h·h vs an empty circuit → equivalent, fidelity 1", r["equivalent"] and r["processFidelity"] == 1.0
          and "globalPhaseDiff" not in r and r["numQubits"] == [1, 1], str(r))

    r = result(pair("a.cx(0, 1)", "b.h(1)\nb.cz(0, 1)\nb.h(1)", n=2))
    check("cx vs h·cz·h on the target → equivalent", r["equivalent"] and r["processFidelity"] == 1.0, str(r))

    r = result(pair("a.x(0)", "b.z(0)"))
    check("x vs z → different, fidelity 0", not r["equivalent"] and r["processFidelity"] == 0.0 and "reason" not in r, str(r))

    r = result(pair("a.rz(0.5, 0)", "b.p(0.5, 0)"))
    check("rz vs p → equivalent with a global phase difference θ/2",
          r["equivalent"] and abs(r["globalPhaseDiff"] - 0.25) < 1e-9, str(r))
    r = result(pair("a.id(0)", "b.rz(2*math.pi, 0)"))
    check("global phase π (rz(2π) = −I) → equivalent, φ = π (not −π)",
          r["equivalent"] and abs(r["globalPhaseDiff"] - math.pi) < 1e-9, str(r))
    r = result(pair("a.h(0)", "b.h(0)\nb.global_phase = math.pi / 2"))
    check("explicit circuit global_phase = π/2 → equivalent, φ = π/2",
          r["equivalent"] and abs(r["globalPhaseDiff"] - math.pi / 2) < 1e-9, str(r))

    r = result(pair("a.rx(0.001, 0)", "pass"))
    check("a tiny rotation is different, and the fidelity shows it (< 1)",
          not r["equivalent"] and 0.99999 < r["processFidelity"] < 1.0, str(r))

    r = result(pair("a.h(0)\na.cx(0, 1)\na.cx(1, 2)", "b.h(0)", n=3, nb=2))
    check("different qubit counts → a result, not an error: reason, fidelity null",
          r["equivalent"] is False and r["processFidelity"] is None and r["numQubits"] == [3, 2]
          and r["reason"] == "A has 3 qubits, B has 2 qubits", str(r))
    r = result(pair("pass", "pass", n=1, nb=2))
    check("reason is singular for one qubit", r["reason"] == "A has 1 qubit, B has 2 qubits", str(r))

    code = src("a = QuantumCircuit(2)\na.h(0)\na.cx(0, 1)\n")
    r = result(code, "a", "a")
    check("the same circuit twice → trivially equivalent", r["equivalent"] and r["processFidelity"] == 1.0, str(r))

    r = result(src("a = QuantumCircuit(0)\nb = QuantumCircuit(0)\n"))
    check("two empty (0-qubit) circuits → equivalent", r["equivalent"], str(r))


def run_stripping():
    bell = "{n}.h(0)\n{n}.cx(0, 1)"
    code = src("a = QuantumCircuit(2, 2)\na.h(0)\na.cx(0, 1)\na.measure([0, 1], [0, 1])\n"
               "b = QuantumCircuit(2)\nb.h(0)\nb.cx(0, 1)\n")
    r = result(code)
    check("Bell with measurements vs Bell without → equivalent, measurementsIgnored", r["equivalent"]
          and r["measurementsIgnored"] is True, str(r))
    r = result(src("a = QuantumCircuit(1)\na.h(0)\nb = QuantumCircuit(1)\nb.h(0)\n"))
    check("nothing stripped → measurementsIgnored false", r["measurementsIgnored"] is False, str(r))

    code = src("""
        a = QuantumCircuit(2, 2)
        a.h(0)
        a.barrier()
        a.cx(0, 1)
        a.barrier()
        a.measure(0, 0)
        a.barrier()
        a.measure(1, 1)
        a.reset(1)
        b = QuantumCircuit(2)
        b.h(0)
        b.cx(0, 1)
        """)
    r = result(code)
    check("barriers (also in the middle), final measurements and a trailing reset are stripped",
          r["equivalent"] and r["measurementsIgnored"] is True, str(r))

    # a measurement on one qubit followed only by a barrier that also covers a busy qubit is still final
    code = src("""
        a = QuantumCircuit(2, 1)
        a.measure(0, 0)
        a.barrier()
        a.h(1)
        b = QuantumCircuit(2)
        b.h(1)
        """)
    r = result(code)
    check("a measurement followed only by a barrier is final even if the barrier spans a busy qubit",
          r["equivalent"], str(r))

    out = compare(src("a = QuantumCircuit(1, 1)\na.h(0)\na.measure(0, 0)\na.h(0)\nb = QuantumCircuit(1)\n"))
    check("mid-circuit measurement → 422 VALIDATION_ERROR naming the line (line 6)",
          not out["success"] and out["code"] == "VALIDATION_ERROR" and out.get("httpStatus") == 422
          and out["error"] == "Compare needs circuits without mid-circuit measurement (line 6).",
          str(out))
    out = compare(src("a = QuantumCircuit(1)\nb = QuantumCircuit(1, 1)\nb.h(0)\nb.measure(0, 0)\nb.x(0)\n"))
    check("…also when it is circuit B (line 7)", out.get("code") == "VALIDATION_ERROR" and "(line 7)" in out["error"], str(out))
    out = compare(src("a = QuantumCircuit(1)\na.reset(0)\na.h(0)\nb = QuantumCircuit(1)\n"))
    check("a reset followed by a gate → mid-circuit reset error (line 5)",
          out.get("code") == "VALIDATION_ERROR" and "mid-circuit reset (line 5)" in out["error"], str(out))
    out = compare(src("""
        a = QuantumCircuit(1, 1)
        a.h(0)
        a.measure(0, 0)
        with a.if_test((a.clbits[0], 1)):
            a.x(0)
        b = QuantumCircuit(1)
        """))
    check("control flow → VALIDATION_ERROR (mid-circuit measurement or control flow)",
          out.get("code") == "VALIDATION_ERROR" and "mid-circuit" in out["error"], str(out))


def run_parameters():
    code = src("""
        t = Parameter("t")
        a = QuantumCircuit(1)
        a.rx(t, 0)
        b = QuantumCircuit(1)
        b.rx(t, 0)
        b.rz(0, 0)
        """)
    r = result(code, parameterValues={"t": 0.7})
    check("parameters bound in both circuits (same name, same value) → equivalent", r["equivalent"], str(r))
    out = compare(code)
    check("no values → UNBOUND_PARAMETERS with the name once", out.get("code") == "UNBOUND_PARAMETERS"
          and out["parameters"] == ["t"], str(out))

    code = src("""
        t = Parameter("t")
        u = Parameter("u")
        a = QuantumCircuit(1)
        a.rx(t, 0)
        b = QuantumCircuit(1)
        b.rx(u, 0)
        """)
    out = compare(code, parameterValues={"t": 1.0})
    check("one value missing for circuit B → UNBOUND_PARAMETERS ['u']", out.get("code") == "UNBOUND_PARAMETERS"
          and out["parameters"] == ["u"], str(out))
    out = compare(code)
    check("values missing in both → ONE error listing both names", out.get("code") == "UNBOUND_PARAMETERS"
          and out["parameters"] == ["t", "u"], str(out))
    r = result(code, parameterValues={"t": 0.5, "u": 0.5})
    check("different parameters with equal values → equivalent", r["equivalent"], str(r))
    r = result(code, parameterValues={"t": 0.5, "u": 0.6})
    check("different values → different, fidelity < 1", not r["equivalent"] and 0 < r["processFidelity"] < 1, str(r))


def run_limits():
    code = src("a = QuantumCircuit(10)\nfor i in range(9):\n    a.cx(i, i + 1)\nb = QuantumCircuit(10)\nb.h(0)\nb.h(0)\n")
    out = compare(code)
    check("10 qubits works", out["success"] and out["result"]["numQubits"] == [10, 10], str(out)[:300])

    out = compare(src("a = QuantumCircuit(11)\nb = QuantumCircuit(11)\n"))
    check("11 qubits → LIMIT_EXCEEDED naming the circuit and the cap",
          out.get("code") == "LIMIT_EXCEEDED" and "10 qubits" in out["error"] and "circuit A has 11" in out["error"], str(out))
    out = compare(src("a = QuantumCircuit(2)\nb = QuantumCircuit(12)\n"))
    check("…also when only circuit B is too big", out.get("code") == "LIMIT_EXCEEDED" and "circuit B has 12" in out["error"], str(out))
    out = run_analysis({"op": "equivalence", "code": src("a = QuantumCircuit(8)\nb = QuantumCircuit(8)\n"),
                        "circuitA": "a", "circuitB": "b", "params": {}, "limits": {"maxSvQubits": 6}})
    check("the runner's statevector cap (MAX_SV_QUBITS) lowers the limit", out.get("code") == "LIMIT_EXCEEDED", str(out))

    # work limit: ~6000 gates on 10 qubits is above the budget → a clear LIMIT_EXCEEDED, not a timeout
    code = src("a = QuantumCircuit(10)\nfor r in range(700):\n    for i in range(9):\n        a.cx(i, i + 1)\nb = QuantumCircuit(10)\n")
    out = compare(code)
    check("far too many gates at 10 qubits → LIMIT_EXCEEDED 'too large to compare quickly'",
          out.get("code") == "LIMIT_EXCEEDED" and "too large to compare quickly" in out["error"], str(out)[:300])

    out = compare(src("a = QuantumCircuit(1)\n"), "a", "nope")
    check("unknown circuit → CIRCUIT_NOT_FOUND", out.get("code") == "CIRCUIT_NOT_FOUND", str(out))
    out = compare(src("a = QuantumCircuit(1)\nb = 5\n"), "a", "b")
    check("a name that is not a circuit → CIRCUIT_NOT_FOUND", out.get("code") == "CIRCUIT_NOT_FOUND", str(out))


def run_numbers():
    rng = random.Random(7)
    worst = 0.0
    for case in range(40):
        n = rng.randint(1, 4)
        a = random_circuit(n, rng.randint(1, 5), max_operands=3, seed=rng.randint(0, 10**6))
        b = random_circuit(n, rng.randint(1, 5), max_operands=3, seed=rng.randint(0, 10**6))
        mine = eq.compare_circuits(a, b)
        reference = process_fidelity(Operator(a), Operator(b))
        worst = max(worst, abs(mine["processFidelity"] - reference))
        if mine["equivalent"] != Operator(a).equiv(Operator(b)) or abs(mine["processFidelity"] - reference) > 1e-9:
            check(f"random pair {case}: matches Qiskit", False, f"{mine} vs {reference}")
            return
    check(f"40 random circuit pairs: processFidelity matches qiskit's process_fidelity (worst |Δ| = {worst:.1e}) "
          "and equivalent matches Operator.equiv", True)

    # Aer unitary == Operator (global phase, composite and custom gates)
    qc = QuantumCircuit(3)
    qc.global_phase = 0.7
    qc.h(0); qc.ccx(0, 1, 2); qc.rz(0.3, 1); qc.p(0.2, 2); qc.delay(10, 0); qc.id(1); qc.swap(0, 2)
    sub = QuantumCircuit(2, name="sub")
    sub.h(0); sub.cx(0, 1)
    qc.append(sub.to_gate(), [2, 0])
    check("the Aer-based matrix equals Operator(circuit) (global phase, ccx, delay, a custom gate)",
          np.allclose(eq._matrix(qc), Operator(qc).data, atol=1e-9))


# ── the Optimize self-check ──────────────────────────────────────────────────

def run_self_check():
    rng = random.Random(11)
    bad = []
    runs = 0
    for case in range(40):
        n = rng.randint(1, 5)
        qc = random_circuit(n, rng.randint(2, 8), max_operands=3, measure=(case % 3 == 0), seed=rng.randint(0, 10**6))
        for level in range(4):
            out = ca.op_optimize(qc, {"level": level}, {})
            runs += 1
            sc = out["selfCheck"]
            if sc["status"] != "preserved":
                bad.append((case, n, level, sc))
    check(f"random circuits (1–5 qubits, some with final measurements) × Optimize levels 0–3 ({runs} runs): "
          "selfCheck is always 'preserved'", not bad, str(bad[:3]))

    out = ca.op_optimize(random_circuit(6, 8, max_operands=3, seed=3), {"level": 3}, {})
    check("6-qubit random circuit, level 3 → preserved", out["selfCheck"]["status"] == "preserved", str(out["selfCheck"]))

    # skipped, never failing the request
    big = QuantumCircuit(11)
    big.h(0)
    out = ca.op_optimize(big, {"level": 1}, {})
    check("11 qubits → skipped: 'more than 10 qubits'", out["selfCheck"] == {"status": "skipped", "reason": "more than 10 qubits"}, str(out["selfCheck"]))
    mid = QuantumCircuit(1, 1)
    mid.h(0); mid.measure(0, 0); mid.x(0)
    out = ca.op_optimize(mid, {"level": 1}, {})
    check("mid-circuit measurement → skipped, the Optimize result is still there",
          out["selfCheck"] == {"status": "skipped", "reason": "mid-circuit measurement"} and out["after"]["gates"] >= 1,
          str(out["selfCheck"]))
    from qiskit.circuit import Parameter
    t = Parameter("t")
    free = QuantumCircuit(1)
    free.rx(t, 0)
    out = ca.op_optimize(free, {"level": 1}, {})
    check("unbound parameters (no values given) → skipped: unbound parameters",
          out["selfCheck"]["status"] == "skipped" and "unbound" in out["selfCheck"]["reason"], str(out["selfCheck"]))
    out = ca.op_optimize(free, {"level": 2, "parameterValues": {"t": 0.4}}, {})
    check("with parameterValues the bound circuit is checked → preserved", out["selfCheck"]["status"] == "preserved", str(out["selfCheck"]))

    heavy = QuantumCircuit(10)
    for _ in range(300):
        for i in range(9):
            heavy.cx(i, i + 1)
    out = ca.op_optimize(heavy, {"level": 0}, {})
    check("too much work at 10 qubits → skipped: too large to check quickly, use Compare",
          out["selfCheck"] == {"status": "skipped", "reason": "circuit too large to check quickly. Use the Compare card instead"},
          str(out["selfCheck"]))
    mid_size = QuantumCircuit(10)
    for _ in range(10):
        for i in range(9):
            mid_size.cx(i, i + 1)
    check("a 90-gate 10-qubit circuit (estimated ~1.2 s in all) is still checked",
          ca.op_optimize(mid_size, {"level": 0}, {})["selfCheck"]["status"] == "preserved")

    # levels 2/3 drop diagonal gates before a final measurement: the unitary changes, the behaviour does not
    diag = QuantumCircuit(2, 2)
    diag.h(0); diag.cx(0, 1); diag.rz(0.3, 0); diag.z(1); diag.measure([0, 1], [0, 1])
    verdicts = [ca.op_optimize(diag, {"level": lvl}, {})["selfCheck"]["status"] for lvl in range(4)]
    check("rz/z right before the final measurements (levels 2–3 remove them): behaviour preserved at every level",
          verdicts == ["preserved"] * 4, str(verdicts))
    strict = QuantumCircuit(2)
    strict.h(0); strict.cx(0, 1); strict.rz(0.3, 0); strict.z(1)
    sc = ca.op_optimize(strict, {"level": 3}, {})["selfCheck"]
    check("…and without measurements the same circuit is judged by its unitary: still preserved (nothing dropped)",
          sc["status"] == "preserved", str(sc))
    # the measurement-aware criterion is not blind: a real change is caught
    wrong = QuantumCircuit(2, 2)
    wrong.h(0); wrong.cx(0, 1); wrong.measure([0, 1], [0, 1])
    other = QuantumCircuit(2, 2)
    other.h(0); other.measure([0, 1], [0, 1])
    sc = eq.check_optimized(wrong, other)
    check("measured circuits: a different outcome distribution (Bell vs h only) → changed", sc["status"] == "changed"
          and 0 < sc["processFidelity"] < 1, str(sc))
    partial = QuantumCircuit(2, 1)
    partial.h(0); partial.x(1); partial.measure(0, 0)
    other = QuantumCircuit(2, 1)
    other.h(0); other.measure(0, 0)
    check("measured circuits: the gates on an unmeasured qubit are not behaviour (x on an unmeasured qubit) → preserved",
          eq.check_optimized(partial, other)["status"] == "preserved")
    other = QuantumCircuit(2, 1)
    other.x(0); other.measure(0, 0)
    check("…but changing the measured qubit's statistics is caught",
          eq.check_optimized(partial, other)["status"] == "changed")

    # a wrong "optimized" circuit is reported plainly as changed
    a = QuantumCircuit(2)
    a.h(0); a.cx(0, 1)
    b = QuantumCircuit(2)
    b.h(0); b.cx(0, 1); b.rz(0.2, 1)
    sc = eq.check_optimized(a, b)
    check("a circuit that differs → status 'changed' with processFidelity < 1",
          sc["status"] == "changed" and 0 < sc["processFidelity"] < 1, str(sc))


# ── layout handling ──────────────────────────────────────────────────────────

def run_layout():
    rng = random.Random(5)
    naive_wrong = oracle_mismatch = mine_wrong = total = 0
    for case in range(60):
        n = rng.randint(3, 5)
        qc = random_circuit(n, rng.randint(3, 7), max_operands=2, seed=rng.randint(0, 10**6))
        t = transpile(qc, coupling_map=CouplingMap.from_line(n), basis_gates=BASIS,
                      optimization_level=rng.randint(0, 3), seed_transpiler=rng.randint(0, 99))
        total += 1
        reference = Operator(qc)
        oracle = Operator.from_circuit(t)
        stripped, _ = eq.prepare_for_comparison(t)
        mine = eq.circuit_operator(stripped, layout_aware=True)
        if not np.allclose(mine.data, oracle.data, atol=1e-9):
            oracle_mismatch += 1
        if not oracle.equiv(reference):
            check("Operator.from_circuit(transpiled) is the original (sanity of the oracle)", False, f"case {case}")
            return
        if not mine.equiv(reference):
            mine_wrong += 1
        if not Operator(t).equiv(reference):
            naive_wrong += 1
    check(f"routed circuits on a line coupling map ({total}): our layout-aware matrix equals Operator.from_circuit "
          "(0 mismatches)", oracle_mismatch == 0, f"{oracle_mismatch} mismatches")
    check("…and equals the original program (0 wrong)", mine_wrong == 0, f"{mine_wrong} wrong")
    check(f"…while the naive Operator(transpiled) is WRONG for {naive_wrong} of them: the layout handling matters",
          naive_wrong > 0, f"naive was never wrong in {total} cases")

    # the explicit proof, a circuit that must be routed and permuted
    qc = QuantumCircuit(4)
    qc.h(0); qc.cx(0, 3); qc.cx(1, 3); qc.t(2); qc.cx(2, 0); qc.cx(3, 1)
    t = transpile(qc, coupling_map=CouplingMap.from_line(4), basis_gates=BASIS, optimization_level=1, seed_transpiler=4)
    swaps_or_layout = t.layout is not None and (t.layout.final_layout is not None or _nontrivial(t))
    reference = Operator(qc)
    check("routed circuit with a non-trivial layout: our check says preserved", eq.check_optimized(qc, t)["status"] == "preserved",
          str(eq.check_optimized(qc, t)))
    check("…the layout really is non-trivial", swaps_or_layout, str(t.layout))
    check("…and the naive Operator(transpiled) is NOT equivalent to the program", not Operator(t).equiv(reference))
    check("…while Operator.from_circuit(transpiled) is", Operator.from_circuit(t).equiv(reference))

    # compare_circuits(layout_aware=False) is the naive one
    r = eq.compare_circuits(qc, t, layout_aware=False)
    check("compare_circuits(layout_aware=False) reports the routed circuit as different (it ignores the layout)",
          r["equivalent"] is False, str(r))
    r = eq.compare_circuits(qc, t, layout_aware=True)
    check("compare_circuits(layout_aware=True) (the default) reports it equivalent", r["equivalent"] is True, str(r))

    # a device bigger than the program: ancillas appended, so the original is padded
    qc = QuantumCircuit(3)
    qc.h(0); qc.cx(0, 2); qc.cx(1, 2); qc.t(1); qc.cx(2, 0)
    ok = 0
    for seed in range(8):
        t = transpile(qc, coupling_map=CouplingMap.from_line(5), basis_gates=BASIS,
                      optimization_level=1 + seed % 3, seed_transpiler=seed)
        assert t.num_qubits == 5
        ok += eq.check_optimized(qc, t)["status"] == "preserved"
    check("3 qubits onto a 5-qubit line (ancillas): the self-check pads the program and says preserved (8/8)", ok == 8, f"{ok}/8")
    r = eq.compare_circuits(qc, t)
    check("without pad_idle the qubit counts are just reported as different",
          r["equivalent"] is False and r["numQubits"] == [3, 5], str(r))


def _nontrivial(t):
    layout = t.layout
    if layout is None:
        return False
    if layout.final_layout is not None:
        return True
    return any(layout.initial_layout[q] != i for i, q in enumerate(t.qubits) if q in layout.initial_layout)


# ── HTTP layer ───────────────────────────────────────────────────────────────

def run_http():
    import app as runner

    client = runner.app.test_client()

    def post(path, body):
        resp = client.post(path, json=body)
        return resp.status_code, resp.get_json()

    code = pair("a.cx(0, 1)", "b.h(1)\nb.cz(0, 1)\nb.h(1)", n=2)
    status, body = post("/equivalence", {"code": code, "circuitA": "a", "circuitB": "b"})
    check("HTTP /equivalence: 200 { success, circuitA, circuitB, result, meta }",
          status == 200 and body["success"] and body["circuitA"] == "a" and body["circuitB"] == "b"
          and body["result"]["equivalent"] is True and "elapsedMs" in body["meta"] and "circuit" not in body, f"{status} {body}")
    status, body = post("/equivalence", {"code": pair("a.x(0)", "b.z(0)"), "circuitA": "a", "circuitB": "b"})
    check("HTTP: x vs z → 200, equivalent false, fidelity 0", status == 200 and body["result"]["equivalent"] is False
          and body["result"]["processFidelity"] == 0.0, f"{status} {body}")
    status, body = post("/equivalence", {"code": src("a = QuantumCircuit(1, 1)\na.h(0)\na.measure(0, 0)\na.h(0)\nb = QuantumCircuit(1)\n"),
                                         "circuitA": "a", "circuitB": "b"})
    check("HTTP: mid-circuit measurement → 422 VALIDATION_ERROR, no leaked httpStatus",
          status == 422 and body["code"] == "VALIDATION_ERROR" and "httpStatus" not in body and "line 6" in body["error"], f"{status} {body}")
    status, body = post("/equivalence", {"code": src("a = QuantumCircuit(11)\nb = QuantumCircuit(11)\n"), "circuitA": "a", "circuitB": "b"})
    check("HTTP: 11 qubits → 422 LIMIT_EXCEEDED", status == 422 and body["code"] == "LIMIT_EXCEEDED", f"{status} {body}")
    tcode = src("t = Parameter('t')\na = QuantumCircuit(1)\na.rx(t, 0)\nb = QuantumCircuit(1)\nb.rx(t, 0)\n")
    status, body = post("/equivalence", {"code": tcode, "circuitA": "a", "circuitB": "b"})
    check("HTTP: unbound → 422 UNBOUND_PARAMETERS with `parameters`", status == 422 and body["code"] == "UNBOUND_PARAMETERS"
          and body["parameters"] == ["t"], f"{status} {body}")
    status, body = post("/equivalence", {"code": tcode, "circuitA": "a", "circuitB": "b", "parameterValues": {"t": 1.0}})
    check("HTTP: parameterValues → 200 equivalent", status == 200 and body["result"]["equivalent"], f"{status} {body}")
    for label, patch in (("circuitA missing", {"circuitA": None}), ("circuitB missing", {"circuitB": None}),
                         ("circuitA not an identifier", {"circuitA": "a b"}), ("circuitB a number", {"circuitB": 3}),
                         ("code missing", {"code": None}),
                         ("parameterValues not an object", {"parameterValues": [1]}),
                         ("parameterValues with NaN", {"parameterValues": {"t": float("nan")}})):
        status, body = post("/equivalence", {"code": tcode, "circuitA": "a", "circuitB": "b", "parameterValues": {"t": 1.0}, **patch})
        check(f"HTTP validation: {label} → 400 VALIDATION_ERROR", status == 400 and body["code"] == "VALIDATION_ERROR", f"{status} {body}")
    status, body = post("/equivalence", {"code": tcode, "circuit": "a", "parameterValues": {"t": 1.0}})
    check("HTTP: the single `circuit` field alone is not enough → 400", status == 400, f"{status} {body}")

    status, body = post("/optimize", {"code": src("qc = QuantumCircuit(2)\nqc.h(0)\nqc.cx(0, 1)\nqc.cx(0, 1)\nqc.cx(0, 1)\n"),
                                      "circuit": "qc", "level": 3})
    sc = body.get("result", {}).get("selfCheck")
    check("HTTP /optimize: result.selfCheck = { status: preserved }, the rest unchanged",
          status == 200 and sc == {"status": "preserved"}
          and set(body["result"]) == {"level", "basisGates", "before", "after", "selfCheck"}, f"{status} {body}")
    status, body = post("/optimize", {"code": src("qc = QuantumCircuit(1, 1)\nqc.h(0)\nqc.measure(0, 0)\nqc.x(0)\n"), "circuit": "qc"})
    check("HTTP /optimize with a mid-circuit measurement: 200, selfCheck skipped",
          status == 200 and body["result"]["selfCheck"]["status"] == "skipped", f"{status} {body}")


if __name__ == "__main__":
    run_basic()
    run_stripping()
    run_parameters()
    run_limits()
    run_numbers()
    run_self_check()
    run_layout()
    run_http()
    print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
    sys.exit(1 if failures else 0)
