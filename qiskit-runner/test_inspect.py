"""
Tests for the step-through State Inspector (``inspector.py``, ``/inspect``, V2-F1).

Run inside the runner image (or any environment with the runner's requirements)::

    docker run --rm -v "$PWD/qiskit-runner":/runner:ro --entrypoint python \
        quantum-studio-backend-qiskit-runner /runner/test_inspect.py

Covers the verification list of the V2-F1 session: Bell, the Y sign
convention, an analytic rx, GHZ, a library gate as one step, a Python loop,
the stop rule (measure, reset, if_test, initialize, a measuring sub-circuit),
barriers, the qubit cap, truncation, unbound parameters, and a cross-check of
every step against ``Statevector`` (amplitudes) and ``partial_trace`` (Bloch
vectors) on random 1–5-qubit circuits.
"""

import math
import random
import sys
from textwrap import dedent

sys.path.insert(0, __file__.rsplit("/", 1)[0] or ".")

import numpy as np                                   # noqa: E402
from qiskit import QuantumCircuit                    # noqa: E402
from qiskit.quantum_info import DensityMatrix, Pauli, Statevector, partial_trace  # noqa: E402

import inspector                                     # noqa: E402
from circuit_analyzer import run_analysis            # noqa: E402
from inspector import inspect_circuit                # noqa: E402

HEAD = "from qiskit import QuantumCircuit\n"
TOL = 2e-6   # results are rounded to 6 decimals

failures = []


def check(label, ok, detail=""):
    print(("PASS  " if ok else "FAIL  ") + label + ("" if ok else f"\n      {detail}"))
    if not ok:
        failures.append(label)


def src(body: str) -> str:
    """HEAD is line 1; *body* starts at line 2."""
    return HEAD + dedent(body).lstrip("\n")


def inspect(source, circuit="qc", **params):
    return run_analysis({"op": "inspect", "code": source, "circuit": circuit, "params": params})


def result(source, circuit="qc", **params):
    out = inspect(source, circuit, **params)
    assert out["success"], out
    return out["result"]


def close(a, b, tol=TOL):
    return abs(a - b) <= tol


def bloch_is(b, x, y, z, purity=None):
    ok = close(b["x"], x) and close(b["y"], y) and close(b["z"], z)
    return ok and (purity is None or close(b["purity"], purity))


def amps(step):
    return {a["basis"]: a["probability"] for a in step["amplitudes"]}


# ── The session's verification list ──────────────────────────────────────────

def run_basics():
    r = result(src("""
        qc = QuantumCircuit(2)
        qc.h(0)
        qc.cx(0, 1)
        """))
    s0, s1, s2 = r["steps"]
    check("Bell: 3 steps (step 0 + 2 instructions), no stop, not truncated",
          len(r["steps"]) == 3 and r["stoppedAt"] is None and r["truncated"] is False and r["numQubits"] == 2, str(r)[:300])
    check("Bell: step 0 is |00⟩ with index/op null", s0["index"] is None and s0["op"] is None
          and s0["amplitudes"] == [{"basis": "00", "re": 1.0, "im": 0.0, "probability": 1.0}]
          and all(bloch_is(b, 0, 0, 1, 1) for b in s0["bloch"]), str(s0))
    check("Bell: step 1 = h on q0 at line 3, q0 is |+⟩ (x = 1)",
          s1["index"] == 0 and s1["op"] == {"name": "h", "qubits": [0], "line": 3}
          and bloch_is(s1["bloch"][0], 1, 0, 0, 1) and bloch_is(s1["bloch"][1], 0, 0, 1, 1), str(s1))
    check("Bell: step 2 = cx, both Bloch vectors at the origin with purity 0.5",
          s2["index"] == 1 and s2["op"] == {"name": "cx", "qubits": [0, 1], "line": 4}
          and all(bloch_is(b, 0, 0, 0, 0.5) for b in s2["bloch"]), str(s2))
    check("Bell: step 2 amplitudes are 00 and 11 at 0.5",
          amps(s2) == {"00": 0.5, "11": 0.5} and s2["totalNonZero"] == 2
          and [a["basis"] for a in s2["amplitudes"]] == ["00", "11"]
          and all(close(a["re"], 1 / math.sqrt(2)) and a["im"] == 0 for a in s2["amplitudes"]), str(s2["amplitudes"]))

    r = result(src("""
        qc = QuantumCircuit(1)
        qc.h(0)
        qc.s(0)
        """))
    check("h; s: y = +1 (|+i⟩, Qiskit's plot_bloch_multivector convention)",
          bloch_is(r["steps"][2]["bloch"][0], 0, 1, 0, 1), str(r["steps"][2]))
    r = result(src("""
        qc = QuantumCircuit(1)
        qc.h(0)
        qc.sdg(0)
        """))
    check("h; sdg: y = -1", bloch_is(r["steps"][2]["bloch"][0], 0, -1, 0, 1), str(r["steps"][2]))

    r = result(src("""
        import math
        qc = QuantumCircuit(1)
        qc.rx(math.pi / 3, 0)
        """))
    theta = math.pi / 3
    # Rx(θ)|0⟩ = cos(θ/2)|0⟩ − i·sin(θ/2)|1⟩  →  (0, −sin θ, cos θ)
    b = r["steps"][1]["bloch"][0]
    check("rx(π/3): Bloch (0, −sin θ, cos θ) = (0, −0.866025, 0.5)", bloch_is(b, 0, -math.sin(theta), math.cos(theta), 1), str(b))
    a = {x["basis"]: x for x in r["steps"][1]["amplitudes"]}
    check("rx(π/3): amplitudes cos(θ/2) and −i·sin(θ/2)",
          close(a["0"]["re"], math.cos(theta / 2)) and close(a["1"]["im"], -math.sin(theta / 2)) and a["1"]["re"] == 0, str(a))

    r = result(src("""
        qc = QuantumCircuit(3)
        qc.h(0)
        qc.cx(0, 1)
        qc.cx(1, 2)
        """))
    last = r["steps"][-1]
    check("GHZ(3): 000 and 111 at 0.5, every qubit at the origin, purity 0.5",
          len(r["steps"]) == 4 and amps(last) == {"000": 0.5, "111": 0.5}
          and all(bloch_is(b, 0, 0, 0, 0.5) for b in last["bloch"]), str(last))
    check("GHZ(3): after the first cx, q2 is still |0⟩ and q0/q1 are mixed",
          bloch_is(r["steps"][2]["bloch"][2], 0, 0, 1, 1) and bloch_is(r["steps"][2]["bloch"][0], 0, 0, 0, 0.5), str(r["steps"][2]))


def run_composites():
    source = src("""
        import warnings
        warnings.simplefilter("ignore")
        from qiskit.circuit.library import QFT
        qc = QuantumCircuit(4)
        qc.x(0)
        qc.compose(QFT(4), inplace=True)
        qc.h(3)
        """)
    r = result(source)
    names = [s["op"]["name"] for s in r["steps"][1:]]
    check("QFT(4) composed in is one step (x, QFT, h)", names == ["x", "QFT", "h"] and r["numInstructions"] == 3, str(names))
    check("QFT(4) step: on all 4 qubits, line of the compose call",
          r["steps"][2]["op"]["qubits"] == [0, 1, 2, 3] and r["steps"][2]["op"]["line"] == 7, str(r["steps"][2]["op"]))
    # QFT|0001⟩: every basis state with probability 1/16
    check("QFT(4) step: uniform superposition (16 states at 1/16)",
          r["steps"][2]["totalNonZero"] == 16 and all(close(p, 1 / 16) for p in amps(r["steps"][2]).values()), str(r["steps"][2]["amplitudes"][:3]))
    ns = {}
    exec(source, ns)  # noqa: S102 — the test's own source
    check("QFT(4): last step equals Statevector(qc)", _matches_statevector(r["steps"][-1], Statevector(ns["qc"]), 4))

    r = result(src("""
        sub = QuantumCircuit(2)
        sub.h(0)
        sub.cx(0, 1)
        qc = QuantumCircuit(3)
        qc.append(sub, [1, 2])
        qc.append(sub.to_gate(label="bell"), [0, 1])
        """))
    ops = [s["op"] for s in r["steps"][1:]]
    check("appended sub-circuit (instruction) and gate: one step each",
          len(ops) == 2 and ops[0]["qubits"] == [1, 2] and ops[0]["line"] == 6 and ops[1]["qubits"] == [0, 1], str(ops))
    check("appended sub-circuit: q1/q2 entangled after step 1",
          bloch_is(r["steps"][1]["bloch"][1], 0, 0, 0, 0.5) and bloch_is(r["steps"][1]["bloch"][0], 0, 0, 1, 1), str(r["steps"][1]["bloch"]))

    r = result(src("""
        qc = QuantumCircuit(3)
        for q in range(3):
            qc.h(q)
        qc.cx(0, 1)
        """))
    lines = [s["op"]["line"] for s in r["steps"][1:]]
    check("Python for loop: the unrolled steps share the loop body's line", lines == [4, 4, 4, 5], str(lines))

    r = result(src("""
        from qiskit.circuit.library import UnitaryGate, GlobalPhaseGate
        import numpy as np
        qc = QuantumCircuit(2)
        qc.append(UnitaryGate(np.array([[0, 1], [1, 0]])), [1])
        qc.append(GlobalPhaseGate(np.pi / 2), [])
        """))
    last = r["steps"][-1]
    check("UnitaryGate (X on q1) and GlobalPhaseGate (i): |10⟩ with amplitude i",
          last["amplitudes"] == [{"basis": "10", "re": 0.0, "im": 1.0, "probability": 1.0}]
          and r["steps"][2]["op"]["qubits"] == [], str(last))


def _matches_statevector(step, sv, n):
    """Every amplitude the step lists equals sv's, and the Bloch vectors match partial_trace."""
    data = np.asarray(sv.data)
    for a in step["amplitudes"]:
        z = data[int(a["basis"], 2)] if n else data[0]
        if not (close(a["re"], z.real) and close(a["im"], z.imag) and close(a["probability"], abs(z) ** 2)):
            return False
    probs = np.abs(data) ** 2
    if step["totalNonZero"] != int(np.count_nonzero(probs > inspector.MIN_PROBABILITY)):
        return False
    shown = len(step["amplitudes"])
    if shown != min(inspector.TOP_AMPLITUDES, step["totalNonZero"]):
        return False
    if shown and shown < step["totalNonZero"]:
        # nothing left out is more likely than the least likely one shown
        cutoff = min(a["probability"] for a in step["amplitudes"])
        listed = {int(a["basis"], 2) for a in step["amplitudes"]}
        if any(probs[i] > cutoff + TOL for i in range(len(probs)) if i not in listed):
            return False
    for q in range(n):
        rho = partial_trace(DensityMatrix(sv), [k for k in range(n) if k != q]) if n > 1 else DensityMatrix(sv)
        want = [float(np.real(np.trace(rho.data @ Pauli(p).to_matrix()))) for p in "XYZ"]
        purity = float(np.real(np.trace(rho.data @ rho.data)))
        b = step["bloch"][q]
        if not bloch_is(b, *want, purity):
            return False
    return True


def run_stops():
    r = result(src("""
        qc = QuantumCircuit(2, 2)
        qc.h(0)
        qc.measure(0, 0)
        qc.x(1)
        """))
    check("mid-circuit measure: stoppedAt {index 1, measure, line 4}",
          r["stoppedAt"] == {"index": 1, "name": "measure", "line": 4, "reason": "measure"} and len(r["steps"]) == 2, str(r["stoppedAt"]))

    r = result(src("""
        qc = QuantumCircuit(2, 1)
        qc.h(0)
        qc.measure(0, 0)
        with qc.if_test((qc.clbits[0], 1)):
            qc.x(1)
        """), )
    check("measure before if_test: stops at the measure", r["stoppedAt"]["reason"] == "measure", str(r["stoppedAt"]))
    r = result(src("""
        qc = QuantumCircuit(2, 1)
        qc.h(0)
        with qc.if_test((qc.clbits[0], 1)):
            qc.x(1)
        qc.h(1)
        """))
    check("if_test: stoppedAt {index 1, if_else, line 4, control-flow}",
          r["stoppedAt"] == {"index": 1, "name": "if_else", "line": 4, "reason": "control-flow"} and len(r["steps"]) == 2, str(r["stoppedAt"]))
    r = result(src("""
        qc = QuantumCircuit(1)
        with qc.for_loop(range(2)):
            qc.h(0)
        """))
    check("for_loop (Qiskit control flow): stops at step 0", r["stoppedAt"]["reason"] == "control-flow" and len(r["steps"]) == 1, str(r))

    r = result(src("""
        qc = QuantumCircuit(1)
        qc.x(0)
        qc.reset(0)
        """))
    check("reset: stoppedAt reason reset", r["stoppedAt"] == {"index": 1, "name": "reset", "line": 4, "reason": "reset"}, str(r["stoppedAt"]))
    r = result(src("""
        qc = QuantumCircuit(1)
        qc.h(0)
        qc.initialize([1, 0], 0)
        """))
    check("initialize (contains a reset): non-unitary", r["stoppedAt"] and r["stoppedAt"]["name"] == "initialize"
          and r["stoppedAt"]["reason"] == "non-unitary", str(r["stoppedAt"]))
    r = result(src("""
        sub = QuantumCircuit(1, 1)
        sub.h(0)
        sub.measure(0, 0)
        qc = QuantumCircuit(1, 1)
        qc.x(0)
        qc.append(sub.to_instruction(), [0], [0])
        """))
    check("appended sub-circuit that measures: non-unitary", r["stoppedAt"] and r["stoppedAt"]["index"] == 1
          and r["stoppedAt"]["reason"] == "non-unitary", str(r["stoppedAt"]))

    r = result(src("""
        qc = QuantumCircuit(2)
        qc.h(0)
        qc.barrier()
        qc.cx(0, 1)
        qc.measure_all()
        """))
    ops = [s["op"]["name"] for s in r["steps"][1:]]
    check("barrier is a step with no state change; indices stay aligned",
          ops == ["h", "barrier", "cx", "barrier"] and [s["index"] for s in r["steps"][1:]] == [0, 1, 2, 3]
          and r["steps"][2]["amplitudes"] == r["steps"][1]["amplitudes"] and r["steps"][2]["bloch"] == r["steps"][1]["bloch"], str(ops))
    check("trailing measure_all: every gate before it, stop at its measure (line 6)",
          r["stoppedAt"] == {"index": 4, "name": "measure", "line": 6, "reason": "measure"}, str(r["stoppedAt"]))

    r = result(src("""
        from qiskit.circuit import Gate
        qc = QuantumCircuit(1)
        qc.h(0)
        qc.append(Gate("mystery", 1, []), [0])
        """))
    check("opaque gate: stoppedAt reason unsupported", r["stoppedAt"] and r["stoppedAt"]["reason"] == "unsupported"
          and r["stoppedAt"]["name"] == "mystery", str(r["stoppedAt"]))


def run_limits():
    out = inspect(src("qc = QuantumCircuit(13)\nqc.h(0)\n"))
    check("13 qubits: 422 LIMIT_EXCEEDED", out == {"success": False, "code": "LIMIT_EXCEEDED",
                                                   "error": "The Inspector is limited to 12 qubits (circuit has 13)."}, str(out))
    r = result(src("qc = QuantumCircuit(12)\nqc.h(range(12))\n"))
    check("12 qubits: allowed", r["numQubits"] == 12 and len(r["steps"]) == 13, str(r)[:200])

    r = result(src("""
        qc = QuantumCircuit(2)
        for i in range(250):
            qc.rx(0.01 * i, i % 2)
        """))
    check("250 instructions: truncated, 200 instruction steps + step 0",
          r["truncated"] is True and len(r["steps"]) == 201 and r["steps"][-1]["index"] == 199 and r["stoppedAt"] is None
          and r["numInstructions"] == 250, f"{r['truncated']} {len(r['steps'])} {r['stoppedAt']}")
    r = result(src("""
        qc = QuantumCircuit(1, 1)
        for i in range(200):
            qc.x(0)
        qc.measure(0, 0)
        """))
    check("measure right after 200 instructions: stoppedAt, not truncated",
          r["truncated"] is False and r["stoppedAt"]["index"] == 200 and len(r["steps"]) == 201, f"{r['truncated']} {r['stoppedAt']}")

    r = result(src("qc = QuantumCircuit(5)\nqc.h(range(5))\n"))
    last = r["steps"][-1]
    check("top 16 of 32 equal amplitudes, in basis order; totalNonZero 32",
          [a["basis"] for a in last["amplitudes"]] == [format(i, "05b") for i in range(16)] and last["totalNonZero"] == 32, str(last["amplitudes"][:3]))
    r = result(src("qc = QuantumCircuit(3)\nqc.x(0)\n"))
    check("little-endian basis: x on q0 of 3 gives 001", r["steps"][1]["amplitudes"][0]["basis"] == "001", str(r["steps"][1]))

    r = result(src("""
        from qiskit import QuantumRegister
        a = QuantumRegister(1, "anc")
        d = QuantumRegister(2, "d")
        qc = QuantumCircuit(d, a)
        """))
    check("qubitLabels follow the text drawing (d_0, d_1, anc)", r["qubitLabels"] == ["d_0", "d_1", "anc"], str(r["qubitLabels"]))


def run_parameters():
    source = src("""
        from qiskit.circuit import Parameter
        theta = Parameter("θ")
        phi = Parameter("φ")
        qc = QuantumCircuit(1)
        qc.rx(theta, 0)
        qc.rz(phi, 0)
        """)
    out = inspect(source)
    check("Parameter: 422 UNBOUND_PARAMETERS with the names", out == {
        "success": False, "code": "UNBOUND_PARAMETERS",
        "error": "This circuit has unbound parameters: θ, φ", "parameters": ["θ", "φ"]}, str(out))
    out = inspect(source, parameterValues={"θ": 0.5})
    check("Parameter: a missing value lists only that name",
          out.get("code") == "UNBOUND_PARAMETERS" and out.get("parameters") == ["φ"], str(out))
    out = inspect(source, parameterValues={"θ": math.pi / 2, "φ": math.pi / 2, "unused": 1.0})
    check("Parameter: with parameterValues (extra names ignored) → OK", out["success"], str(out))
    if out["success"]:
        b = out["result"]["steps"][2]["bloch"][0]
        # rx(π/2)|0⟩ → (0, −1, 0); rz(π/2) turns −y into +x
        check("Parameter: bound values are used (rx(π/2) then rz(π/2) → x = 1)", bloch_is(b, 1, 0, 0, 1), str(b))
        check("Parameter: lines survive the binding", [s["op"]["line"] for s in out["result"]["steps"][1:]] == [6, 7])
    out = inspect(src("""
        from qiskit.circuit import ParameterVector
        v = ParameterVector("v", 12)
        qc = QuantumCircuit(1)
        for p in v:
            qc.rx(p, 0)
        """))
    check("ParameterVector: names in index order, message lists 10 and the rest",
          out.get("parameters") == [f"v[{i}]" for i in range(12)]
          and out.get("error", "").endswith("v[9] and 2 more"), str(out)[:300])


def run_errors():
    out = inspect(src("qc = QuantumCircuit(1)\nx = 1 / 0\n"))
    check("runtime error: 422 EXECUTION_ERROR with the line", out.get("code") == "EXECUTION_ERROR" and out.get("line") == 3, str(out))
    out = inspect(src("qc = QuantumCircuit(1)\n"), circuit="nope")
    check("unknown circuit: CIRCUIT_NOT_FOUND", out.get("code") == "CIRCUIT_NOT_FOUND", str(out))
    r = result(src("qc = QuantumCircuit(0)\n"))
    check("0 qubits: one step, empty basis", r["steps"] == [{"index": None, "op": None, "totalNonZero": 1, "bloch": [],
                                                             "amplitudes": [{"basis": "", "re": 1.0, "im": 0.0, "probability": 1.0}]}], str(r))
    qc = QuantumCircuit(1, global_phase=math.pi / 2)
    qc.h(0)
    r = inspect_circuit(qc, {})
    check("global phase: step 0 carries it, last step equals Statevector(qc)",
          r["steps"][0]["amplitudes"][0]["im"] == 1.0 and _matches_statevector(r["steps"][-1], Statevector(qc), 1), str(r["steps"]))


# ── Large gates go through their definition, never a dense matrix ───────────

def run_large_gates():
    from qiskit.circuit.library import MCXGate, QFTGate

    calls = []
    original = QFTGate.__array__

    def spy(self, *args, **kwargs):
        calls.append(self.num_qubits)
        return original(self, *args, **kwargs)

    QFTGate.__array__ = spy
    try:
        qc = QuantumCircuit(9)
        qc.x([0, 3])
        qc.append(QFTGate(9), range(9))
        qc.append(QFTGate(3), [0, 1, 2])
        qc.append(MCXGate(8), range(9))
        r = inspect_circuit(qc, {})
    finally:
        QFTGate.__array__ = original
    check("QFTGate(9): applied through its definition (no 9-qubit dense matrix); QFTGate(3) dense",
          9 not in calls and 3 in calls, str(calls))
    check("QFTGate(9) + QFTGate(3) + MCX(8): last step equals Statevector(qc)", _matches_statevector(r["steps"][-1], Statevector(qc), 9))


# ── Random circuits: every step against Statevector + partial_trace ──────────

ONE_Q = ["h", "x", "y", "z", "s", "sdg", "t", "tdg", "sx"]
ONE_Q_PARAM = ["rx", "ry", "rz", "p"]
TWO_Q = ["cx", "cz", "swap", "ch", "cy"]
TWO_Q_PARAM = ["crx", "cp", "rzz"]


def random_circuit(rng, n, depth):
    qc = QuantumCircuit(n)
    for _ in range(depth):
        kind = rng.random()
        if n >= 3 and kind < 0.08:
            qc.ccx(*rng.sample(range(n), 3))
        elif n >= 2 and kind < 0.35:
            a, b = rng.sample(range(n), 2)
            if rng.random() < 0.5:
                getattr(qc, rng.choice(TWO_Q))(a, b)
            else:
                getattr(qc, rng.choice(TWO_Q_PARAM))(rng.uniform(-math.pi, math.pi), a, b)
        elif kind < 0.6:
            getattr(qc, rng.choice(ONE_Q_PARAM))(rng.uniform(-math.pi, math.pi), rng.randrange(n))
        elif kind < 0.65:
            qc.barrier()
        else:
            getattr(qc, rng.choice(ONE_Q))(rng.randrange(n))
    return qc


def run_random():
    rng = random.Random(20261110)
    bad = []
    total_steps = 0
    for case in range(60):
        n = 1 + case % 5
        qc = random_circuit(rng, n, rng.randint(1, 25))
        r = inspect_circuit(qc, {})
        if len(r["steps"]) != len(qc.data) + 1:
            bad.append((case, "step count"))
            continue
        for k, step in enumerate(r["steps"]):
            prefix = QuantumCircuit(n)
            for inst in qc.data[:k]:
                prefix.append(inst)
            total_steps += 1
            if not _matches_statevector(step, Statevector(prefix), n):
                bad.append((case, k))
                break
    check(f"random 1–5-qubit circuits: {total_steps} steps match Statevector + partial_trace", not bad, str(bad[:5]))


if __name__ == "__main__":
    run_basics()
    run_composites()
    run_stops()
    run_limits()
    run_parameters()
    run_errors()
    run_large_gates()
    run_random()
    print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
    sys.exit(1 if failures else 0)
