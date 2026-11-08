"""
sandbox — shared helpers for the qiskit-runner subprocess scripts
==================================================================

Used by ``circuit_extractor.py`` (``/extract``) and ``circuit_analyzer.py``
(``/simulate``, ``/statevector``, ``/noise``, ``/optimize``). Both run in a
short-lived job process forked from the warm pool (``pool.py`` / ``job.py``),
or as standalone scripts for debugging; nothing here is imported by the Flask
process itself.

Responsibilities
----------------
- ``isolate_stdio()``   in a job process: point fd 0/1 at /dev/null and fd 2
  at the parent's pipe, so user output (Python *and* C level) reaches nothing.
- ``protect_stdout()``  standalone scripts: keep user ``print()`` output out
  of the JSON channel on stdout.
- ``run_user_code()``   execute the user's source in a fresh namespace and turn
  every failure into a ``SandboxError`` with a machine-readable code.
- ``find_circuits()`` / ``get_circuit()``  locate ``QuantumCircuit`` variables.
- ``circuit_stats()``   the metric definitions from spec §3 / §12.3.
- ``install_line_tracking()`` / ``instruction_lines()``  the source line that
  produced each instruction (V2 spec §3, "GB"); see the section below.
"""

import functools
import io
import os
import sys
import traceback
import weakref
from contextlib import redirect_stderr, redirect_stdout

from qiskit import QuantumCircuit
from qiskit.circuit import ControlFlowOp
from qiskit.circuit.quantumcircuit import _OuterCircuitScopeInterface

USER_FILENAME = "<user_code>"

# Operations that are not counted as "gates" (spec §3, Monitor "Gates")
NON_GATE_OPS = {"measure", "barrier", "reset", "delay"}


class SandboxError(Exception):
    """A failure with an error code from spec §12.2."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# ─────────────────────────────────────────────────────────────────────────────
# Output channel
# ─────────────────────────────────────────────────────────────────────────────

def isolate_stdio(stderr_fd: int):
    """
    fd-level output protection for a job process (``job.py``).

    The JSON result travels through its own pipe, so fd 1 has no reader:
    point fd 0 and fd 1 at /dev/null, so nothing the user code does, including
    writes from C extensions or ``os.write(1, …)``, reaches anything. fd 2
    becomes *stderr_fd*, the parent's pipe, so crashes still reach ``app.py``
    for diagnostics (as with the V1 subprocess) instead of the container log.
    """
    sys.stdout.flush()
    sys.stderr.flush()
    devnull = os.open(os.devnull, os.O_RDWR)
    os.dup2(devnull, 0)
    os.dup2(devnull, 1)
    os.close(devnull)
    os.dup2(stderr_fd, 2)


def protect_stdout():
    """
    Reserve the process's real stdout for the JSON result.

    Duplicates fd 1 to a private descriptor, then points fd 1 at /dev/null so
    nothing the user code does, including writes from C extensions or
    ``os.write(1, …)``, can corrupt the JSON. fd 2 is left alone so crashes of
    the script itself still reach ``app.py`` for diagnostics. Returns a text
    file object for the JSON result.
    """
    sys.stdout.flush()
    json_fd = os.dup(1)
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, 1)
    os.close(devnull)
    return os.fdopen(json_fd, "w", encoding="utf-8")


# ─────────────────────────────────────────────────────────────────────────────
# Code execution
# ─────────────────────────────────────────────────────────────────────────────

def _user_lineno(exc: BaseException):
    """Line number of the last traceback frame that belongs to the user code."""
    lineno = None
    for frame, line in traceback.walk_tb(exc.__traceback__):
        if frame.f_code.co_filename == USER_FILENAME:
            lineno = line
    return lineno


def run_user_code(code: str, track_lines: bool = False) -> dict:
    """
    Execute *code* in a fresh namespace and return that namespace.

    Python-level stdout/stderr are discarded (writing them to a buffer would
    let a print loop exhaust memory). Raises ``SandboxError("EXECUTION_ERROR")``
    for syntax errors, exceptions and ``exit()``.

    ``track_lines=True`` records the source line of every instruction the code
    adds to a circuit (``install_line_tracking()``), for ``instruction_lines()``.
    Only the job process that runs this request is patched.
    """
    try:
        compiled = compile(code, USER_FILENAME, "exec")
    except SyntaxError as exc:
        where = f" (line {exc.lineno})" if exc.lineno else ""
        raise SandboxError("EXECUTION_ERROR", f"SyntaxError: {exc.msg}{where}") from None
    except ValueError as exc:  # e.g. source contains null bytes
        raise SandboxError("EXECUTION_ERROR", f"ValueError: {exc}") from None

    if track_lines:
        install_line_tracking()

    namespace: dict = {}
    sink = open(os.devnull, "w", encoding="utf-8")
    try:
        with redirect_stdout(sink), redirect_stderr(sink):
            exec(compiled, namespace)  # noqa: S102 — isolation is the subprocess + container
    except SystemExit:
        raise SandboxError("EXECUTION_ERROR", "Code called exit()") from None
    except BaseException as exc:  # noqa: BLE001 — KeyboardInterrupt etc. are user errors too
        lineno = _user_lineno(exc)
        where = f" (line {lineno})" if lineno is not None else ""
        raise SandboxError("EXECUTION_ERROR", f"{type(exc).__name__}: {exc}{where}") from None
    finally:
        sink.close()
    return namespace


# ─────────────────────────────────────────────────────────────────────────────
# Source-line instrumentation (V2 spec §3, "GB")
# ─────────────────────────────────────────────────────────────────────────────
#
# Where instructions enter a circuit in Qiskit 2.6.2 (verified against the
# installed qiskit/circuit/quantumcircuit.py and library/blueprintcircuit.py):
#
# - QuantumCircuit._append is the choke point for single instructions. Every
#   gate method (h, cx, … through _append_standard_gate), append() (measure,
#   barrier, reset, initialize, unitary, a sub-circuit as one instruction…),
#   the control-flow methods (if_test, for_loop, …: the op is appended when
#   the `with` block exits, or at once in the non-builder form) and the
#   internal fast paths (inverse(), library builders) all end in it, via
#   _OuterCircuitScopeInterface.append. Gates inside a control-flow `with`
#   block go to the builder's own scope: the block is one instruction of the
#   outer circuit, attributed to its `with` line.
# - _OuterCircuitScopeInterface.extend: compose() of a QuantumCircuit copies
#   the instructions in bulk (CircuitData.native_extend), bypassing _append.
# - QuantumCircuit._pop_previous_instruction_in_scope: an `else_` block takes
#   the finished if-op out again and appends the combined if/else op when it
#   exits; the combined op keeps the `if_test` line.
# - Everything else assigns or edits `_data` directly: copy(), deepcopy,
#   from_circuit_data() (used by transpile() and the Rust-built library
#   functions), the `data` setter, edits through qc.data, BlueprintCircuit
#   rebuilds. copy() and deepcopy copy the record; a library-built circuit
#   whose instructions were never seen takes the line that built it; any
#   other unseen change is found by comparing the record with the data
#   (_resync), and what cannot be matched becomes None.
#
# The record lives in a side table keyed by id() (QuantumCircuit is not
# hashable) and checked through a weakref, so nothing is added to the
# circuits themselves. Every hook calls the original first and returns its
# result unchanged; a failure inside the tracking switches it off (all lines
# become None) and never reaches the user code.

_TRACKS: dict = {}            # id(circuit) -> _Track
_ORIG: dict = {}              # the patched Qiskit methods
_ORIGINS_1: dict = {}         # line -> (line, (line,)), shared, so a loop allocates nothing
_ORIGINS_N: dict = {}         # callLines tuple -> (line, callLines), shared
_TRACKING = {"installed": False, "failed": False}
_NO_CIRCUIT = object()
_MAX_CALL_LINES = 16          # callLines longer than this keep the innermost and outermost 8
_MAX_RESYNCS = 64             # per circuit; beyond this its lines are given up (all None)


class _Track:
    """The origin of each instruction of one circuit, parallel to its ``_data``."""

    __slots__ = ("ref", "names", "origins", "library", "created", "resyncs", "broken", "popped")

    def __init__(self, ref):
        self.ref = ref
        self.names: list = []       # instruction names, to check the record against the data
        self.origins: list = []     # (line, callLines) or None, per instruction
        self.library = False        # created by library code rather than by user code
        self.created = None         # (line, callLines) of the user code that created it
        self.resyncs = 0
        self.broken = False
        self.popped = None          # (name, origin) of an instruction an `else_` block took out


def _forget(ref, key):
    track = _TRACKS.get(key)
    if track is not None and track.ref is ref:
        del _TRACKS[key]


def _new_track(qc) -> _Track:
    key = id(qc)
    track = _Track(weakref.ref(qc, lambda ref, key=key: _forget(ref, key)))
    _TRACKS[key] = track
    return track


def _get_track(qc, create=True):
    track = _TRACKS.get(id(qc))
    if track is not None and track.ref() is qc:
        return track
    return _new_track(qc) if create else None


def _tracking_failed():
    _TRACKING["failed"] = True


def _origin(frame, circuit=_NO_CIRCUIT):
    """
    ``(line, callLines)`` of the user code running at *frame* (walking outwards),
    innermost first; ``None`` when no user code is on the stack. Instructions
    that a library circuit builds for itself (``BlueprintCircuit._build``, which
    runs lazily, often long after the circuit was created) take the line that
    created *circuit*.
    """
    first = None
    more = None
    f = frame
    while f is not None:
        code = f.f_code
        if code is _STOP_CODE:
            break
        if code.co_filename == USER_FILENAME:
            lineno = f.f_lineno
            if lineno is not None:
                if first is None:
                    first = lineno
                elif more is None:
                    more = [first, lineno]
                else:
                    more.append(lineno)
        elif (first is None and code.co_name == "_build" and circuit is not _NO_CIRCUIT
              and f.f_locals.get("self") is circuit):
            track = _get_track(circuit, create=False)
            return track.created if track is not None else None
        f = f.f_back
    if first is None:
        return None
    if more is None:
        origin = _ORIGINS_1.get(first)
        if origin is None:
            origin = _ORIGINS_1[first] = (first, (first,))
        return origin
    if len(more) > _MAX_CALL_LINES:
        half = _MAX_CALL_LINES // 2
        more = more[:half] + more[-half:]
    key = tuple(more)
    origin = _ORIGINS_N.get(key)
    if origin is None:
        origin = _ORIGINS_N[key] = (first, key)
    return origin


def _resync(track: _Track, actual: list):
    """
    Re-align the record with *actual*, the instruction names now in the circuit,
    after a change the hooks did not see: keep the longest matching prefix and
    suffix, mark the rest unknown (None).
    """
    track.resyncs += 1
    if track.resyncs > _MAX_RESYNCS:
        track.broken = True
        track.names, track.origins = [], []
        return
    old = track.names
    if not old and track.library:
        # Built in bulk by library code (transpile(), Rust-built library circuits).
        track.names = list(actual)
        track.origins = [track.created] * len(actual)
        return
    n, m = len(old), len(actual)
    limit = min(n, m)
    prefix = 0
    while prefix < limit and old[prefix] == actual[prefix]:
        prefix += 1
    suffix = 0
    while suffix < limit - prefix and old[n - 1 - suffix] == actual[m - 1 - suffix]:
        suffix += 1
    track.origins = track.origins[:prefix] + [None] * (m - prefix - suffix) + track.origins[n - suffix:]
    track.names = list(actual)


def _sync(track: _Track, qc):
    if not track.broken:
        actual = [inst.name for inst in qc._data]
        if actual != track.names:
            _resync(track, actual)


def _record(qc, before: int, names, frame):
    """*names* were just appended to *qc*, which held *before* instructions."""
    track = _TRACKS.get(id(qc))
    if track is None or track.ref() is not qc:
        track = _new_track(qc)
    if track.broken:
        return
    if len(track.names) != before:
        _resync(track, [inst.name for inst in qc._data[:before]])
        if track.broken:
            return
    if track.popped is not None:
        popped, track.popped = track.popped, None
        if len(names) == 1 and names[0] == popped[0]:
            origin = popped[1]      # the if/else op replacing the if-op it was built from
        else:
            origin = _origin(frame, qc)
    else:
        origin = _origin(frame, qc)
    if len(names) == 1:
        track.names.append(names[0])
        track.origins.append(origin)
    else:
        track.names.extend(names)
        track.origins.extend([origin] * len(names))


def _tracked_append(self, instruction, qargs=(), cargs=(), *, _standard_gate=False):
    before = len(self._data)
    out = _orig_append(self, instruction, qargs, cargs, _standard_gate=_standard_gate)
    if not _TRACKING["failed"]:
        try:
            track = _TRACKS.get(id(self))
            if (track is not None and track.ref() is self and len(track.names) == before
                    and not track.broken and track.popped is None):
                # The common case, kept inline: the record is in step with the data.
                track.names.append(instruction.name)
                track.origins.append(_origin(sys._getframe(1), self))
            else:
                _record(self, before, (instruction.name,), sys._getframe(1))
        except Exception:  # noqa: BLE001 — never let tracking break the user code
            _tracking_failed()
    return out


def _tracked_extend(self, data, qubits=None, clbits=None):
    qc = self.circuit
    before = len(qc._data)
    out = _ORIG["extend"](self, data, qubits, clbits)
    if not _TRACKING["failed"]:
        try:
            _record(qc, before, [inst.name for inst in qc._data[before:]], sys._getframe(1))
        except Exception:  # noqa: BLE001
            _tracking_failed()
    return out


def _tracked_pop(self):
    in_scope = bool(self._control_flow_scopes)
    before = len(self._data)
    out = _ORIG["pop"](self)
    if not in_scope and not _TRACKING["failed"]:
        try:
            track = _get_track(self, create=False)
            if track is not None and not track.broken and before and len(track.names) == before:
                track.names.pop()
                track.popped = (out.name, track.origins.pop())
        except Exception:  # noqa: BLE001
            _tracking_failed()
    return out


def _tracked_init(self, *args, **kwargs):
    _ORIG["init"](self, *args, **kwargs)
    if not _TRACKING["failed"]:
        try:
            track = _new_track(self)
            # Skip the constructor chain (QFT.__init__ → BlueprintCircuit.__init__ …),
            # then: was the circuit created by user code or by a library function?
            f = sys._getframe(1)
            while f is not None and f.f_code.co_name == "__init__" and f.f_code.co_filename != USER_FILENAME:
                f = f.f_back
            if f is not None and f.f_code.co_filename != USER_FILENAME:
                track.library = True
                track.created = _origin(f)
        except Exception:  # noqa: BLE001
            _tracking_failed()


def _copying(orig):
    """Wrap copy() / __deepcopy__ so the copy starts with the original's record."""
    @functools.wraps(orig)
    def wrapper(self, *args, **kwargs):
        out = orig(self, *args, **kwargs)
        if not _TRACKING["failed"]:
            try:
                src = _get_track(self, create=False)
                if src is not None and isinstance(out, QuantumCircuit) and out is not self:
                    dst = _new_track(out)
                    dst.names, dst.origins = list(src.names), list(src.origins)
                    dst.library, dst.created = src.library, src.created
                    dst.resyncs, dst.broken = src.resyncs, src.broken
            except Exception:  # noqa: BLE001
                _tracking_failed()
        return out
    return wrapper


def _tracked_compose(self, other, qubits=None, clbits=None, front=False, inplace=False, wrap=False, **kwargs):
    """
    ``compose(front=True)`` clears the circuit and re-adds its old instructions
    after the new ones; without this they would all take the compose line.
    """
    orig = _ORIG["compose"]
    if not front or _TRACKING["failed"]:
        return orig(self, other, qubits, clbits, front, inplace, wrap, **kwargs)
    kept = None
    try:
        track = _get_track(self)
        _sync(track, self)
        kept = (list(track.names), list(track.origins), track.broken)
    except Exception:  # noqa: BLE001
        _tracking_failed()
    out = orig(self, other, qubits, clbits, front, inplace, wrap, **kwargs)
    if kept is not None and not _TRACKING["failed"]:
        try:
            old_names, old_origins, broken = kept
            dest = self if inplace else out
            names = [inst.name for inst in dest._data]
            added = len(names) - len(old_names)
            if not broken and added >= 0 and names[added:] == old_names:
                track = _get_track(dest)
                track.names = names
                track.origins = [_origin(sys._getframe(1), dest)] * added + old_origins
        except Exception:  # noqa: BLE001
            _tracking_failed()
    return out


def install_line_tracking():
    """Patch Qiskit (in this job process only) to record each instruction's source line."""
    if _TRACKING["installed"]:
        return
    _TRACKING["installed"] = True
    # Look everything up before patching anything: if this Qiskit lacks one of
    # these internals, nothing is patched and every line is None.
    try:
        _ORIG["append"] = QuantumCircuit._append
        _ORIG["extend"] = _OuterCircuitScopeInterface.extend
        _ORIG["init"] = QuantumCircuit.__init__
        _ORIG["compose"] = QuantumCircuit.compose
        _ORIG["pop"] = QuantumCircuit._pop_previous_instruction_in_scope
        copiers = [(QuantumCircuit, "copy"), (QuantumCircuit, "__deepcopy__")]
        try:
            from qiskit.circuit.library.blueprintcircuit import BlueprintCircuit
            copiers.append((BlueprintCircuit, "copy"))
        except ImportError:
            pass
        copy_origs = [(cls, name, getattr(cls, name)) for cls, name in copiers]
    except (AttributeError, ImportError):
        _tracking_failed()
        return
    global _orig_append
    _orig_append = _ORIG["append"]
    QuantumCircuit._append = functools.wraps(_ORIG["append"])(_tracked_append)
    _OuterCircuitScopeInterface.extend = functools.wraps(_ORIG["extend"])(_tracked_extend)
    QuantumCircuit.__init__ = functools.wraps(_ORIG["init"])(_tracked_init)
    QuantumCircuit.compose = functools.wraps(_ORIG["compose"])(_tracked_compose)
    QuantumCircuit._pop_previous_instruction_in_scope = functools.wraps(_ORIG["pop"])(_tracked_pop)
    for cls, name, orig in copy_origs:
        setattr(cls, name, _copying(orig))


def instruction_lines(qc) -> list:
    """
    ``lines`` for /extract: one ``{"line", "callLines"}`` per instruction of
    ``qc.data`` (``callLines``: every ``<user_code>`` frame, innermost first, so
    ``callLines[0] == line``), or ``None`` where the origin is unknown.
    """
    n = len(qc.data)  # builds a BlueprintCircuit; its instructions take its creation line
    track = _get_track(qc, create=False)
    if track is None or _TRACKING["failed"]:
        return [None] * n
    _sync(track, qc)
    if track.broken or len(track.origins) != n:
        return [None] * n
    return [None if o is None else {"line": o[0], "callLines": list(o[1])} for o in track.origins]


_STOP_CODE = run_user_code.__code__   # frames outside this one are never user code
_orig_append = None                   # QuantumCircuit._append before install_line_tracking()


# ─────────────────────────────────────────────────────────────────────────────
# Circuit lookup
# ─────────────────────────────────────────────────────────────────────────────

def find_circuits(ns: dict) -> list:
    """``(name, circuit)`` pairs in definition order; names starting with ``_`` are skipped."""
    return [
        (name, value)
        for name, value in ns.items()
        if not name.startswith("_") and isinstance(value, QuantumCircuit)
    ]


def get_circuit(ns: dict, name: str) -> QuantumCircuit:
    value = ns.get(name)
    if not isinstance(value, QuantumCircuit):
        raise SandboxError(
            "CIRCUIT_NOT_FOUND",
            f"Circuit '{name}' not found. The code ran, but '{name}' is not a QuantumCircuit.",
        )
    return value


# ─────────────────────────────────────────────────────────────────────────────
# Metrics
# ─────────────────────────────────────────────────────────────────────────────

def contains_op(qc: QuantumCircuit, names) -> bool:
    """True if any instruction (including inside control-flow blocks) is named in *names*."""
    for inst in qc.data:
        op = inst.operation
        if op.name in names:
            return True
        if isinstance(op, ControlFlowOp):
            if any(contains_op(block, names) for block in op.blocks):
                return True
    return False


def has_control_flow(qc: QuantumCircuit) -> bool:
    return any(isinstance(inst.operation, ControlFlowOp) for inst in qc.data)


def gate_count(qc: QuantumCircuit) -> int:
    return sum(1 for inst in qc.data if inst.operation.name not in NON_GATE_OPS)


def two_qubit_count(qc: QuantumCircuit) -> int:
    return sum(
        1 for inst in qc.data
        if len(inst.qubits) == 2 and inst.operation.name != "barrier"
    )


def ops_dict(qc: QuantumCircuit) -> dict:
    return {str(k): int(v) for k, v in qc.count_ops().items()}


def circuit_stats(qc: QuantumCircuit) -> dict:
    """Metric definitions exactly as spec §3 / §12.3."""
    ops = ops_dict(qc)

    used = set()
    for inst in qc.data:
        if inst.operation.name == "barrier":
            continue
        for q in inst.qubits:
            used.add(qc.find_bit(q).index)

    return {
        "depth": int(qc.depth()),
        "gates": gate_count(qc),
        "tCount": ops.get("t", 0) + ops.get("tdg", 0),
        "twoQubitGates": two_qubit_count(qc),
        "ops": ops,
        "unusedQubits": [i for i in range(qc.num_qubits) if i not in used],
        "hasMeasurements": contains_op(qc, {"measure"}),
        "numClbits": int(qc.num_clbits),
    }
