"""
Tests for parameters, ⟨O⟩ and sweeps (``binding.py``, ``observable.py``, V2-F4).

Run inside the runner image (or any environment with the runner's requirements)::

    docker run --rm -v "$PWD/qiskit-runner":/runner:ro --entrypoint python \
        quantum-studio-backend-qiskit-runner /runner/test_parameters.py

Covers: ``parameters`` in ``/extract`` (names, order, ParameterVector), binding on
every op, ``UNBOUND_PARAMETERS`` naming only the missing names, both observable
syntaxes with their errors, qubit order, final-measurement stripping, the
mid-circuit error, sweep shape and limits, the HTTP layer (validation and
statuses, through Flask's test client and the real job pool), and a cross-check
of ⟨O⟩ against ``Statevector.expectation_value`` *and* against the dense matrix
⟨ψ|O|ψ⟩ on random circuits.
"""

import math
import random
import sys
from textwrap import dedent

sys.path.insert(0, __file__.rsplit("/", 1)[0] or ".")

import numpy as np                                            # noqa: E402
from qiskit import QuantumCircuit                             # noqa: E402
from qiskit.quantum_info import SparsePauliOp, Statevector    # noqa: E402

from circuit_analyzer import run_analysis                     # noqa: E402
from circuit_extractor import run_extraction                  # noqa: E402
import observable as obs                                      # noqa: E402

HEAD = "from qiskit import QuantumCircuit\nfrom qiskit.circuit import Parameter, ParameterVector\n"
TOL = 2e-6   # results are rounded to 6 decimals

failures = []


def check(label, ok, detail=""):
    print(("PASS  " if ok else "FAIL  ") + label + ("" if ok else f"\n      {detail}"))
    if not ok:
        failures.append(label)


def src(body: str) -> str:
    """HEAD is lines 1–2; *body* starts at line 3."""
    return HEAD + dedent(body).lstrip("\n")


def run(op, source, circuit="qc", **params):
    return run_analysis({"op": op, "code": source, "circuit": circuit, "params": params})


def value(source, observable, **params):
    out = run("observable", source, observable=observable, **params)
    assert out["success"], out
    return out["result"]["expectation"]


def error(source, observable, **params):
    out = run("observable", source, observable=observable, **params)
    assert not out["success"], out
    return out


def close(a, b, tol=TOL):
    return abs(a - b) <= tol


BELL = src("""
    qc = QuantumCircuit(2)
    qc.h(0)
    qc.cx(0, 1)
    """)

RX = src("""
    theta = Parameter("θ")
    qc = QuantumCircuit(1)
    qc.rx(theta, 0)
    """)

TWO = src("""
    a = Parameter("a")
    b = Parameter("b")
    qc = QuantumCircuit(1)
    qc.rx(a, 0)
    qc.ry(b, 0)
    """)


# ── /extract ────────────────────────────────────────────────────────────────

def run_extract():
    out = run_extraction(RX)
    check("extract: a parameter circuit lists parameters [{name}]",
          out["success"] and out["circuits"][0]["parameters"] == [{"name": "θ"}], str(out)[:300])
    out = run_extraction(BELL)
    check("extract: no parameters → []", out["circuits"][0]["parameters"] == [], str(out)[:200])
    keys = list(out["circuits"][0])
    check("extract: `parameters` is last, so every V1/V2 field keeps its place",
          keys == ["name", "qasm", "textDraw", "num_qubits", "num_gates", "framework", "depth", "tCount",
                   "twoQubitGates", "numClbits", "unusedQubits", "hasMeasurements", "ops", "lines",
                   "drawingMap", "creationLine", "diagnostics", "parameters"], str(keys))
    out = run_extraction(src("""
        v = ParameterVector("θ", 3)
        qc = QuantumCircuit(3)
        for i in range(3):
            qc.rx(v[i], i)
        """))
    check("extract: ParameterVector('θ', 3) → θ[0], θ[1], θ[2]",
          [p["name"] for p in out["circuits"][0]["parameters"]] == ["θ[0]", "θ[1]", "θ[2]"], str(out)[:300])
    out = run_extraction(src("""
        z = Parameter("z")
        a = Parameter("a")
        m = Parameter("m")
        v = ParameterVector("v", 11)
        qc = QuantumCircuit(1)
        qc.rx(z, 0)
        qc.rx(a, 0)
        qc.rx(m, 0)
        for p in v:
            qc.rz(p, 0)
        """))
    names = [p["name"] for p in out["circuits"][0]["parameters"]]
    check("extract: Qiskit's order (sorted by name, vector elements by index: v[2] before v[10])",
          names == ["a", "m", "v[0]", "v[1]", "v[2]", "v[3]", "v[4]", "v[5]", "v[6]", "v[7]", "v[8]", "v[9]", "v[10]", "z"],
          str(names))


# ── Binding on every op, UNBOUND_PARAMETERS ─────────────────────────────────

def run_binding():
    pv = {"θ": math.pi}   # rx(π)|0⟩ = −i|1⟩

    out = run("simulate", RX, shots=100, parameterValues=pv)
    check("simulate binds: rx(π) → all shots '1'", out["success"] and out["result"]["counts"] == {"1": 100}, str(out))
    out = run("statevector", RX, parameterValues=pv)
    amps = out["result"]["amplitudes"] if out["success"] else None
    check("statevector binds: rx(π) → |1⟩ with amplitude −i",
          amps and amps[0]["basis"] == "1" and close(amps[0]["im"], -1) and close(amps[0]["re"], 0), str(out))
    out = run("noise", RX, model="readout", p=0.0, shots=100, parameterValues=pv)
    check("noise binds: rx(π), no noise → ideal counts {'1': 100}",
          out["success"] and out["result"]["ideal"] == {"1": 100}, str(out))
    out = run("inspect", RX, parameterValues=pv)
    last = out["result"]["steps"][-1] if out["success"] else None
    check("inspect binds: rx(π) → Bloch z = −1", last and close(last["bloch"][0]["z"], -1), str(out)[:300])
    out = run("observable", RX, observable="Z0", parameterValues=pv)
    check("observable binds: ⟨Z0⟩ of rx(π) = −1", out["success"] and close(out["result"]["expectation"], -1), str(out))
    out = run("sweep", RX, observable="Z0", parameter="θ", start=0, stop=math.pi, points=2)
    check("sweep needs no value for the swept parameter",
          out["success"] and [p["expectation"] for p in out["result"]["points"]] == [1.0, -1.0], str(out))

    # An unbound parameter is a 422 UNBOUND_PARAMETERS on every op (before V2-F4 only /inspect said so)
    for op, extra in (("simulate", {"shots": 10}), ("statevector", {}), ("noise", {"model": "readout", "p": 0.1}),
                      ("inspect", {}), ("observable", {"observable": "Z0"}),
                      ("sweep", {"observable": "Z0", "parameter": "a", "start": 0, "stop": 1, "points": 2})):
        source = TWO if op == "sweep" else RX
        out = run(op, source, **extra)
        names = ["b"] if op == "sweep" else ["θ"]
        check(f"{op}: unbound → UNBOUND_PARAMETERS naming {names}",
              out.get("code") == "UNBOUND_PARAMETERS" and out.get("parameters") == names
              and out.get("error") == f"This circuit has unbound parameters: {names[0]}", str(out))

    out = run("simulate", TWO, shots=10, parameterValues={"a": 1.0})
    check("a missing value lists only that name",
          out.get("code") == "UNBOUND_PARAMETERS" and out.get("parameters") == ["b"], str(out))
    out = run("simulate", TWO, shots=10, parameterValues={"a": 1.0, "b": 2.0, "unused": 5.0})
    check("unknown names are ignored", out["success"], str(out))
    out = run("simulate", BELL, shots=10, parameterValues={"θ": 1.0})
    check("a circuit without parameters ignores parameterValues", out["success"], str(out))

    # /optimize: bound when values are given, as written (parameters free) when none are
    out = run("optimize", RX)
    check("optimize: no values → today's behaviour (transpiles the free-parameter circuit)",
          out["success"] and out["result"]["after"]["gates"] == 5, str(out))
    out = run("optimize", RX, parameterValues={"θ": 0.0})
    check("optimize: values given → the bound circuit (rx(0) vanishes)",
          out["success"] and out["result"]["after"]["gates"] == 0, str(out))
    out = run("optimize", TWO, parameterValues={"a": 0.3})
    check("optimize: partial values → UNBOUND_PARAMETERS for the rest",
          out.get("code") == "UNBOUND_PARAMETERS" and out.get("parameters") == ["b"], str(out))

    out = run("observable", src("""
        v = ParameterVector("v", 12)
        qc = QuantumCircuit(1)
        for p in v:
            qc.rx(p, 0)
        """), observable="Z0")
    check("ParameterVector: names in index order; message lists 10 and the rest",
          out.get("parameters") == [f"v[{i}]" for i in range(12)] and out["error"].endswith("v[9] and 2 more"),
          str(out)[:300])
    out = run("observable", src("""
        v = ParameterVector("v", 3)
        qc = QuantumCircuit(1)
        for p in v:
            qc.rx(p, 0)
        """), observable="Z0", parameterValues={"v[0]": math.pi, "v[1]": math.pi, "v[2]": math.pi / 2})
    check("ParameterVector: values by element name (rx(5π/2) → ⟨Z⟩ = 0)", out["success"] and close(out["result"]["expectation"], 0), str(out))


# ── Observable syntaxes ─────────────────────────────────────────────────────

def run_syntax():
    check("Bell ZZ → 1", close(value(BELL, "ZZ"), 1))
    check("Bell XX → 1", close(value(BELL, "XX"), 1))
    check("Bell ZI → 0", close(value(BELL, "ZI"), 0))
    check("Bell YY → −1", close(value(BELL, "YY"), -1))
    check("sparse: Z0 Z1 → 1 (space separated)", close(value(BELL, "Z0 Z1"), 1))
    check("sparse: Z0*Z1 → 1 (star separated)", close(value(BELL, "Z0*Z1"), 1))
    check("sparse: single Z0 → 0", close(value(BELL, "Z0"), 0))
    check("dense sum: 0.5*XX + 0.5*ZZ → 1", close(value(BELL, "0.5*XX + 0.5*ZZ"), 1))
    check("dense: 0.5 * XX − 0.25 * ZZ (spaces around operators) → 0.25", close(value(BELL, "0.5 * XX - 0.25 * ZZ"), 0.25))
    check("sparse sum with coefficients: 0.5*X0 X1 - 0.25*Z0 Z1 → 0.25", close(value(BELL, "0.5*X0 X1 - 0.25*Z0 Z1"), 0.25))
    check("a leading minus and a bare coefficient: -YY → 1", close(value(BELL, "-YY"), 1))
    check("coefficient forms: 1e-1*ZZ + .5*XX + 2.*II → 2.6", close(value(BELL, "1e-1*ZZ + .5*XX + 2.*II"), 2.6))
    check("coefficient and factors without a star: 2 Z0 Z1 → 2", close(value(BELL, "2 Z0 Z1"), 2))
    check("identity II → 1; sparse I1 → 1", close(value(BELL, "II"), 1) and close(value(BELL, "I1"), 1))
    check("the same operator in both syntaxes agrees (XZ ≡ X1 Z0)",
          close(value(BELL, "XZ"), value(BELL, "X1 Z0")))
    out = run("observable", BELL, observable="ZZ + ZZ + XX")
    check("terms are counted as typed (3)", out["success"] and out["result"]["terms"] == 3 and out["result"]["numQubits"] == 2, str(out))
    check("no `imag` for a Hermitian observable", "imag" not in out["result"], str(out))

    # Qubit order: the rightmost letter is qubit 0
    flip = src("""
        qc = QuantumCircuit(2)
        qc.x(0)
        """)   # |01⟩ in Qiskit order: qubit 0 = 1
    check("qubit order: dense IZ is Z on qubit 0 → −1", close(value(flip, "IZ"), -1))
    check("qubit order: dense ZI is Z on qubit 1 → +1", close(value(flip, "ZI"), 1))
    check("qubit order: sparse Z0 → −1 and Z1 → +1", close(value(flip, "Z0"), -1) and close(value(flip, "Z1"), 1))
    check("qubit order: ZI ≡ Z1 and IZ ≡ Z0", close(value(flip, "ZI"), value(flip, "Z1")) and close(value(flip, "IZ"), value(flip, "Z0")))
    labels, coeffs, form = obs.parse_observable("0.5*X0 - Z2", 3)
    check("parse: sparse → dense labels, rightmost = qubit 0", labels == ["IIX", "ZII"] and coeffs == [0.5, -1.0] and form == "sparse",
          str((labels, coeffs, form)))
    labels, coeffs, form = obs.parse_observable("XZ + 2*YI", 2)
    check("parse: dense labels pass through unchanged", labels == ["XZ", "YI"] and coeffs == [1.0, 2.0] and form == "dense",
          str((labels, coeffs, form)))


def run_syntax_errors():
    two = BELL
    cases = [
        ("ZZZ", "Label 'ZZZ' has 3 letters but the circuit has 2 qubits"),
        ("Z", "Label 'Z' has 1 letter but the circuit has 2 qubits"),
        ("Z2", "Qubit index 2 in 'Z2' is out of range: the circuit has 2 qubits (valid indices are 0–1)"),
        ("ZA", "Unknown Pauli letter 'A' in label 'ZA'"),
        ("zz", "Unknown Pauli letter 'z' in label 'zz'"),
        ("Q0", "Unknown Pauli letter 'Q' in 'Q0'"),
        ("-1j*ZZ", "Complex coefficients are not supported"),
        ("2j ZZ", "Complex coefficients are not supported"),
        ("", "Enter an observable"),
        ("   ", "Enter an observable"),
        ("ZZ +", "The expression ends without a Pauli label or factor"),
        ("ZZ + * XX", "Unexpected '*' at position 6"),
        ("ZZ XX", "Found several labels in one term ('ZZ XX')"),
        ("ZZ + Z0", "mixes dense labels"),
        ("Z0 Z0", "Qubit 0 appears more than once in one term ('Z0 Z0')"),
        ("Z0 X0", "Qubit 0 appears more than once"),
        ("0.5", "The expression ends without a Pauli label or factor"),
        ("0.5 + ZZ", "Unexpected '+' at position 5: a term needs a Pauli label or factors"),
        ("ZZ 0.5", "Unexpected '0.5' at position 4: separate terms with + or -"),
        ("Z0Z1", "Cannot read 'Z0Z1'"),
        ("ZZ #", "Unexpected character '#' at position 4"),
        ("1e999*ZZ", "Coefficient '1e999' is too large"),
        ("Z0*", "A '*' must be followed by"),
        (" + ".join(["Z0"] * 65), "Too many terms (65); the limit is 64"),
        ("Z0 " + "+ Z1 " * 300, "too long"),
    ]
    for text, expected in cases:
        out = run("observable", two, observable=text)
        check(f"error: {text[:24]!r} → {expected[:48]!r}",
              out.get("code") == "VALIDATION_ERROR" and expected in out.get("error", "") and "httpStatus" not in out, str(out))
    one = src("qc = QuantumCircuit(1)\nqc.h(0)\n")
    out = run("observable", one, observable="Z1")
    check("error: one-qubit circuit says only qubit 0 exists", "only qubit 0 exists" in out.get("error", ""), str(out))
    out = run("observable", one, observable="ZZ")
    check("error: 'ZZ' on one qubit → 2 letters but 1 qubit", "has 2 letters but the circuit has 1 qubit." in out.get("error", ""), str(out))
    check("64 terms are fine", run("observable", two, observable=" + ".join(["Z0"] * 64))["success"])
    out = run("observable", src("qc = QuantumCircuit(0)\n"), observable="Z0")
    check("0 qubits → VALIDATION_ERROR", out.get("code") == "VALIDATION_ERROR" and "no qubits" in out.get("error", ""), str(out))
    out = run("observable", src("qc = QuantumCircuit(17)\n"), observable="Z0")
    check("17 qubits → LIMIT_EXCEEDED (cap 16)", out.get("code") == "LIMIT_EXCEEDED" and "16 qubits (circuit has 17)" in out["error"], str(out))
    out = run_analysis({"op": "observable", "code": src("qc = QuantumCircuit(5)\n"), "circuit": "qc",
                        "params": {"observable": "Z0"}, "limits": {"maxSvQubits": 4}})
    check("the runner's statevector cap applies when lower (4)", out.get("code") == "LIMIT_EXCEEDED" and "4 qubits" in out["error"], str(out))


# ── Final measurements, mid-circuit errors ──────────────────────────────────

def run_measurements():
    check("final measure_all is stripped (Bell + measure_all, ZZ → 1)",
          close(value(src("qc = QuantumCircuit(2)\nqc.h(0)\nqc.cx(0, 1)\nqc.measure_all()\n"), "ZZ"), 1))
    check("final measure + trailing barrier is stripped",
          close(value(src("""
              qc = QuantumCircuit(2, 2)
              qc.h(0)
              qc.cx(0, 1)
              qc.barrier()
              qc.measure([0, 1], [0, 1])
              qc.barrier()
              """), "XX"), 1))
    check("a final measurement of one qubit while the other keeps going is final",
          close(value(src("""
              qc = QuantumCircuit(2, 1)
              qc.measure(0, 0)
              qc.x(1)
              """), "Z1"), -1))
    check("two final measurements of one qubit are both stripped",
          close(value(src("""
              qc = QuantumCircuit(1, 2)
              qc.x(0)
              qc.measure(0, 0)
              qc.measure(0, 1)
              """), "Z0"), -1))
    out = run("observable", src("""
        qc = QuantumCircuit(2, 2)
        qc.h(0)
        qc.measure(0, 0)
        qc.h(0)
        """), observable="ZZ")
    check("mid-circuit measurement → 422 VALIDATION_ERROR with the line",
          out.get("code") == "VALIDATION_ERROR" and out.get("httpStatus") == 422
          and out.get("error") == "Observable needs a circuit without mid-circuit measurement (line 5).", str(out))
    out = run("observable", src("""
        qc = QuantumCircuit(2, 2)
        qc.measure(0, 0)
        qc.h(0)
        qc.measure(0, 1)
        """), observable="ZZ")
    check("a measurement followed by a gate on its qubit is mid-circuit (the first one is named)",
          "(line 4)" in out.get("error", ""), str(out))
    out = run("observable", src("""
        qc = QuantumCircuit(1)
        qc.x(0)
        qc.reset(0)
        qc.h(0)
        """), observable="Z0")
    check("a mid-circuit reset → 422 VALIDATION_ERROR (line 5)",
          out.get("httpStatus") == 422 and "mid-circuit reset (line 5)" in out.get("error", ""), str(out))
    out = run("observable", src("""
        qc = QuantumCircuit(1, 1)
        qc.h(0)
        qc.measure(0, 0)
        with qc.if_test((qc.clbits[0], 1)):
            qc.x(0)
        """), observable="Z0")
    check("a control-flow block → 422 VALIDATION_ERROR",
          out.get("httpStatus") == 422 and "mid-circuit" in out.get("error", ""), str(out))
    out = run("sweep", src("""
        theta = Parameter("θ")
        qc = QuantumCircuit(1, 1)
        qc.rx(theta, 0)
        qc.measure(0, 0)
        qc.rx(theta, 0)
        """), observable="Z0", parameter="θ", start=0, stop=1, points=2)
    check("sweep: the same mid-circuit error", out.get("httpStatus") == 422 and "(line 6)" in out.get("error", ""), str(out))
    # Stripping must not change the answer: compare with Qiskit's own remove_final_measurements
    qc = QuantumCircuit(3, 3)
    qc.h(0); qc.cx(0, 1); qc.ry(0.7, 2); qc.barrier(); qc.measure([0, 1, 2], [0, 1, 2])
    reference = Statevector(qc.remove_final_measurements(inplace=False)).expectation_value(SparsePauliOp("ZZX")).real
    check("stripping agrees with QuantumCircuit.remove_final_measurements",
          close(obs.op_observable(qc, {"observable": "ZZX"}, {})["expectation"], reference))


# ── Sweeps ──────────────────────────────────────────────────────────────────

def run_sweep():
    out = run("sweep", RX, observable="Z0", parameter="θ", start=0, stop=math.pi, points=5)
    r = out["result"]
    expected = [math.cos(math.pi * k / 4) for k in range(5)]
    check("rx(θ), Z0, θ ∈ [0, π], 5 points → cos θ",
          out["success"] and len(r["points"]) == 5 and all(close(p["expectation"], e) for p, e in zip(r["points"], expected)),
          str(out))
    check("sweep shape: { parameter, points: [{ value, expectation }] }",
          r["parameter"] == "θ" and all(set(p) == {"value", "expectation"} for p in r["points"]), str(r)[:200])
    check("sweep values are evenly spaced and include both ends exactly",
          r["points"][0]["value"] == 0 and r["points"][-1]["value"] == math.pi
          and all(close(p["value"], math.pi * k / 4, 1e-12) for k, p in enumerate(r["points"])), str(r)[:300])
    out = run("sweep", RX, observable="Z0", parameter="θ", start=math.pi, stop=0, points=3)
    check("a descending sweep is allowed", out["success"] and out["result"]["points"][0]["expectation"] == -1.0, str(out))
    out = run("sweep", TWO, observable="Z0", parameter="a", start=0, stop=math.pi, points=2, parameterValues={"b": 0.0})
    check("the other parameters are bound from parameterValues (ry(0) is identity)",
          out["success"] and [p["expectation"] for p in out["result"]["points"]] == [1.0, -1.0], str(out))
    out = run("sweep", TWO, observable="Z0", parameter="a", start=0, stop=1, points=2,
              parameterValues={"a": 99.0, "b": 0.0})
    check("a value for the swept parameter in parameterValues is ignored",
          out["success"] and out["result"]["points"][0]["expectation"] == 1.0, str(out))
    out = run("sweep", RX, observable="Z0", parameter="nope", start=0, stop=1, points=2)
    check("an unknown sweep parameter → VALIDATION_ERROR naming the circuit's parameters",
          out.get("code") == "VALIDATION_ERROR" and "no parameter named 'nope'" in out["error"] and "θ" in out["error"], str(out))
    out = run("sweep", BELL, observable="ZZ", parameter="θ", start=0, stop=1, points=2)
    check("a sweep on a circuit without parameters → VALIDATION_ERROR", "It has no parameters" in out.get("error", ""), str(out))
    out = run("sweep", RX, observable="ZZ", parameter="θ", start=0, stop=1, points=2)
    check("a bad observable fails the sweep the same way", "Label 'ZZ' has 2 letters" in out.get("error", ""), str(out))
    out = run("sweep", src("qc = QuantumCircuit(17)\nqc.rx(Parameter('t'), 0)\n"), observable="Z0", parameter="t", start=0, stop=1, points=2)
    check("sweep: 17 qubits → LIMIT_EXCEEDED", out.get("code") == "LIMIT_EXCEEDED", str(out))
    for points, start, stop in ((1, 0, 1), (51, 0, 1), (5, 1, 1)):   # also guarded in the job
        out = run("sweep", RX, observable="Z0", parameter="θ", start=start, stop=stop, points=points)
        check(f"sweep guard in the job: points={points}, start={start}, stop={stop} → VALIDATION_ERROR",
              out.get("code") == "VALIDATION_ERROR", str(out))
    out = run("sweep", RX, observable="Z0", parameter="θ", start=0, stop=1, points=50)
    check("sweep: 50 points is the maximum and works", out["success"] and len(out["result"]["points"]) == 50, str(out)[:200])


# ── HTTP layer: validation, statuses, routes (the real job pool) ────────────

def run_http():
    import app as runner   # starts the warm pool; fine here

    client = runner.app.test_client()

    def post(path, body):
        resp = client.post(path, json=body)
        return resp.status_code, resp.get_json()

    base = {"code": RX, "circuit": "qc", "observable": "Z0"}
    status, body = post("/observable", {**base, "parameterValues": {"θ": math.pi / 3}})
    check("HTTP /observable: 200 with { success, circuit, result: { expectation, numQubits, terms }, meta }",
          status == 200 and body["success"] and body["circuit"] == "qc"
          and body["result"] == {"expectation": 0.5, "numQubits": 1, "terms": 1} and "elapsedMs" in body["meta"], f"{status} {body}")
    status, body = post("/observable", base)
    check("HTTP /observable unbound: 422 UNBOUND_PARAMETERS with `parameters`",
          status == 422 and body["code"] == "UNBOUND_PARAMETERS" and body["parameters"] == ["θ"], f"{status} {body}")
    status, body = post("/simulate", {"code": RX, "circuit": "qc", "shots": 10})
    check("HTTP /simulate unbound: 422 UNBOUND_PARAMETERS", status == 422 and body["code"] == "UNBOUND_PARAMETERS", f"{status} {body}")
    status, body = post("/simulate", {"code": RX, "circuit": "qc", "shots": 10, "parameterValues": {"θ": math.pi}})
    check("HTTP /simulate with parameterValues: 200", status == 200 and body["result"]["counts"] == {"1": 10}, f"{status} {body}")
    for path, extra in (("/statevector", {}), ("/optimize", {}), ("/noise", {"model": "readout", "p": 0.1})):
        status, body = post(path, {"code": RX, "circuit": "qc", "parameterValues": {"θ": 1.0}, **extra})
        check(f"HTTP {path} accepts parameterValues: 200", status == 200, f"{status} {body}")
    status, body = post("/inspect", {"code": RX, "circuit": "qc", "parameterValues": {"θ": 1.0}})
    check("HTTP /inspect still accepts parameterValues: 200", status == 200, f"{status} {body}")

    status, body = post("/observable", {**base, "code": src("qc = QuantumCircuit(2)\n"), "observable": "ZZZ"})
    check("HTTP: an observable that does not fit the circuit → 400 VALIDATION_ERROR", status == 400 and body["code"] == "VALIDATION_ERROR"
          and "httpStatus" not in body, f"{status} {body}")
    status, body = post("/observable", {**base, "code": src("qc = QuantumCircuit(1, 1)\nqc.measure(0, 0)\nqc.h(0)\n")})
    check("HTTP: a mid-circuit measurement → 422 VALIDATION_ERROR (and no leaked `httpStatus`)",
          status == 422 and body["code"] == "VALIDATION_ERROR" and "httpStatus" not in body and "line 4" in body["error"], f"{status} {body}")

    for label, patch in (
        ("observable missing", {"observable": None}),
        ("observable not a string", {"observable": 5}),
        ("observable empty", {"observable": "  "}),
        ("observable over 1,000 characters", {"observable": "Z" * 1001}),
        ("parameterValues not an object", {"parameterValues": [1]}),
        ("parameterValues with a string", {"parameterValues": {"θ": "1"}}),
        ("parameterValues with NaN", {"parameterValues": {"θ": float("nan")}}),
        ("parameterValues with Infinity", {"parameterValues": {"θ": float("inf")}}),
        ("parameterValues with true", {"parameterValues": {"θ": True}}),
        ("parameterValues with an empty name", {"parameterValues": {"": 1}}),
    ):
        status, body = post("/observable", {**base, **patch})
        check(f"HTTP /observable validation: {label} → 400 VALIDATION_ERROR",
              status == 400 and body["code"] == "VALIDATION_ERROR", f"{status} {body}")
    status, body = post("/simulate", {"code": RX, "circuit": "qc", "parameterValues": {"θ": float("inf")}})
    check("HTTP /simulate: non-finite parameterValues → 400 VALIDATION_ERROR", status == 400 and body["code"] == "VALIDATION_ERROR", f"{status} {body}")

    sweep = {"code": RX, "circuit": "qc", "observable": "Z0", "parameter": "θ", "start": 0, "stop": math.pi, "points": 5}
    status, body = post("/sweep", sweep)
    check("HTTP /sweep: 200 with result { parameter, points[5] }",
          status == 200 and body["result"]["parameter"] == "θ" and len(body["result"]["points"]) == 5, f"{status} {body}")
    for label, patch in (
        ("points 1", {"points": 1}), ("points 51", {"points": 51}), ("points 2.5", {"points": 2.5}),
        ("points missing", {"points": None}), ("start = stop", {"stop": 0}),
        ("start NaN", {"start": float("nan")}), ("stop Infinity", {"stop": float("inf")}),
        ("start a string", {"start": "0"}), ("parameter missing", {"parameter": None}),
        ("parameter empty", {"parameter": ""}), ("observable missing", {"observable": None}),
    ):
        status, body = post("/sweep", {**sweep, **patch})
        check(f"HTTP /sweep validation: {label} → 400 VALIDATION_ERROR",
              status == 400 and body["code"] == "VALIDATION_ERROR", f"{status} {body}")
    status, body = post("/sweep", {**sweep, "parameter": "other"})
    check("HTTP /sweep: an unknown parameter → 400 VALIDATION_ERROR", status == 400 and "no parameter named 'other'" in body["error"], f"{status} {body}")
    status, body = post("/sweep", {**sweep, "code": TWO, "parameter": "a"})
    check("HTTP /sweep: other parameters unbound → 422 UNBOUND_PARAMETERS naming them",
          status == 422 and body["code"] == "UNBOUND_PARAMETERS" and body["parameters"] == ["b"], f"{status} {body}")
    resp = client.post("/extract", json={"code": TWO})
    data = resp.get_json()
    check("HTTP /extract lists the parameters in order", resp.status_code == 200
          and data["circuits"][0]["parameters"] == [{"name": "a"}, {"name": "b"}], str(data)[:200])


# ── Cross-check on random circuits ──────────────────────────────────────────

ONE_Q = ("h", "x", "y", "z", "s", "t", "sx")
ONE_Q_PARAM = ("rx", "ry", "rz", "p")
TWO_Q = ("cx", "cz", "swap", "cy")
TWO_Q_PARAM = ("rzz", "rxx", "cp", "crx")


def random_circuit(rng, n, depth, parametrised):
    qc = QuantumCircuit(n)
    from qiskit.circuit import Parameter
    params = []
    for _ in range(depth):
        kind = rng.random()
        if n >= 2 and kind < 0.35:
            a, b = rng.sample(range(n), 2)
            if rng.random() < 0.5:
                getattr(qc, rng.choice(TWO_Q))(a, b)
            else:
                getattr(qc, rng.choice(TWO_Q_PARAM))(rng.uniform(-math.pi, math.pi), a, b)
        elif kind < 0.65:
            gate = getattr(qc, rng.choice(ONE_Q_PARAM))
            if parametrised and rng.random() < 0.7:
                p = Parameter(f"p{len(params)}")
                params.append(p)
                gate(p, rng.randrange(n))
            else:
                gate(rng.uniform(-math.pi, math.pi), rng.randrange(n))
        else:
            getattr(qc, rng.choice(ONE_Q))(rng.randrange(n))
    return qc, params


def random_observable(rng, n):
    labels = ["".join(rng.choice("IXYZ") for _ in range(n)) for _ in range(rng.randint(1, 4))]
    coefficients = [round(rng.uniform(-2, 2), 3) for _ in labels]
    return labels, coefficients


def sparse_text(labels, coefficients):
    """The same observable written as sparse terms (qubit i is the label's character n-1-i)."""
    terms = []
    for label, c in zip(labels, coefficients):
        n = len(label)
        factors = [f"{label[n - 1 - q]}{q}" for q in range(n)]
        terms.append(f"{c!r}*" + " ".join(factors))
    return " + ".join(terms).replace("+ -", "- ")


def run_random():
    rng = random.Random(20261118)
    bad = []
    worst = 0.0
    for case in range(60):
        n = 1 + case % 6
        qc, params = random_circuit(rng, n, rng.randint(1, 30), parametrised=case % 2 == 1)
        values = {p.name: rng.uniform(-math.pi, math.pi) for p in params}
        bound = qc.assign_parameters({p: values[p.name] for p in params}) if params else qc
        labels, coefficients = random_observable(rng, n)
        op = SparsePauliOp(labels, coeffs=np.asarray(coefficients, dtype=complex))

        reference = Statevector(bound).expectation_value(op).real
        psi = Statevector(bound).data
        dense = (psi.conj() @ op.to_matrix() @ psi).real          # independent of expectation_value()
        if abs(reference - dense) > 1e-9:
            bad.append((case, "reference mismatch", reference, dense))
            continue

        # dense text, and the same observable as sparse text, through the real op
        dense_text = " + ".join(f"{c!r}*{label}" for label, c in zip(labels, coefficients)).replace("+ -", "- ")
        for text in (dense_text, sparse_text(labels, coefficients)):
            out = obs.op_observable(qc, {"observable": text, "parameterValues": values}, {})
            worst = max(worst, abs(out["expectation"] - reference))
            if abs(out["expectation"] - reference) > TOL or "imag" in out:
                bad.append((case, text, out, reference))

        if params:   # a sweep of the first parameter, point by point against Statevector
            swept = params[0]
            sweep = obs.op_sweep(qc, {"observable": dense_text, "parameter": swept.name, "start": -1.0, "stop": 2.0,
                                      "points": 4, "parameterValues": values}, {})
            for point in sweep["points"]:
                exact = Statevector(qc.assign_parameters({**{p: values[p.name] for p in params[1:]}, swept: point["value"]})
                                    ).expectation_value(op).real
                worst = max(worst, abs(point["expectation"] - exact))
                if abs(point["expectation"] - exact) > TOL:
                    bad.append((case, "sweep", point, exact))
    check(f"random 1–6-qubit circuits (30 parametrised): ⟨O⟩ in both syntaxes and sweeps match "
          f"Statevector.expectation_value and ⟨ψ|O|ψ⟩ (worst |Δ| = {worst:.1e})", not bad, str(bad[:3]))


if __name__ == "__main__":
    run_extract()
    run_binding()
    run_syntax()
    run_syntax_errors()
    run_measurements()
    run_sweep()
    run_random()
    run_http()
    print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
    sys.exit(1 if failures else 0)
