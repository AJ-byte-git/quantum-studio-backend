"""
Tests for the device target (V2-F5): ``device_catalog.py``, ``devices.py``, the ``target`` parameter of
``/simulate``, ``/noise`` and ``/optimize``, and ``GET /devices``.

Run inside the runner image (or any environment with the runner's requirements)::

    docker run --rm -v "$PWD/qiskit-runner":/runner:ro --entrypoint python \\
        quantum-studio-backend-qiskit-runner /runner/test_devices.py

Covers: the curated list; target validation and the caps (program qubits, shots, routed width, cost);
Bell on every device (mostly 00/11, some error, fidelity < 1); routed Optimize with real SWAPs and the
F6 self-check "preserved" on a 127-qubit device, "changed" for a wrong circuit; the active-qubit reduction
checked against the full-width circuit; the noise model of the active qubits only; unusable edges; the
coordinate fallback; the forkserver preload; and that every ideal result is unchanged.
"""

import random
import sys

sys.path.insert(0, __file__.rsplit("/", 1)[0] or ".")

import numpy as np                                            # noqa: E402
from qiskit import QuantumCircuit                             # noqa: E402
from qiskit.circuit.random import random_circuit              # noqa: E402
from qiskit.quantum_info import hellinger_fidelity            # noqa: E402

import circuit_analyzer as ca                                 # noqa: E402
import device_catalog as cat                                  # noqa: E402
import devices as dev                                         # noqa: E402
import equivalence as eq                                      # noqa: E402
from circuit_analyzer import run_analysis                     # noqa: E402

HEAD = "from qiskit import QuantumCircuit\nimport math\n"
BELL = HEAD + "qc = QuantumCircuit(2)\nqc.h(0)\nqc.cx(0, 1)\n"
STAR5 = HEAD + "qc = QuantumCircuit(5)\nqc.h(0)\nfor i in range(1, 5):\n    qc.cx(0, i)\n"     # a degree-4 star: heavy-hex has degree ≤ 3
GHZ3 = HEAD + "qc = QuantumCircuit(3)\nqc.h(0)\nqc.cx(0, 1)\nqc.cx(1, 2)\n"
TRIANGLES = HEAD + ("qc = QuantumCircuit(4)\nqc.h(0)\nqc.cx(0, 1)\nqc.cx(1, 2)\nqc.cx(2, 0)\nqc.cx(0, 3)\nqc.cx(3, 1)\n")
LIMITS = {"maxSimQubits": 20, "maxSvQubits": 16}

failures = []


def check(label, ok, detail=""):
    print(("PASS  " if ok else "FAIL  ") + label + ("" if ok else f"\n      {detail}"))
    if not ok:
        failures.append(label)


def analyze(op, code, circuit="qc", **params):
    return run_analysis({"op": op, "code": code, "circuit": circuit, "params": params, "limits": LIMITS})


def ok(op, code, **params):
    out = analyze(op, code, **params)
    assert out["success"], out
    return out["result"]


def on(name):
    return {"type": "device", "name": name}


# ── the list ─────────────────────────────────────────────────────────────────

def run_catalog():
    devices = dev.list_devices()
    by = {d["name"]: d for d in devices}
    check("the curated list is the catalog, in order", [d["name"] for d in devices] == list(cat.DEVICE_NAMES), str(devices))
    check("five devices: 5, 7, 27, 127 and 156 qubits",
          [d["numQubits"] for d in devices] == [5, 7, 27, 127, 156], str([d["numQubits"] for d in devices]))
    check("native two-qubit gates: cx, cx, cx, ecr, cz",
          [d["twoQubitGate"] for d in devices] == ["cx", "cx", "cx", "ecr", "cz"], str(devices))
    check("native gates exclude delay / measure / control flow",
          all(not set(d["nativeGates"]) & {"delay", "measure", "reset", "if_else", "for_loop"} and "rz" in d["nativeGates"]
              for d in devices), str(devices))
    check("every device has an ISO snapshot date and a family",
          all(len(d["snapshotDate"]) == 10 and d["snapshotDate"][4] == "-" and d["family"] for d in devices), str(devices))
    check("the 7-qubit device is the H-shaped Falcon with coordinates", by["fake_perth"]["family"].startswith("Falcon")
          and dev._own_coords(dev.get_backend("fake_perth")) is not None)
    check("every curated device has its own coordinates (no fallback needed today)",
          all(dev._own_coords(dev.get_backend(n)) is not None for n in cat.DEVICE_NAMES))
    check("an unknown device name is a VALIDATION_ERROR",
          not analyze("simulate", BELL, target=on("fake_nope"))["success"]
          and analyze("simulate", BELL, target=on("fake_nope"))["code"] == "VALIDATION_ERROR")


# ── Simulation and Noise on a device ─────────────────────────────────────────

def run_bell():
    for name in cat.DEVICE_NAMES:
        r = ok("simulate", BELL, shots=2000, seed=5, target=on(name))
        good = sum(r["deviceCounts"].get(k, 0) for k in ("00", "11")) / 2000
        ideal = sum(r["counts"].get(k, 0) for k in ("00", "11")) / 2000
        check(f"{name}: Bell is mostly 00/11 ({good:.1%}), the ideal side is exact ({ideal:.0%})",
              good > 0.85 and ideal == 1.0 and sum(r["deviceCounts"].values()) == 2000, str(r["deviceCounts"]))
        check(f"{name}: some error, Hellinger fidelity < 1 but high ({r['hellingerFidelity']})",
              0.8 < r["hellingerFidelity"] < 1.0 and len(r["deviceCounts"]) > 2, str(r["deviceCounts"]))
        check(f"{name}: result keeps the ideal fields and adds device, map and details",
              {"shots", "numClbits", "counts", "measurementsAdded", "deviceCounts", "hellingerFidelity",
               "device", "map", "details"} <= set(r) and r["device"]["name"] == name, str(sorted(r)))
    a = ok("simulate", BELL, shots=1000, seed=3, target=on("fake_brisbane"))
    b = ok("simulate", BELL, shots=1000, seed=3, target=on("fake_brisbane"))
    check("the same seed gives the same device counts", a["deviceCounts"] == b["deviceCounts"])

    r = ok("noise", BELL, model="device", shots=2000, seed=5, target=on("fake_hanoi"))
    good = sum(r["noisy"].get(k, 0) for k in ("00", "11")) / 2000
    check("noise / device model on fake_hanoi: Bell mostly 00/11 with some error, fidelity < 1",
          r["model"] == "device" and good > 0.85 and r["hellingerFidelity"] < 1.0 and "p" not in r
          and set(r["ideal"]) == {"00", "11"} and r["basisGates"] == dev.device_info("fake_hanoi")["nativeGates"], str(r))
    check("noise / device model adds device, map, details",
          {"device", "map", "details"} <= set(r), str(sorted(r)))

    out = analyze("noise", BELL, model="device", shots=100)
    check("noise / device model without a target → VALIDATION_ERROR", not out["success"] and out["code"] == "VALIDATION_ERROR", str(out))
    r = ok("noise", BELL, model="depolarizing", p=0.01, shots=500, target=on("fake_brisbane"))
    check("noise with another model ignores the target (today's result, no device fields)",
          "device" not in r and r["model"] == "depolarizing" and r["p"] == 0.01, str(sorted(r)))

    code = HEAD + "qc = QuantumCircuit(2, 2)\nqc.h(0)\nqc.cx(0, 1)\nqc.measure([0, 1], [0, 1])\n"
    r = ok("simulate", code, shots=500, seed=1, target=on("fake_manila"))
    check("a circuit that already measures: no measurements added, device counts present",
          r["measurementsAdded"] is False and sum(r["deviceCounts"].values()) == 500)


# ── Optimize: routing, SWAPs, the self-check ─────────────────────────────────

def run_optimize():
    r = ok("optimize", STAR5, level=2, target=on("fake_brisbane"))
    d = r["device"]
    check("5-qubit star GHZ on fake_brisbane: SWAPs > 0, layout of 5 physical qubits, 127 wide",
          d["swaps"] > 0 and len(d["layout"]) == 5 and len(set(d["layout"])) == 5 and d["numQubits"] == 127, str(d))
    check("self-check says preserved (reduced to the active qubits)", r["selfCheck"] == {"status": "preserved"}, str(r["selfCheck"]))
    check("the result keeps level, basisGates, before and after; device gates are native (ecr, rz, sx, x)",
          r["level"] == 2 and "ecr" in r["basisGates"] and set(d["nativeOps"]) <= {"ecr", "rz", "sx", "x", "measure", "barrier", "id", "delay"},
          str(d["nativeOps"]))
    check("the device circuit is deeper than the all-to-all one, with more two-qubit gates",
          r["after"]["depth"] > r["before"]["depth"] and d["summary"]["deviceTwoQubitGates"] > d["summary"]["idealTwoQubitGates"]
          and d["summary"]["swaps"] == d["swaps"] and d["idealDepth"] == r["before"]["depth"], str(r["device"]["summary"]))
    check("the summary names program qubits that were not adjacent", len(d["summary"]["nonAdjacentPairs"]) > 0
          and all(len(p) == 2 and p[0] < p[1] for p in d["summary"]["nonAdjacentPairs"]), str(d["summary"]))
    used = r["map"]["used"]
    check("map: every physical qubit, undirected edges, used qubits include the layout and used edges are real edges",
          len(r["map"]["qubits"]) == 127 and len(r["map"]["edges"]) == 144 and set(d["layout"]) <= set(used["qubits"])
          and all([a, b] in [[e[0], e[1]] for e in r["map"]["edges"]] for a, b in used["edges"]), str(used))
    check("details: layout rows, native gates, per-edge errors, snapshot date",
          [row["virtual"] for row in r["details"]["layout"]] == list(range(5)) and r["details"]["nativeGates"]
          and all("error" in e and "unusable" in e for e in r["details"]["edges"])
          and r["details"]["device"]["snapshotDate"] and all(row["readoutError"] is not None for row in r["details"]["layout"]),
          str(r["details"])[:400])

    for name in cat.DEVICE_NAMES:
        r = ok("optimize", GHZ3, level=2, target=on(name))
        check(f"3-qubit GHZ on {name}: self-check preserved", r["selfCheck"] == {"status": "preserved"}, str(r["selfCheck"]))

    r = ok("optimize", TRIANGLES, level=1, target=on("fake_manila"))
    check("triangles on a line (fake_manila): SWAPs needed, still preserved",
          r["device"]["swaps"] >= 1 and r["selfCheck"] == {"status": "preserved"}, str(r["device"]["swaps"]) + str(r["selfCheck"]))
    for level in range(4):
        r = ok("optimize", TRIANGLES, level=level, target=on("fake_hanoi"))
        check(f"triangles on fake_hanoi at level {level}: preserved", r["selfCheck"] == {"status": "preserved"}, str(r["selfCheck"]))

    # a wrong "optimized" circuit must read "changed"
    qc = QuantumCircuit(4)
    qc.h(0); qc.cx(0, 1); qc.cx(1, 2); qc.cx(2, 0); qc.cx(0, 3); qc.cx(3, 1)
    routed = dev.route(qc, "fake_brisbane", 2, 42)
    wrong = QuantumCircuit(4)
    wrong.h(0); wrong.x(0); wrong.cx(0, 1); wrong.cx(1, 2); wrong.cx(2, 0); wrong.cx(0, 3); wrong.cx(3, 1)
    check("a different circuit against the routed one → changed (the reduction does not make everything pass)",
          eq.check_optimized(wrong, dev.compact(routed), LIMITS)["status"] == "changed")
    check("the right circuit against it → preserved", eq.check_optimized(qc, dev.compact(routed), LIMITS) == {"status": "preserved"})

    code = HEAD + "from qiskit.circuit import Parameter\nt = Parameter('t')\nqc = QuantumCircuit(2)\nqc.rx(t, 0)\nqc.cx(0, 1)\n"
    r = ok("optimize", code, level=1, target=on("fake_manila"), parameterValues={"t": 0.7})
    check("parameterValues apply to device runs", r["selfCheck"]["status"] == "preserved", str(r["selfCheck"]))
    r = ok("simulate", code, shots=200, target=on("fake_manila"), parameterValues={"t": 0.7})
    check("parameterValues apply to a device simulation", sum(r["deviceCounts"].values()) == 200)
    out = analyze("simulate", code, shots=200, target=on("fake_manila"))
    check("an unbound circuit on a device → UNBOUND_PARAMETERS, as for the ideal simulator",
          not out["success"] and out["code"] == "UNBOUND_PARAMETERS", str(out))

    rng = random.Random(11)
    bad = []
    for i in range(12):
        n = rng.choice([3, 4, 5])
        qc = random_circuit(n, 4, max_operands=2, seed=100 + i)
        name = rng.choice(["fake_manila", "fake_perth", "fake_hanoi", "fake_brisbane", "fake_fez"])
        level = rng.choice([0, 1, 2, 3])
        routed = dev.route(qc, name, level, 42)
        act = dev.active_physical(routed)
        res = eq.check_optimized(qc, dev.compact(routed, act), LIMITS)
        if res["status"] == "skipped" and len(act) > 10:
            continue
        if res["status"] != "preserved":
            bad.append((name, level, n, res))
    check("12 random circuits on random devices and levels: always preserved", not bad, str(bad))

    # the reduced circuit is the same thing as the full-width one, on a chip small enough to compare both
    qc = QuantumCircuit(4)
    qc.h(0); qc.cx(0, 1); qc.cx(1, 2); qc.cx(2, 0); qc.cx(0, 3); qc.cx(3, 1); qc.measure_all()
    routed = dev.route(qc, "fake_perth", 2, 42)
    full = eq.compare_circuits(qc, routed.circuit, layout_aware=True, pad_idle=True, measured=eq.measured_qubits(qc))
    small = eq.compare_circuits(qc, dev.compact(routed), layout_aware=True, pad_idle=True, measured=eq.measured_qubits(qc))
    check("full-width (7 qubits) and active-only comparison agree: both equivalent",
          full["equivalent"] and small["equivalent"] and small["numQubits"][1] < full["numQubits"][1], f"{full} {small}")


# ── Limits ───────────────────────────────────────────────────────────────────

def run_limits():
    big = HEAD + "qc = QuantumCircuit(11)\nqc.h(0)\nfor i in range(1, 11):\n    qc.cx(0, i)\n"
    out = analyze("simulate", big, shots=100, target=on("fake_brisbane"))
    check("11 qubits with a device in Simulation → LIMIT_EXCEEDED naming the cap (10)",
          not out["success"] and out["code"] == "LIMIT_EXCEEDED" and "10 qubits" in out["error"] and "Ideal simulator" in out["error"], str(out))
    out = analyze("noise", big, model="device", target=on("fake_brisbane"))
    check("11 qubits with the device noise model → LIMIT_EXCEEDED", not out["success"] and out["code"] == "LIMIT_EXCEEDED", str(out))
    r = ok("simulate", big, shots=100)
    check("the same circuit on the ideal simulator is fine (cap unchanged: 20)", sum(r["counts"].values()) == 100)

    six = HEAD + "qc = QuantumCircuit(6)\nqc.h(0)\nqc.cx(0, 5)\n"
    out = analyze("simulate", six, shots=100, target=on("fake_manila"))
    check("a circuit wider than the chip → LIMIT_EXCEEDED naming the chip (5 qubits)",
          not out["success"] and out["code"] == "LIMIT_EXCEEDED" and "fake_manila has 5 qubits" in out["error"], str(out))

    # Optimize keeps 15
    chain = lambda n: HEAD + f"qc = QuantumCircuit({n})\nqc.h(0)\nfor i in range(1, {n}):\n    qc.cx(i - 1, i)\n"
    r = ok("optimize", chain(15), level=1, target=on("fake_brisbane"))
    check("Optimize on a device accepts 15 qubits (the self-check may be skipped: more than 10 qubits)",
          r["device"]["numQubits"] == 127 and r["selfCheck"]["status"] in ("preserved", "skipped"), str(r["selfCheck"]))
    out = analyze("optimize", chain(16), level=1, target=on("fake_brisbane"))
    check("Optimize on a device with 16 qubits → LIMIT_EXCEEDED naming the cap (15)",
          not out["success"] and out["code"] == "LIMIT_EXCEEDED" and "15 qubits" in out["error"], str(out))
    r = ok("optimize", chain(16), level=1)
    check("Optimize on the ideal simulator with 16 qubits still works", r["after"]["depth"] > 0)

    # routed width: this random 10-qubit circuit touches 15 physical qubits once routed on fake_fez (found by v2f5_find_wide.py)
    wide = HEAD + "from qiskit.circuit.random import random_circuit\nqc = random_circuit(10, 12, max_operands=2, seed=21)\n"
    out = analyze("simulate", wide, shots=100, target=on("fake_fez"))
    check("a 10-qubit circuit that routes onto 15 qubits: LIMIT_EXCEEDED naming the device, 'after routing', the limit (14) and the way out",
          not out["success"] and out["code"] == "LIMIT_EXCEEDED"
          and out["error"] == "On fake_fez this circuit needs 15 qubits after routing; the device-noise limit is 14. "
                              "Try fewer qubits or the Ideal simulator.", str(out))
    r = ok("simulate", wide, shots=100)
    check("…and the Ideal simulator takes it", sum(r["counts"].values()) == 100)
    out = analyze("noise", wide, model="device", shots=100, target=on("fake_fez"))
    check("…and so does the device noise model refuse it", not out["success"] and out["code"] == "LIMIT_EXCEEDED", str(out))
    r = ok("optimize", wide, level=1, target=on("fake_fez"))
    check("…while Optimize on the same device routes it (cap 15; self-check skipped above 10 qubits, with a reason)",
          r["device"]["swaps"] > 0 and r["selfCheck"]["status"] == "skipped" and "10 qubits" in r["selfCheck"]["reason"], str(r["selfCheck"]))

    # cost guard: many gates on 8 qubits is fine, thousands of gates is not
    heavy = HEAD + "qc = QuantumCircuit(10)\nfor _ in range(60):\n    for i in range(9):\n        qc.cx(i, i + 1)\n        qc.rx(0.3, i)\n"
    out = analyze("simulate", heavy, shots=2000, target=on("fake_brisbane"))
    check("a deep 10-qubit circuit at 2,000 shots: LIMIT_EXCEEDED with 'would take about N s'",
          not out["success"] and out["code"] == "LIMIT_EXCEEDED" and "would take about" in out["error"], str(out))
    check("the estimate is monotone: more shots or qubits never cost less",
          dev.estimate_seconds(200, 12, 1000) > dev.estimate_seconds(200, 12, 100) > 0
          and dev.estimate_seconds(200, 14, 100) > dev.estimate_seconds(200, 12, 100))
    check("the density matrix is chosen for few qubits, never above 10; statevector otherwise",
          dev.plan_simulation(200, 5, 2000)[0] == "density_matrix" and dev.plan_simulation(200, 12, 2000)[0] == "statevector"
          and dev.plan_simulation(200, 14, 100)[0] == "statevector")
    check("calibration anchors (1 CPU, V2-F5): 12 qubits × 337 gates × 1,000 shots ≈ 15 s, 14 qubits × 258 gates × 100 ≈ 5 s",
          12 < dev.estimate_seconds(337, 12, 1000) < 22 and 3 < dev.estimate_seconds(258, 14, 100) < 9,
          f"{dev.estimate_seconds(337, 12, 1000):.1f} {dev.estimate_seconds(258, 14, 100):.1f}")
    check("device caps in the catalog: 10 / 14 / 2,000 / 15",
          (cat.MAX_DEVICE_PROGRAM_QUBITS, cat.MAX_DEVICE_ACTIVE_QUBITS, cat.MAX_DEVICE_SHOTS, cat.MAX_DEVICE_OPTIMIZE_QUBITS)
          == (10, 14, 2000, 15))


# ── Map, errors, coordinates ─────────────────────────────────────────────────

def run_map():
    b = dev.get_backend("fake_brisbane")
    bad_edges = [(a, c) for a, c in dev._edge_pairs(b) if (dev._edge_error(b, a, c) or 0) >= cat.UNUSABLE_ERROR]
    check("fake_brisbane has edges the snapshot calls unusable (two-qubit error 1.0)", len(bad_edges) > 0, "none found")
    qc = QuantumCircuit(2); qc.h(0); qc.cx(0, 1); qc.measure_all()
    rep = dev.report(qc, dev.route(qc, "fake_brisbane", 1, 42), dev.ideal_baseline(qc, "fake_brisbane", 1, 42), "fake_brisbane")
    flagged = [(e[0], e[1]) for e in rep["map"]["edges"] if e[2] == 1]
    check("the map flags exactly the unusable edges", sorted(flagged) == sorted(bad_edges), f"{flagged} vs {bad_edges}")
    a, c = bad_edges[0]
    check("_edge_details marks an unusable edge", dev._edge_details(b, a, c)["unusable"] is True
          and dev._edge_details(b, *dev._edge_pairs(b)[0])["unusable"] in (True, False))
    check("every coordinate pair is finite; there is one per qubit",
          all(set(q) == {"id", "x", "y"} and np.isfinite(q["x"]) and np.isfinite(q["y"]) for q in rep["map"]["qubits"])
          and [q["id"] for q in rep["map"]["qubits"]] == list(range(127)))
    check("the map is small enough for a sidebar response (< 12 KB)", len(str(rep["map"])) < 12000, str(len(str(rep["map"]))))

    # guarded fallback when a snapshot has no coordinates
    saved = dev._own_coords
    try:
        dev._coords.clear()
        dev._own_coords = lambda backend: None
        fallback = dev.coordinates("fake_hanoi")
    finally:
        dev._own_coords = saved
        dev._coords.clear()
    check("without the backend's coordinates a deterministic layout is computed (27 finite points, all distinct)",
          len(fallback) == 27 and all(np.isfinite(p).all() for p in fallback) and len({tuple(p) for p in fallback}) == 27, str(fallback[:3]))
    check("…the same every time", fallback == (lambda: (dev._coords.clear(), dev._spring_layout(dev.get_backend("fake_hanoi")))[1])())
    check("an odd coords value is rejected (wrong length)", (lambda: (setattr(b, "_conf_dict", {**b._conf_dict, "coords": [[0, 0]]}), dev._own_coords(b))[1])() is None)
    b._conf_dict = {**b._conf_dict, "coords": [[float(i), 0.0] for i in range(127)]}


def run_noise_model():
    qc = QuantumCircuit(2); qc.h(0); qc.cx(0, 1); qc.measure_all()
    from qiskit_aer import AerSimulator
    routed = dev.route(qc, "fake_perth", 1, 42)
    act = dev.active_physical(routed)
    sub = AerSimulator(noise_model=dev.noise_model("fake_perth", act)).run(dev.compact(routed, act), shots=6000, seed_simulator=2).result().get_counts()
    full_sim = AerSimulator.from_backend(dev.get_backend("fake_perth"))
    full = full_sim.run(routed.circuit, shots=6000, seed_simulator=2).result().get_counts()
    check("the noise model of the active qubits gives the same statistics as the whole chip's (Hellinger fidelity > 0.995)",
          hellinger_fidelity(dict(sub), dict(full)) > 0.995, f"{sub} {full}")
    check("it covers only the active qubits", set(dev.noise_model("fake_perth", act).noise_qubits) <= set(range(len(act))))


# ── Ideal results are unchanged ──────────────────────────────────────────────

def run_unchanged():
    base = ok("simulate", BELL, shots=1000, seed=4)
    same = ok("simulate", BELL, shots=1000, seed=4, target={"type": "ideal"})
    check("simulate: no target and { type: ideal } are the same, with no device fields",
          base == same and set(base) == {"shots", "numClbits", "counts", "measurementsAdded"}, str(sorted(base)))
    r = ok("noise", BELL, model="depolarizing", p=0.02, shots=1000, seed=4)
    check("noise (ideal): the same fields as before", set(r) == {"model", "p", "shots", "ideal", "noisy", "hellingerFidelity",
                                                                   "measurementsAdded", "basisGates"}, str(sorted(r)))
    r = ok("optimize", GHZ3, level=2)
    check("optimize (ideal): the same fields as before", set(r) == {"level", "basisGates", "before", "after", "selfCheck"}
          and r["basisGates"] == sorted(ca.BASIS_GATES), str(sorted(r)))
    r = ok("statevector", BELL, target=on("fake_brisbane"))
    check("statevector ignores a target: the ideal result", r["numQubits"] == 2 and "device" not in r)
    r = ok("observable", BELL, observable="ZZ", target=on("fake_brisbane"))
    check("observable ignores a target", abs(r["expectation"] - 1.0) < 1e-9)


# ── HTTP: validation, GET /devices, the preload ──────────────────────────────

def run_http():
    import app as runner

    client = runner.app.test_client()

    def post(path, body):
        resp = client.post(path, json=body)
        return resp.status_code, resp.get_json()

    base = {"code": BELL, "circuit": "qc"}
    for label, target in (("unknown device", {"type": "device", "name": "fake_nope"}),
                          ("a device without a name", {"type": "device"}),
                          ("an unknown type", {"type": "real", "name": "fake_manila"}),
                          ("not an object", "fake_manila")):
        status, body = post("/simulate", {**base, "target": target})
        check(f"HTTP /simulate: target {label} → 400 VALIDATION_ERROR", status == 400 and body["code"] == "VALIDATION_ERROR", f"{status} {body}")
    status, body = post("/simulate", {**base, "target": {"type": "ideal"}, "shots": 5000})
    check("HTTP /simulate: { type: ideal } with 5,000 shots is fine", status == 200 and sum(body["result"]["counts"].values()) == 5000, f"{status}")
    status, body = post("/simulate", {**base, "target": {"type": "device", "name": "fake_manila"}, "shots": 2001})
    check("HTTP /simulate: a device with 2,001 shots → 422 LIMIT_EXCEEDED naming 2,000",
          status == 422 and body["code"] == "LIMIT_EXCEEDED" and "2,000" in body["error"], f"{status} {body}")
    status, body = post("/simulate", {**base, "target": {"type": "device", "name": "fake_manila"}, "shots": 2000, "seed": 1})
    check("HTTP /simulate: a device with 2,000 shots works", status == 200 and "deviceCounts" in body["result"], f"{status} {body}")
    status, body = post("/noise", {**base, "target": {"type": "device", "name": "fake_manila"}, "model": "device", "shots": 500})
    check("HTTP /noise: model device needs no p", status == 200 and body["result"]["model"] == "device", f"{status} {body}")
    status, body = post("/noise", {**base, "model": "device", "shots": 500})
    check("HTTP /noise: model device without a target → 400", status == 400 and body["code"] == "VALIDATION_ERROR", f"{status} {body}")
    status, body = post("/noise", {**base, "model": "depolarizing", "shots": 500})
    check("HTTP /noise: the other models still need p → 400", status == 400, f"{status} {body}")
    status, body = post("/optimize", {"code": STAR5, "circuit": "qc", "level": 2, "target": {"type": "device", "name": "fake_brisbane"}})
    r = body.get("result", {})
    check("HTTP /optimize on fake_brisbane: SWAPs, selfCheck preserved, device + map + details",
          status == 200 and r["device"]["swaps"] > 0 and r["selfCheck"] == {"status": "preserved"} and {"map", "details"} <= set(r), f"{status} {body}")
    status, body = post("/optimize", {"code": STAR5, "circuit": "qc", "target": {"type": "device", "name": "fake_brisbane"}, "level": 9})
    check("HTTP /optimize: level 9 still 400", status == 400, f"{status}")

    runner.POOL.warm_up()
    health = client.get("/health").get_json()["pool"]
    check("the lean forkserver's preload list has no devices (a fork of it must stay cheap for /extract)",
          "device_preload" not in health["preloaded"], str(health))
    probe = "import sys\nassert 'qiskit_ibm_runtime' not in sys.modules, 'fake devices leaked into the lean lane'\n" \
            "from qiskit import QuantumCircuit\nqc = QuantumCircuit(1)\nqc.h(0)\n"
    status, body = post("/extract", {"code": probe})
    check("a lean job (/extract) forks from a forkserver without qiskit_ibm_runtime", status == 200 and body["success"], f"{status} {body}")
    probe = "import sys\nassert 'qiskit_ibm_runtime.fake_provider' in sys.modules, 'not preloaded'\n" \
            "from qiskit import QuantumCircuit\nqc = QuantumCircuit(2)\nqc.h(0)\nqc.cx(0, 1)\n"
    status, body = post("/simulate", {"code": probe, "circuit": "qc", "shots": 100, "target": {"type": "device", "name": "fake_manila"}})
    check("a device job forks from the device lane, which has fake_provider preloaded", status == 200, f"{status} {body}")

    resp = client.get("/devices")
    body = resp.get_json()
    check("GET /devices: 200, five devices with name, numQubits, nativeGates, snapshotDate",
          resp.status_code == 200 and body["success"] and [d["name"] for d in body["devices"]] == list(cat.DEVICE_NAMES)
          and all({"name", "numQubits", "nativeGates", "snapshotDate"} <= set(d) for d in body["devices"])
          and body["meta"]["ibmRuntime"], f"{resp.status_code} {body}")
    health = client.get("/health").get_json()["pool"]
    check("the first device job started the device lane: its forkserver preloaded the 5 devices",
          health["deviceLane"]["started"] and health["deviceLane"]["devices"] == 5 and health["deviceLane"]["max"] >= 1, str(health))
    check("GET /devices again (cached): the same list", client.get("/devices").get_json()["devices"] == body["devices"])
    check("POST /devices is not allowed", client.post("/devices", json={}).status_code == 405)


def run_lazy():
    dev._backends.clear(); dev._info.clear(); dev._coords.clear()
    b = dev.get_backend("fake_manila")
    check("without the preload a backend loads on first use", b.num_qubits == 5 and "fake_manila" in dev._backends)
    dev.warm()


if __name__ == "__main__":
    run_catalog()
    run_bell()
    run_optimize()
    run_limits()
    run_map()
    run_noise_model()
    run_unchanged()
    run_lazy()
    run_http()
    print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
    sys.exit(1 if failures else 0)
