"""
devices — fake IBM devices as analysis targets (V2 spec §8, "F5")
==================================================================

``simulate``, ``noise`` and ``optimize`` accept ``params["target"]``:
``{"type": "device", "name": "<one of device_catalog.DEVICE_NAMES>"}``. This module does the
device side. It runs inside a job process; the backends were loaded once by the forkserver
(``device_preload.py``) and are inherited copy-on-write, or are loaded on first use if that
failed. Everything is local: ``qiskit_ibm_runtime.fake_provider`` ships snapshots of real
chips (topology, native gates, measured errors). No account, no network, no token.

The API
-------
    list_devices()                                  -> [ {name, numQubits, ...} ]    (GET /devices)
    check_program(qc, name, cap, what)              -> raises LIMIT_EXCEEDED
    route(qc, name, level, seed)                    -> Routed (the circuit on the device)
    ideal_baseline(qc, name, level, seed)           -> the circuit compiled for the device's gates, all-to-all
    report(qc, routed, baseline, name)              -> {device, map, details}        (the result extras)
    compact(routed)                                 -> the routed circuit on its active qubits only
    noise_model(name, active)                       -> NoiseModel from the chip's measured errors
    check_cost(routed, name, shots)                 -> (active qubits, method); the width and cost guards

Routing and "active qubits"
---------------------------
A routed circuit is as wide as the chip (127 qubits), but only a few qubits do anything: the
ones the layout maps the program's qubits to, plus any other qubit a SWAP or gate touched.
Those are the **active physical qubits**. Aer simulates only those anyway; ``compact`` rebuilds
the circuit on just those (with the layout re-indexed) so that

- the noise model is built for them only (127-qubit chips: ~0.1 s instead of ~2 s), and
- the F6 self-check can compare it with the original (a 2^127 matrix is impossible,
  a 2^k one is fine).

Caps (``device_catalog``): ≤ 10 program qubits, ≤ 14 active qubits and ≤ 2,000 shots for
Simulation and Noise (a cost estimate refuses what would not finish in time); Optimize ≤ 15 qubits.
"""

import math
import threading
import warnings
from collections import Counter

from device_catalog import (
    DEVICE_NAMES,
    MAX_DEVICE_ACTIVE_QUBITS,
    MAX_DEVICE_PROGRAM_QUBITS,
    MAX_DEVICE_SHOTS,
    UNUSABLE_ERROR,
    is_device_name,
)
from sandbox import SandboxError, gate_count, ops_dict, two_qubit_count

# Instructions that are not "native gates" a learner would list.
_NOT_GATES = frozenset({"delay", "measure", "reset", "for_loop", "if_else", "switch_case", "while_loop",
                        "break_loop", "continue_loop", "store"})
_CONTROL_FLOW = frozenset({"for_loop", "if_else", "switch_case", "while_loop", "box"})
MAX_NON_ADJACENT_PAIRS = 6

_lock = threading.Lock()
_provider = None
_backends = {}     # name -> BackendV2
_info = {}         # name -> the GET /devices entry
_coords = {}       # name -> [[x, y], ...] (the backend's own; None until the computed fallback is needed)


# ─────────────────────────────────────────────────────────────────────────────
# Loading
# ─────────────────────────────────────────────────────────────────────────────

def _fake_provider():
    global _provider
    if _provider is None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")   # some snapshots warn that they are "not typical"
            from qiskit_ibm_runtime.fake_provider import FakeProviderForBackendV2
            _provider = FakeProviderForBackendV2()
    return _provider


def get_backend(name: str):
    """The fake backend *name* (loaded once per process; the forkserver loads them all at start-up)."""
    if not is_device_name(name):
        raise SandboxError("VALIDATION_ERROR", f"Unknown device '{name}'.")
    backend = _backends.get(name)
    if backend is None:
        with _lock:
            backend = _backends.get(name)
            if backend is None:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    backend = _fake_provider().backend(name)
                    backend.target   # builds the Target now, not on the first transpile
                    _info[name] = _make_info(backend)
                    _coords[name] = _own_coords(backend)   # None: the fallback is computed on first use
                _backends[name] = backend
    return backend


def warm() -> None:
    """Load every curated backend (the forkserver does this once at start-up; see ``device_preload``)."""
    for name in DEVICE_NAMES:
        get_backend(name)


def _two_qubit_gate(target):
    """The native two-qubit gate's name (cx, ecr, cz …), or None."""
    for name in sorted(target.operation_names):
        if name in _NOT_GATES:
            continue
        op = target.operation_from_name(name)
        if not isinstance(op, type) and op.num_qubits == 2:
            return name
    return None


def native_gates(backend) -> list:
    return sorted(n for n in backend.target.operation_names if n not in _NOT_GATES)


def _snapshot_date(backend):
    try:
        return backend.properties().last_update_date.date().isoformat()
    except Exception:  # noqa: BLE001 — a snapshot without a date is still usable
        return None


def _family(backend):
    pt = (getattr(backend, "_conf_dict", None) or {}).get("processor_type")
    if isinstance(pt, dict) and pt.get("family"):
        return f"{pt['family']} r{pt['revision']}" if pt.get("revision") is not None else str(pt["family"])
    return None


def _make_info(backend) -> dict:
    info = {
        "name": backend.name,
        "numQubits": int(backend.num_qubits),
        "nativeGates": native_gates(backend),
        "twoQubitGate": _two_qubit_gate(backend.target),
    }
    date, family = _snapshot_date(backend), _family(backend)
    if date:
        info["snapshotDate"] = date
    if family:
        info["family"] = family
    return info


def device_info(name: str) -> dict:
    get_backend(name)
    return dict(_info[name])


def list_devices() -> list:
    """``GET /devices``: the curated list only, in the catalog's order."""
    return [device_info(name) for name in DEVICE_NAMES]


# ─────────────────────────────────────────────────────────────────────────────
# Coordinates for the map
# ─────────────────────────────────────────────────────────────────────────────

def _own_coords(backend):
    """The snapshot's own grid positions (``coords`` in the backend configuration), or None if absent or odd."""
    try:
        coords = (getattr(backend, "_conf_dict", None) or {}).get("coords")   # private, so guarded
        n = backend.num_qubits
        if (isinstance(coords, (list, tuple)) and len(coords) == n and all(
                isinstance(p, (list, tuple)) and len(p) == 2
                and all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in p)
                for p in coords)):
            return [[float(x), float(y)] for x, y in coords]
    except Exception:  # noqa: BLE001
        pass
    return None


def _spring_layout(backend):
    """A deterministic force-directed layout (the guarded fallback when a snapshot has no coordinates)."""
    import numpy as np

    n = backend.num_qubits
    edges = _edge_pairs(backend)
    rng = np.random.default_rng(7)
    pos = rng.random((n, 2)) * math.sqrt(n)
    k = 1.0
    for step in range(300):
        delta = pos[:, None, :] - pos[None, :, :]
        dist = np.maximum(np.linalg.norm(delta, axis=2), 0.01)
        force = (k * k / dist ** 2)[:, :, None] * delta          # repulsion between every pair
        for a, b in edges:                                        # attraction along edges
            d = pos[a] - pos[b]
            length = max(float(np.linalg.norm(d)), 0.01)
            pull = d * (length / k)
            force[a] -= pull
            force[b] += pull
        move = force.sum(axis=1)
        norm = np.maximum(np.linalg.norm(move, axis=1), 0.01)[:, None]
        temp = max(0.02, 1.0 * (1 - step / 300))
        pos += move / norm * np.minimum(norm, temp)
    pos -= pos.min(axis=0)
    span = max(float(pos.max()), 1e-9)
    pos = pos / span * (math.sqrt(n) * 1.5)
    return [[round(float(x), 2), round(float(y), 2)] for x, y in pos]


def coordinates(name: str) -> list:
    """Map positions, one ``[x, y]`` per physical qubit: the snapshot's own, else a computed layout (cached)."""
    backend = get_backend(name)
    if _coords.get(name) is None:
        _coords[name] = _own_coords(backend) or _spring_layout(backend)
    return _coords[name]


# ─────────────────────────────────────────────────────────────────────────────
# Chip data: edges, errors
# ─────────────────────────────────────────────────────────────────────────────

def _edge_pairs(backend) -> list:
    """The coupling map as undirected ``(a, b)`` pairs, a < b, sorted."""
    pairs = set()
    for a, b in backend.coupling_map.get_edges():
        pairs.add((min(a, b), max(a, b)))
    return sorted(pairs)


def _edge_error(backend, a: int, b: int):
    """The two-qubit error of the edge (the worse direction when both are calibrated), or None."""
    target = backend.target
    gate = _info[backend.name].get("twoQubitGate") if backend.name in _info else _two_qubit_gate(target)
    if gate is None:
        return None
    errors = []
    for pair in ((a, b), (b, a)):
        props = target[gate].get(pair)
        if props is not None and props.error is not None:
            errors.append(float(props.error))
    return max(errors) if errors else None


def _r(x, digits=4):
    return None if x is None else round(float(x), digits)


def _qubit_details(backend, physical: int) -> dict:
    target = backend.target
    out = {"physical": int(physical)}
    try:
        out["readoutError"] = _r(target["measure"][(physical,)].error)
    except Exception:  # noqa: BLE001
        out["readoutError"] = None
    try:
        props = target.qubit_properties[physical]
        out["t1Us"] = _r(props.t1 * 1e6, 1) if props.t1 else None
        out["t2Us"] = _r(props.t2 * 1e6, 1) if props.t2 else None
    except Exception:  # noqa: BLE001
        out["t1Us"] = out["t2Us"] = None
    return out


def _edge_details(backend, a: int, b: int) -> dict:
    error = _edge_error(backend, a, b)
    return {"a": int(a), "b": int(b), "error": _r(error), "unusable": error is not None and error >= UNUSABLE_ERROR}


# ─────────────────────────────────────────────────────────────────────────────
# Limits
# ─────────────────────────────────────────────────────────────────────────────

def check_program(qc, name: str, cap: int, what: str) -> None:
    """Qubit limits that need only the circuit and the device (raises ``LIMIT_EXCEEDED``)."""
    backend = get_backend(name)
    if qc.num_qubits > cap:
        raise SandboxError(
            "LIMIT_EXCEEDED",
            f"{what} on a device is limited to {cap} qubits (circuit has {qc.num_qubits}). "
            "Try fewer qubits or the Ideal simulator.")
    if qc.num_qubits > backend.num_qubits:
        raise SandboxError(
            "LIMIT_EXCEEDED",
            f"{name} has {backend.num_qubits} qubits; this circuit has {qc.num_qubits}. Pick a bigger device.")


def check_shots(shots: int) -> None:
    if shots > MAX_DEVICE_SHOTS:
        raise SandboxError("LIMIT_EXCEEDED", f"Device runs are limited to {MAX_DEVICE_SHOTS:,} shots (you asked for {shots:,}).")


# Noisy simulation cost on the container's 1 CPU, calibrated in V2-F5 (``v2f5_calibrate*.py``):
#   statevector (one noisy trajectory per shot):  shots × gates × (3 µs + 1.2e-8 s × 2^n)
#       measured 12 qubits 43–49 µs per gate-shot, 14 qubits ~180 µs
#   density matrix (noise applied exactly; shots only sample):  gates × (1 ms + 3.5e-9 s × 4^n)
#       measured 12 qubits ~53 ms per gate, 9 qubits ~1.6 ms
# The cheaper method is used (``plan_simulation``); the density matrix only up to DM_MAX_ACTIVE qubits
# (at 12 it already needs ~600 MB, and the container has 1 GB for up to 4 jobs).
SV_PER_GATE_SHOT_S = 3.0e-6
SV_PER_GATE_SHOT_PER_AMP_S = 1.2e-8
DM_PER_GATE_S = 1.0e-3
DM_PER_GATE_PER_ENTRY_S = 3.5e-9
DM_MAX_ACTIVE = 10
SIM_FLOOR_S = 0.1
SIM_BUDGET_S = 14.0                 # refuse above this estimate (the analysis timeout is 20 s)


def plan_simulation(size: int, active: int, shots: int):
    """``(method, estimated seconds)`` for noisy simulation of *size* gates on *active* qubits."""
    statevector = SIM_FLOOR_S + shots * size * (SV_PER_GATE_SHOT_S + SV_PER_GATE_SHOT_PER_AMP_S * 2 ** active)
    if active <= DM_MAX_ACTIVE:
        density = SIM_FLOOR_S + size * (DM_PER_GATE_S + DM_PER_GATE_PER_ENTRY_S * 4 ** active)
        if density < statevector:
            return "density_matrix", density
    return "statevector", statevector


def estimate_seconds(size: int, active: int, shots: int) -> float:
    """Estimated seconds of noisy simulation (the cheaper method)."""
    return plan_simulation(size, active, shots)[1]


def check_cost(routed, name: str, shots: int):
    """
    ``(active qubits, method)`` after the routed-width and cost guards (raises ``LIMIT_EXCEEDED``
    with a plain reason, before anything is simulated).
    """
    active = active_physical(routed)
    if len(active) > MAX_DEVICE_ACTIVE_QUBITS:
        raise SandboxError(
            "LIMIT_EXCEEDED",
            f"On {name} this circuit needs {len(active)} qubits after routing; the device-noise limit is "
            f"{MAX_DEVICE_ACTIVE_QUBITS}. Try fewer qubits or the Ideal simulator.")
    size = routed.circuit.size()
    method, seconds = plan_simulation(size, len(active), shots)
    if seconds > SIM_BUDGET_S:
        raise SandboxError(
            "LIMIT_EXCEEDED",
            f"On {name} this circuit has about {size:,} gates on {len(active)} qubits after routing: "
            f"{shots:,} shots would take about {seconds:.0f} s. Try fewer shots, gates or qubits, or the Ideal simulator.")
    return active, method


# ─────────────────────────────────────────────────────────────────────────────
# Routing
# ─────────────────────────────────────────────────────────────────────────────

class Routed:
    """A circuit transpiled for a device: ``circuit`` (as wide as the chip), ``swaps``, ``name``, ``num_program``."""

    def __init__(self, circuit, swaps: int, name: str, num_program: int):
        self.circuit = circuit
        self.swaps = swaps
        self.name = name
        self.num_program = num_program


def route(qc, name: str, level: int, seed: int) -> Routed:
    """Transpile *qc* for the device with the preset pass manager (real layout + routing + native gates)."""
    from qiskit.transpiler import generate_preset_pass_manager

    backend = get_backend(name)
    peak = [0]

    def watch(**kwargs):   # SWAPs are gates until translation: count the most the DAG ever held
        n = kwargs["dag"].count_ops().get("swap", 0)
        if n > peak[0]:
            peak[0] = n

    pm = generate_preset_pass_manager(optimization_level=level, backend=backend, seed_transpiler=seed)
    return Routed(pm.run(qc, callback=watch), peak[0], name, qc.num_qubits)


def ideal_baseline(qc, name: str, level: int, seed: int):
    """*qc* compiled for the device's native gates but with every qubit connected to every other (no routing)."""
    from qiskit.transpiler import generate_preset_pass_manager

    basis = [g for g in native_gates(get_backend(name)) if g != "id"]
    pm = generate_preset_pass_manager(optimization_level=level, basis_gates=basis, seed_transpiler=seed)
    return pm.run(qc)


def _layout_list(routed) -> list:
    """Virtual qubit i → the physical qubit it was placed on."""
    layout = getattr(routed.circuit, "layout", None)
    if layout is None:   # no layout stage ran: the program sits on the first qubits
        return list(range(routed.num_program))
    return [int(p) for p in layout.initial_index_layout(filter_ancillas=True)]


def has_control_flow(circuit) -> bool:
    return any(inst.operation.name in _CONTROL_FLOW for inst in circuit.data)


def active_physical(routed) -> list:
    """Sorted physical qubits that matter: the layout's, those any instruction touches, and any a final permutation moves."""
    circuit = routed.circuit
    active = set(_layout_list(routed))
    for inst in circuit.data:
        if inst.operation.name != "barrier":
            active.update(circuit.find_bit(q).index for q in inst.qubits)
    layout = getattr(circuit, "layout", None)
    final = getattr(layout, "final_layout", None) if layout is not None else None
    if final is not None:
        try:
            for q, p in final.get_virtual_bits().items():
                i = circuit.find_bit(q).index
                if i != p:
                    active.update((i, int(p)))
        except Exception:  # noqa: BLE001 — a layout we cannot read adds nothing
            pass
    return sorted(active)


def compact(routed, active=None):
    """
    The routed circuit rebuilt on its active qubits only (qubit ``i`` = ``active[i]``), carrying a
    transpile layout re-indexed the same way, so ``equivalence`` can compare it with the program.
    Classical bits and registers are kept as they are. Needs a circuit without control flow.
    """
    from qiskit import QuantumCircuit
    from qiskit.circuit import CircuitInstruction
    from qiskit.transpiler.layout import Layout, TranspileLayout

    circuit = routed.circuit
    active = list(active if active is not None else active_physical(routed))
    index = {p: i for i, p in enumerate(active)}
    out = QuantumCircuit(len(active), name=circuit.name, global_phase=circuit.global_phase)
    out.add_bits(circuit.clbits)
    for creg in circuit.cregs:
        out.add_register(creg)
    for inst in circuit.data:
        positions = [circuit.find_bit(q).index for q in inst.qubits]
        if inst.operation.name == "barrier":
            positions = [p for p in positions if p in index]
            if not positions:
                continue
            out.barrier(*[out.qubits[index[p]] for p in positions])
            continue
        out._append(CircuitInstruction(inst.operation, tuple(out.qubits[index[p]] for p in positions), inst.clbits))

    tl = getattr(circuit, "layout", None)
    if tl is not None:
        initial = {v: index[p] for v, p in tl.initial_layout.get_virtual_bits().items() if p in index}
        kept = sorted((pos, q) for q, pos in tl.input_qubit_mapping.items() if q in initial)
        final = None
        if tl.final_layout is not None:
            moved = {}
            for q, p in tl.final_layout.get_virtual_bits().items():
                i = circuit.find_bit(q).index
                if i in index:
                    if p not in index:
                        raise SandboxError("UNSUPPORTED_CIRCUIT", "A qubit permutation leaves the active qubits.")
                    moved[out.qubits[index[i]]] = index[p]
            final = Layout(moved)
        out._layout = TranspileLayout(
            Layout(initial), {q: i for i, (_, q) in enumerate(kept)}, final,
            _input_qubit_count=tl._input_qubit_count, _output_qubit_list=list(out.qubits))
    return out


# ─────────────────────────────────────────────────────────────────────────────
# The result extras: device, map, details
# ─────────────────────────────────────────────────────────────────────────────

def _used_edges(routed) -> list:
    """Coupling-map edges (a < b) on which the routed circuit runs a two-qubit gate."""
    circuit = routed.circuit
    used = set()
    for inst in circuit.data:
        if inst.operation.name in _NOT_GATES or inst.operation.name == "barrier":
            continue
        if len(inst.qubits) == 2:
            a, b = (circuit.find_bit(q).index for q in inst.qubits)
            used.add((min(a, b), max(a, b)))
    return sorted(used)


def _non_adjacent(baseline, layout, backend) -> list:
    """Program-qubit pairs that interact in *baseline* (all-to-all) but sit on unconnected physical qubits."""
    edges = set(_edge_pairs(backend))
    count = Counter()
    for inst in baseline.data:
        if len(inst.qubits) == 2 and inst.operation.name not in _NOT_GATES and inst.operation.name != "barrier":
            i, j = (baseline.find_bit(q).index for q in inst.qubits)
            if i < len(layout) and j < len(layout):
                a, b = layout[i], layout[j]
                if (min(a, b), max(a, b)) not in edges:
                    count[(min(i, j), max(i, j))] += 1
    ranked = sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))
    return [[a, b] for (a, b), _ in ranked[:MAX_NON_ADJACENT_PAIRS]]


def report(qc, routed, baseline, name: str) -> dict:
    """``{ device, map, details }`` for a routed circuit (*baseline*: ``ideal_baseline`` of the same circuit)."""
    backend = get_backend(name)
    circuit = routed.circuit
    layout = _layout_list(routed)
    active = active_physical(routed)
    used_edges = _used_edges(routed)
    info = _info[name]

    device = {
        "name": name,
        "numQubits": info["numQubits"],
        "layout": layout,
        "swaps": int(routed.swaps),
        "depth": int(circuit.depth()),
        "idealDepth": int(baseline.depth()),
        "nativeOps": ops_dict(circuit),
        "summary": {
            "swaps": int(routed.swaps),
            "idealDepth": int(baseline.depth()),
            "deviceDepth": int(circuit.depth()),
            "idealTwoQubitGates": two_qubit_count(baseline),
            "deviceTwoQubitGates": two_qubit_count(circuit),
            "idealGates": gate_count(baseline),
            "deviceGates": gate_count(circuit),
            "nonAdjacentPairs": _non_adjacent(baseline, layout, backend),
        },
    }
    coords = coordinates(name)
    edges = []
    for a, b in _edge_pairs(backend):
        error = _edge_error(backend, a, b)
        edges.append([a, b, 1 if error is not None and error >= UNUSABLE_ERROR else 0])
    map_data = {
        "qubits": [{"id": i, "x": coords[i][0], "y": coords[i][1]} for i in range(backend.num_qubits)],
        "edges": edges,
        "used": {"qubits": active, "edges": [[a, b] for a, b in used_edges]},
    }
    details = {
        "device": {k: info[k] for k in ("name", "numQubits", "family", "snapshotDate", "twoQubitGate") if k in info},
        "nativeGates": info["nativeGates"],
        "layout": [{"virtual": v, **_qubit_details(backend, p)} for v, p in enumerate(layout)],
        "activeQubits": [_qubit_details(backend, p) for p in active],
        "edges": [_edge_details(backend, a, b) for a, b in used_edges],
    }
    return {"device": device, "map": map_data, "details": details}


# ─────────────────────────────────────────────────────────────────────────────
# The noise model of the chip, for its active qubits only
# ─────────────────────────────────────────────────────────────────────────────

def _compact_target(backend, active: list):
    """A ``Target`` holding only *active* qubits (renumbered 0…k-1) with the chip's gate and readout properties."""
    from qiskit.transpiler import Target

    src = backend.target
    index = {p: i for i, p in enumerate(active)}
    sub = Target(num_qubits=len(active), dt=src.dt,
                 qubit_properties=[src.qubit_properties[p] for p in active] if src.qubit_properties else None)
    for name in src.operation_names:
        if name in _NOT_GATES - {"measure", "reset", "delay"} or name == "barrier":
            continue
        op = src.operation_from_name(name)
        if isinstance(op, type):   # a variadic class (control flow): not needed for noise
            continue
        props = {}
        for qargs, inst_props in src[name].items():
            if qargs is not None and all(q in index for q in qargs):
                props[tuple(index[q] for q in qargs)] = inst_props
        if props:
            sub.add_instruction(op, props)
    return sub


def noise_model(name: str, active: list):
    """Aer ``NoiseModel`` from the chip's measured errors on *active* (compact numbering)."""
    from qiskit.providers import BackendV2, Options
    from qiskit_aer.noise import NoiseModel

    target = _compact_target(get_backend(name), active)

    class _Compact(BackendV2):
        """Just enough backend for ``NoiseModel.from_backend``: a name and a Target."""

        def __init__(self):
            super().__init__(name=f"{name}-active")
            self._t = target

        @property
        def target(self):
            return self._t

        @property
        def max_circuits(self):
            return None

        @classmethod
        def _default_options(cls):
            return Options()

        def run(self, *args, **kwargs):
            raise NotImplementedError

    return NoiseModel.from_backend(_Compact())
