"""
pool — warm job pool for the qiskit-runner (V2 spec §2.2)
=========================================================

Execution model
---------------
- One **forkserver** (multiprocessing's "forkserver" start method) per Flask
  process. It imports ``PRELOAD_MODULES`` once, at start-up.
- Every job runs in a **brand-new process forked from it** (copy-on-write, so
  it is ready in milliseconds), which runs ``job.run`` and exits. A process is
  never reused, so user code cannot leak state into the next request.
- At most ``max_jobs`` jobs run at once (a ``BoundedSemaphore``). A request
  waits up to ``wait_s`` for a slot, then ``run()`` raises ``RunnerBusy``.
- The parent reads the child's result pipe *before* waiting for its exit (a
  large result cannot deadlock), enforces the timeout, and always ends a job
  by killing the child's whole process group (``os.killpg``), which also
  removes anything the user code spawned.
- If the forkserver dies, ``Process.start()`` starts a new one for the next
  job. Jobs in flight at that moment fail (``Outcome.pool_lost``).

Two lanes (V2-F5)
-----------------
The fake IBM devices (``qiskit_ibm_runtime.fake_provider``, ~110 MB once loaded) are **not** in the
forkserver above: measured, a forkserver that holds them makes every fork ~3.6 ms slower and every
``/extract`` job ~7 ms slower (13 → 20 ms), because a fork copies the address space. Device jobs use a
second, **device lane**: its own ``ForkServer`` that preloads the same modules plus ``device_preload``
(the devices), started on the first device job and kept running. Both lanes share the job slots and
the timeout rules; the device lane has its own, smaller cap on concurrent jobs (``max_device_jobs``).
Until a device is used, the runner's idle memory is the lean lane's alone.

Since V2-T **every analysis job uses the device lane** (``app.py``), and ``warm_up()`` starts it at boot,
so only ``/extract`` forks from the lean lane. Why: qiskit-ibm-runtime registers transpiler stage
plugins, so the first ``transpile()`` in a process imports the whole package (~1.1 s) while stevedore
loads them; every ideal ``/simulate``, ``/noise``, ``/optimize`` and ``/equivalence`` job paid that
(Bell ``/simulate`` 1.19 s). The device lane already has it imported. Measured (1 CPU): Bell
``/simulate`` 1187 → 122 ms, ``/noise`` GHZ-10 1847 → 236 ms, ``/extract`` unchanged at 14 ms
(preloading the package into the lean lane instead cost +6 ms per ``/extract``), idle 257 MiB.
``max_device_jobs`` therefore bounds all analysis jobs (default: the same as ``max_jobs``).

Fork bombs and the pids cap (V2-T)
----------------------------------
The container's pids cgroup (docker-compose ``pids: 256``) caps processes + threads. A job that
fork-bombs fills it, and then *nothing* in the container can fork or start a thread. So:

- ``run()`` checks the cgroup's headroom first (``pids.max`` − ``pids.current``): below
  ``PIDS_HEADROOM`` it refuses at once with ``RunnerBusy`` (503) instead of asking the forkserver to
  fork, which would fail with EAGAIN and take the forkserver down. A job that fails to start while
  the headroom is low is reported the same way (``Outcome.busy``).
- Job processes run under ``SCHED_IDLE`` (``job.py``), so a bomb's spinning children cannot starve
  the request threads of the 1 CPU: ``/health`` and the refusals above still answer at once.
- The timeout kills the job's process group. Children that called ``os.setsid()`` have left that
  group, so the **stray sweeper** (a thread started with the pool) finishes the job: after every job
  (and every 10 s) it kills each process whose ancestry no longer leads to this worker process —
  orphans re-parented to PID 1, the gunicorn master. It only runs when this process is the
  container's single gunicorn worker (PID 1 is gunicorn and our parent), never on a host.
- ``gunicorn_conf.py`` starts all request threads when the worker starts, so a full pids cgroup
  cannot stop gunicorn from taking a connection.

Thread safety: ``run()`` is called from gunicorn's request threads.
"""

import io
import json
import logging
import multiprocessing
import os
import selectors
import signal
import threading
import time
from dataclasses import dataclass
from multiprocessing import connection as mp_connection
from multiprocessing import context as mp_context
from multiprocessing import forkserver as mp_forkserver
from multiprocessing import popen_forkserver, spawn as mp_spawn, util as mp_util
from multiprocessing import reduction as mp_reduction

import job

log = logging.getLogger("gunicorn.error")

# Imported once by the forkserver and inherited by every job process. Keep
# this the only list.
# "sandbox", "diagnostics" (V2-F3) and "binding" (V2-F4) are the runner's own modules that every
# /extract job needs: importing them once here keeps the diagnostics' import
# cost (~0.5 ms) out of each request. Importing them patches nothing; the line
# tracking is only installed inside a job (sandbox.install_line_tracking).
PRELOAD_MODULES = (
    "qiskit",
    "qiskit_aer",
    "qiskit.quantum_info",
    "qiskit.transpiler",
    "numpy",
    "sandbox",
    "diagnostics",
    "binding",   # V2-F4: /extract lists each circuit's parameters through it
)

# What the device lane's forkserver preloads (V2-F5): the same, plus `device_preload`, which imports
# qiskit_ibm_runtime.fake_provider and loads the 5 curated fake devices (~110 MB, shared copy-on-write
# by the device jobs). It never fails the forkserver: devices.py loads lazily if this could not.
DEVICE_PRELOAD_MODULES = PRELOAD_MODULES + ("device_preload",)

STDERR_TAIL_CHARS = 500     # stderr kept for error messages, as in V1
_STDERR_KEEP_BYTES = 4096   # bytes buffered while reading (the rest is dropped)
_REAP_TIMEOUT_S = 5.0       # max wait for a killed child's exit status
_DRAIN_BUDGET_S = 1.0       # max time spent emptying the pipes after the child exited

# V2-T: the container's pids cgroup (cgroup v2, private namespace: Docker's default) and the
# headroom a new job needs (its process, numpy/Aer threads, a few for gunicorn and the forkservers).
PIDS_MAX_PATH = "/sys/fs/cgroup/pids.max"
PIDS_CURRENT_PATH = "/sys/fs/cgroup/pids.current"
PIDS_HEADROOM = 16
SWEEP_INTERVAL_S = 10.0     # the stray sweeper also runs this often without a job
_SWEEP_MAX_ROUNDS = 200     # kill passes per sweep (a bomb forks while it is being killed)

_ctx = multiprocessing.get_context("forkserver")
_ctx.set_forkserver_preload(list(PRELOAD_MODULES))

# The device lane: a second forkserver (``ForkServer`` is an ordinary class; the one above is just the
# module-level instance) and a Process class that starts its children from it.
_DEVICE_SERVER = mp_forkserver.ForkServer()
_DEVICE_SERVER.set_forkserver_preload(list(DEVICE_PRELOAD_MODULES))


class _DevicePopen(popen_forkserver.Popen):
    """``popen_forkserver.Popen`` that launches through ``_DEVICE_SERVER`` (the stdlib's ``_launch`` uses the default one)."""

    def _launch(self, process_obj):
        prep_data = mp_spawn.get_preparation_data(process_obj._name)
        buf = io.BytesIO()
        mp_context.set_spawning_popen(self)
        try:
            mp_reduction.dump(prep_data, buf)
            mp_reduction.dump(process_obj, buf)
        finally:
            mp_context.set_spawning_popen(None)

        self.sentinel, w = _DEVICE_SERVER.connect_to_new_process(self._fds)
        _parent_w = os.dup(w)
        self.finalizer = mp_util.Finalize(self, mp_util.close_fds, (_parent_w, self.sentinel))
        with open(w, "wb", closefd=True) as f:
            f.write(buf.getbuffer())
        self.pid = mp_forkserver.read_signed(self.sentinel)


class _DeviceProcess(mp_context.ForkServerProcess):
    @staticmethod
    def _Popen(process_obj):
        return _DevicePopen(process_obj)


class _Lane:
    """One forkserver and the Process class that starts jobs from it."""

    def __init__(self, name: str, process_class, server):
        self.name = name
        self.process_class = process_class
        self.server = server


_LEAN_LANE = _Lane("lean", _ctx.Process, mp_forkserver._forkserver)
_DEVICE_LANE = _Lane("device", _DeviceProcess, _DEVICE_SERVER)


class RunnerBusy(Exception):
    """No job slot became free within ``wait_s``, or the container is at its pids cap (V2-T)."""


@dataclass
class Outcome:
    result: dict | None = None    # the child's JSON result, when it sent a complete one
    timed_out: bool = False
    exitcode: int | None = None   # how the child exited (negative: killed by that signal)
    pool_lost: bool = False       # the forkserver died while the job was running
    start_error: str | None = None
    busy: bool = False            # V2-T: it could not start because the container is at its pids cap
    stderr: str = ""              # the last STDERR_TAIL_CHARS of the child's fd 2
    elapsed_ms: int = 0


class WarmPool:
    def __init__(self, max_jobs: int, wait_s: float, env: dict, max_device_jobs: int | None = None):
        self.max_jobs = max_jobs
        self.wait_s = wait_s
        self._env = dict(env)
        self._slots = threading.BoundedSemaphore(max_jobs)
        self.max_device_jobs = max(1, min(max_jobs, max_device_jobs if max_device_jobs else max_jobs))
        self._device_slots = threading.BoundedSemaphore(self.max_device_jobs)   # V2-F5: device jobs at once
        self._lock = threading.Lock()
        self._device_lock = threading.Lock()     # starting the device lane
        self._in_flight = 0
        self._device_in_flight = 0
        self._preloaded = None   # list of modules, once the start-up probe has run
        self._device_probe = None   # the device lane's start-up probe result, once it is running (V2-F5)
        self._sweeper = StraySweeper()   # V2-T: started by warm_up(), in the serving process only

    # ── Public API ───────────────────────────────────────────────────────────

    def warm_up(self) -> None:
        """Start the forkserver now (not on the first request) and record what it preloaded."""
        self._sweeper.start()
        out = self._run_child(job.probe, (list(PRELOAD_MODULES),), timeout=120)
        loaded = (out.result or {}).get("preloaded")
        if not isinstance(loaded, list):
            log.error("Runner pool: warm-up failed (%s)", _describe(out))
            return
        self._preloaded = loaded
        missing = [m for m in PRELOAD_MODULES if m not in loaded]
        if missing:
            log.warning("Runner pool: forkserver could not preload %s", ", ".join(missing))
        log.info("Runner pool ready in %d ms (preloaded: %s)", out.elapsed_ms, ", ".join(loaded))
        self._ensure_device_lane()   # V2-T: every analysis job forks from it; start it now, not on the first one

    def run(self, kind: str, payload, timeout: float, device: bool = False) -> Outcome:
        """
        Run one job in a fresh process. Raises ``RunnerBusy`` when no slot frees up in time.
        ``device=True`` (V2-F5): the job needs the fake IBM devices, so it forks from the device lane
        (started now if this is the first) and counts against ``max_device_jobs`` too.
        """
        if pids_exhausted():
            # Something (a fork bomb) holds the pids cap: refuse now rather than make the forkserver
            # fork into EAGAIN. Its job's timeout ends it; the sweeper removes what escaped.
            self._sweeper.kick()
            raise RunnerBusy()
        if device and not self._device_slots.acquire(timeout=self.wait_s):
            raise RunnerBusy()
        try:
            if not self._slots.acquire(timeout=self.wait_s):
                raise RunnerBusy()
        except RunnerBusy:
            if device:
                self._device_slots.release()
            raise
        with self._lock:
            self._in_flight += 1
            self._device_in_flight += 1 if device else 0
        try:
            if device:
                self._ensure_device_lane()
            return self._run_child(job.run, (kind, payload, self._env), timeout,
                                   _DEVICE_LANE if device else _LEAN_LANE)
        finally:
            with self._lock:
                self._in_flight -= 1
                self._device_in_flight -= 1 if device else 0
            self._slots.release()
            if device:
                self._device_slots.release()

    def _ensure_device_lane(self) -> None:
        """Start the device lane's forkserver (once) and record what it preloaded. Failure is retried by the next job."""
        if self._device_probe is not None:
            return
        with self._device_lock:
            if self._device_probe is not None:
                return
            out = self._run_child(job.probe, (list(DEVICE_PRELOAD_MODULES),), timeout=120, lane=_DEVICE_LANE)
            probe = out.result or {}
            if not isinstance(probe.get("preloaded"), list):
                log.error("Runner pool: the device lane failed to start (%s)", _describe(out))
                return
            self._device_probe = probe
            log.info("Runner pool: device lane ready in %d ms (%d fake devices)", out.elapsed_ms, probe.get("devices", 0))

    def health(self) -> dict:
        with self._lock:
            in_flight, device_in_flight = self._in_flight, self._device_in_flight
        probe = self._device_probe
        return {
            "ready": self._preloaded is not None and _forkserver_alive(),
            "preloaded": list(self._preloaded or []),
            "inFlight": in_flight,
            "max": self.max_jobs,
            # V2-F5: the device lane starts on the first device job; `devices` = backends it loaded
            "deviceLane": {
                "started": probe is not None and _forkserver_alive(_DEVICE_SERVER),
                "devices": (probe or {}).get("devices", 0),
                "inFlight": device_in_flight,
                "max": self.max_device_jobs,
            },
        }

    # ── One child process ────────────────────────────────────────────────────

    def _run_child(self, target, args: tuple, timeout: float, lane: _Lane = _LEAN_LANE) -> Outcome:
        res_r, res_w = _ctx.Pipe(duplex=False)
        err_r, err_w = _ctx.Pipe(duplex=False)
        proc = lane.process_class(target=target, args=(res_w, err_w, *args), name="runner-job")
        # The deadline covers process start-up too, as the V1 subprocess timeout did.
        started = time.monotonic()
        deadline = started + timeout
        try:
            try:
                proc.start()   # also restarts the forkserver if it died
            finally:
                # Only the child may hold the write ends, so its exit means EOF here.
                res_w.close()
                err_w.close()
        except Exception as exc:  # noqa: BLE001 — forkserver could not be started or reached
            busy = pids_exhausted()
            if busy:
                log.warning("Runner pool: could not start a job process at the pids cap (%s)", exc)
                self._sweeper.kick()
            else:
                log.exception("Runner pool: could not start a job process")
            res_r.close()
            err_r.close()
            return Outcome(start_error=f"{type(exc).__name__}: {exc}", busy=busy)

        status = None
        try:
            out, status = _collect(proc, res_r, err_r, deadline)
            out.elapsed_ms = int((time.monotonic() - started) * 1000)
        finally:
            status = _stop(proc, status)
            res_r.close()
            err_r.close()
            self._sweeper.kick()   # anything the job left outside its process group
        if out.result is None and not out.timed_out and out.exitcode is None \
                and status is not None and status[0] == "exited":
            out.exitcode = status[1]   # e.g. it wrote an unreadable result, then exited
        if out.pool_lost:
            log.warning("Runner pool: the forkserver died during a job; the next job starts a new one")
        return out


# ─────────────────────────────────────────────────────────────────────────────
# Pids cap and stray processes (V2-T)
# ─────────────────────────────────────────────────────────────────────────────

def pids_headroom(max_path: str = PIDS_MAX_PATH, current_path: str = PIDS_CURRENT_PATH):
    """``pids.max`` − ``pids.current`` of this container's cgroup, or None (no limit, or not readable)."""
    try:
        with open(max_path, encoding="ascii") as f:
            limit = f.read().strip()
        with open(current_path, encoding="ascii") as f:
            current = int(f.read().strip())
    except (OSError, ValueError):
        return None
    if not limit.isdigit():
        return None   # "max"
    return int(limit) - current


def pids_exhausted() -> bool:
    headroom = pids_headroom()
    return headroom is not None and headroom < PIDS_HEADROOM


def _proc_table() -> dict:
    """``{pid: (state, ppid)}`` for every process visible in /proc."""
    table = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", "rb") as f:
                data = f.read()
            fields = data[data.rindex(b")") + 2:].split()
            table[int(name)] = (fields[0].decode("ascii", "replace"), int(fields[1]))
        except (OSError, ValueError, IndexError):
            continue   # exited meanwhile
    return table


def find_strays(table: dict, root: int) -> list:
    """
    Processes in *table* whose ancestry reaches PID 1 without passing *root* (the gunicorn worker),
    i.e. left behind by a finished job. Kept: *root* and its descendants (forkservers, the resource
    tracker, running jobs and their children), PID 1 itself, processes entered from outside the
    container (``docker exec``: parent 0), and anything whose parent vanished during the scan.
    Zombies are skipped (PID 1 reaps them).
    """
    keep = {0: True, root: True}
    strays = []
    for pid in table:
        chain = []
        p = pid
        while p not in keep:
            if p == 1:
                verdict = False
                break
            entry = table.get(p)
            if entry is None:
                verdict = True   # unknown parent (raced): leave it for the next sweep
                break
            chain.append(p)
            p = entry[1]
        else:
            verdict = keep[p]
        for c in chain:
            keep[c] = verdict
        if pid == 1:
            continue
        if not keep.get(pid, True) and table[pid][0] not in ("Z", "X"):
            strays.append(pid)
    return strays


def sweep_strays(root: int | None = None) -> int:
    """Kill every stray process (``find_strays``), repeating while new ones appear. Returns how many."""
    root = os.getpid() if root is None else root
    killed = 0
    for _ in range(_SWEEP_MAX_ROUNDS):
        strays = find_strays(_proc_table(), root)
        if not strays:
            break
        for pid in strays:
            try:
                os.kill(pid, signal.SIGKILL)
                killed += 1
            except (ProcessLookupError, PermissionError):
                pass
    return killed


def _is_container_worker() -> bool:
    """True when this is the container's gunicorn worker: PID 1 is gunicorn and our parent."""
    try:
        with open("/proc/1/cmdline", "rb") as f:
            init = f.read()
    except OSError:
        return False
    return os.getppid() == 1 and b"gunicorn" in init


class StraySweeper:
    """
    A thread that runs ``sweep_strays()`` after every job (``kick()``) and every ``SWEEP_INTERVAL_S``.
    It is started once, before any job, so it never needs a new thread while the pids cap is full;
    it does nothing unless ``_is_container_worker()``.
    """

    def __init__(self):
        self._event = threading.Event()
        self._started = False
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            if self._started or not _is_container_worker():
                return
            self._started = True
        threading.Thread(target=self._loop, name="stray-sweeper", daemon=True).start()

    def kick(self) -> None:
        self._event.set()

    def _loop(self) -> None:
        root = os.getpid()
        while True:
            self._event.wait(SWEEP_INTERVAL_S)
            self._event.clear()
            try:
                killed = sweep_strays(root)
            except Exception:  # noqa: BLE001 — the sweeper must keep running
                log.exception("Runner pool: stray sweep failed")
                continue
            if killed:
                log.warning("Runner pool: killed %d stray process(es) left behind by a job", killed)


# ─────────────────────────────────────────────────────────────────────────────
# Helpers (module level: no pool state)
# ─────────────────────────────────────────────────────────────────────────────

def _collect(proc, res_r, err_r, deadline):
    """
    Read the child's result and stderr until a complete result frame arrives,
    the child exits, or the deadline passes. Returns ``(Outcome, status)``,
    where ``status`` is the child's exit status if it was read (see
    ``_read_status``), else None.
    """
    res_fd, err_fd = res_r.fileno(), err_r.fileno()
    os.set_blocking(res_fd, False)
    os.set_blocking(err_fd, False)
    result_buf, err_buf = bytearray(), bytearray()

    with selectors.DefaultSelector() as sel:
        sel.register(res_fd, selectors.EVENT_READ, result_buf)
        sel.register(err_fd, selectors.EVENT_READ, err_buf)
        sel.register(proc.sentinel, selectors.EVENT_READ, None)
        while True:
            frame = _complete_frame(result_buf)
            if frame is not None:
                return Outcome(result=_parse(frame), stderr=_tail(err_buf)), None

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return Outcome(timed_out=True, stderr=_tail(err_buf)), None

            for key, _events in sel.select(remaining):
                if key.data is None:
                    # The child exited (or the forkserver died): whatever it
                    # wrote is already in the pipes.
                    stop = time.monotonic() + _DRAIN_BUDGET_S
                    _drain(res_fd, result_buf, stop)
                    _drain(err_fd, err_buf, stop)
                    status = _read_status(proc, 0)
                    frame = _complete_frame(result_buf)
                    out = Outcome(result=_parse(frame) if frame is not None else None,
                                  stderr=_tail(err_buf))
                    if status is not None and status[0] == "exited":
                        out.exitcode = status[1]
                    else:
                        out.pool_lost = True
                    return out, status
                if not _read_some(key.fd, key.data):
                    sel.unregister(key.fd)   # EOF: the child closed it, and may still be running
                if key.data is err_buf and len(err_buf) > _STDERR_KEEP_BYTES:
                    del err_buf[:-(_STDERR_KEEP_BYTES // 2)]


def _stop(proc, status):
    """
    Kill the job's process group, wait for the forkserver to reap the child,
    and release the process object. Returns the exit status (``_read_status``).
    """
    if status is None:
        status = _read_status(proc, 0)
    try:
        os.killpg(proc.pid, signal.SIGKILL)   # the child and anything the user code spawned
    except ProcessLookupError:
        # No such group: either the child is gone and nothing it spawned is
        # left, or it was stopped before it reached os.setsid().
        if status is None:
            status = _read_status(proc, 0.05)
        if status is None or status[0] == "lost":
            try:
                os.kill(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
    except PermissionError:
        pass
    if status is None:
        status = _read_status(proc, _REAP_TIMEOUT_S)
    if status is not None:
        proc.join(_REAP_TIMEOUT_S)   # returns once the forkserver has closed the status pipe
    try:
        proc.close()
    except ValueError:
        log.warning("Runner pool: job process %s did not report its exit", proc.pid)
    return status


def _read_status(proc, timeout: float):
    """
    The child's exit status from its sentinel, which the forkserver writes
    after reaping it: ``("exited", exitcode)``; ``("lost", None)`` if the
    forkserver died first; ``None`` if nothing arrived within *timeout*.

    Reads the sentinel directly (``Process.exitcode`` reports a dead
    forkserver as exit code 255, which user code can also produce).
    """
    if not mp_connection.wait([proc.sentinel], timeout):
        return None
    try:
        return ("exited", mp_forkserver.read_signed(proc.sentinel))
    except (OSError, EOFError):
        return ("lost", None)


def _forkserver_alive(server=None) -> bool:
    """
    True if this process's forkserver (default: the lean lane's; or *server*, the device lane's) is
    running. Uses CPython's private forkserver state (Python is pinned in the Dockerfile); used for /health.
    """
    server = server if server is not None else getattr(mp_forkserver, "_forkserver", None)
    pid = getattr(server, "_forkserver_pid", None)
    if pid is None:
        return False
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii") as f:
            state = f.read().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return state not in ("Z", "X")   # a dead forkserver stays a zombie until it is restarted


def _read_some(fd: int, buf: bytearray) -> bool:
    """Append what is available on *fd* to *buf*. False on EOF."""
    try:
        chunk = os.read(fd, 65536)
    except BlockingIOError:
        return True
    except OSError:
        return False
    if not chunk:
        return False
    buf += chunk
    return True


def _drain(fd: int, buf: bytearray, stop: float) -> None:
    """Read everything already buffered in *fd* (until EOF, empty, or *stop*)."""
    while time.monotonic() < stop:
        before = len(buf)
        if not _read_some(fd, buf) or len(buf) == before:
            return


def _complete_frame(buf: bytearray):
    """The JSON bytes of a complete ``job.send_frame`` frame in *buf*, else None."""
    head = job.FRAME_HEADER.size
    if len(buf) < head:
        return None
    (size,) = job.FRAME_HEADER.unpack_from(buf)
    if len(buf) < head + size:
        return None
    return bytes(buf[head:head + size])


def _parse(frame: bytes):
    try:
        body = json.loads(frame)
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def _tail(err_buf: bytearray) -> str:
    return err_buf.decode("utf-8", "replace")[-STDERR_TAIL_CHARS:]


def _describe(out: Outcome) -> str:
    if out.start_error:
        return out.start_error
    if out.timed_out:
        return "timed out"
    if out.pool_lost:
        return "forkserver died"
    return f"exit {out.exitcode}: {out.stderr}"
