"""
device_catalog — which fake IBM devices the runner offers, and their limits (V2 spec §8, "F5")
==============================================================================================

Plain data, no imports of Qiskit: ``app.py`` (the Flask process, which never imports
Qiskit) validates ``target`` against it, and ``devices.py`` / ``device_preload.py`` load
the backends it names.

The five devices (decided with the master chat, V2 spec §8.1; each is a local snapshot of a
real chip from ``qiskit_ibm_runtime.fake_provider``: no IBM account, no network):

- a small 5-qubit chip,
- a 7-qubit H-shaped Falcon,
- a 27-qubit Falcon,
- a 127-qubit Eagle (ECR gate),
- a 156-qubit Heron (CZ gate).
"""

DEVICE_NAMES = (
    "fake_manila",      # 5 qubits, Falcon r5.11L, line, cx
    "fake_perth",       # 7 qubits, Falcon, H shape, cx
    "fake_hanoi",       # 27 qubits, Falcon r5.11, heavy-hex, cx
    "fake_brisbane",    # 127 qubits, Eagle r3, heavy-hex, ecr
    "fake_fez",         # 156 qubits, Heron r2, heavy-hex, cz
)

# Caps with a device target (F5-3, revised after the Phase 0 spike, V2 spec §8.1).
# Noisy simulation costs shots × gates × 2^(active qubits) on 1 CPU: GHZ-15 took ~20 s.
MAX_DEVICE_PROGRAM_QUBITS = 10   # Simulation and Noise: qubits in the user's circuit
MAX_DEVICE_ACTIVE_QUBITS = 14    # Simulation and Noise: physical qubits the routed circuit touches
MAX_DEVICE_SHOTS = 2000          # Simulation and Noise
MAX_DEVICE_OPTIMIZE_QUBITS = 15  # Optimize routes only (no simulation), so it is cheap

# An edge whose two-qubit error is at least this was unusable when the snapshot was taken.
UNUSABLE_ERROR = 0.999


def is_device_name(name) -> bool:
    return isinstance(name, str) and name in DEVICE_NAMES
