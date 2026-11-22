"""
job — what runs inside one forked job process
=============================================

``pool.py`` forks a brand-new process from the warm forkserver for every
request, and that process runs ``run()`` (or ``probe()`` once at start-up).
Nothing here is imported by the Flask process for its own use: the module
is kept free of heavy imports, so the forkserver and the job processes pay
only for what they use.

Result channel
--------------
The parent passes two write-only pipe ends. The child writes exactly one
frame to ``result_conn``: an 8-byte big-endian length, then that many bytes
of UTF-8 JSON. The parent parses it with ``json.loads``; it never unpickles
anything that a process running user code could have written.
``stderr_conn`` becomes the child's fd 2, so crash output reaches the parent
(and its error message) rather than the container log.
"""

import json
import os
import struct
import sys
import traceback

FRAME_HEADER = struct.Struct("!Q")
PR_SET_DUMPABLE = 4   # <linux/prctl.h>


def _set_not_dumpable() -> None:
    import ctypes
    if ctypes.CDLL(None, use_errno=True).prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_DUMPABLE, 0) failed")


def send_frame(fd: int, obj) -> None:
    """Write *obj* as one length-prefixed JSON frame to *fd* (blocking)."""
    data = json.dumps(obj).encode("utf-8")
    view = memoryview(FRAME_HEADER.pack(len(data)) + data)
    while view:
        view = view[os.write(fd, view):]


def probe(result_conn, stderr_conn, modules):
    """Report which of *modules* this process inherited from the forkserver (and how many devices it loaded)."""
    devices = sys.modules.get("devices")
    send_frame(result_conn.fileno(), {
        "preloaded": [m for m in modules if m in sys.modules],
        "devices": len(getattr(devices, "_backends", {})),   # Backends the forkserver loaded
    })
    os._exit(0)


def run(result_conn, stderr_conn, kind: str, payload, env: dict):
    """
    Run one job: ``kind`` is ``"extract"`` (payload: the source string) or
    ``"analyze"`` (payload: the request dict that circuit_analyzer expects) or
    ``"devices"`` (no payload: the curated fake devices).
    """
    try:
        # 1. Own session and process group: a timeout in the parent kills the
        #    whole group, including anything the user code spawns.
        os.setsid()

        # Lowest CPU priority: a job that spins (e.g. a fork bomb's children) cannot starve
        # the runner's request threads, so /health and RUNNER_BUSY still answer. Inherited by
        # anything the user code forks; a lone job still gets the whole CPU.
        try:
            os.sched_setscheduler(0, os.SCHED_IDLE, os.sched_param(0))
        except (AttributeError, OSError):
            pass

        # 2. The stripped environment (the same one the earlier one-subprocess-per-request design used).
        os.environ.clear()
        os.environ.update(env)

        # Not dumpable: a crash (e.g. a segfault in user code) ends the process
        # at once instead of streaming a core dump to the host's handler, and
        # other processes of the same user cannot ptrace it. Inherited by
        # anything the user code forks.
        _set_not_dumpable()

        # User code that uses multiprocessing gets the same default start
        # method as the earlier subprocess design ("fork" on Linux), not the forkserver.
        import multiprocessing
        multiprocessing.set_start_method("fork", force=True)

        # fd-level output protection: fd 0/1 -> /dev/null, fd 2 -> parent.
        from sandbox import isolate_stdio
        isolate_stdio(stderr_conn.fileno())

        # 3. The existing extractor / analyzer logic.
        if kind == "extract":
            from circuit_extractor import run_extraction
            result = run_extraction(payload)
        elif kind == "analyze":
            from circuit_analyzer import run_analysis
            result = run_analysis(payload)
        elif kind == "devices":
            try:
                from devices import list_devices
                result = {"success": True, "result": list_devices()}
            except Exception as exc:  # noqa: BLE001 — report it; a missing dependency is not a crash
                result = {"success": False, "code": "INTERNAL_ERROR",
                          "error": f"The device list is unavailable: {type(exc).__name__}: {exc}"}
        else:
            result = {"success": False, "code": "INTERNAL_ERROR", "error": f"Unknown job kind '{kind}'."}

        # 4. The JSON result goes back through the pipe.
        send_frame(result_conn.fileno(), result)
        code = 0 if result.get("success") else 1
    except BaseException:  # noqa: BLE001 — a bug here must still end the process
        try:
            traceback.print_exc()
            sys.stderr.flush()
        except BaseException:  # noqa: BLE001
            pass
        code = 1
    # Skip interpreter teardown: threads or atexit hooks left behind by user
    # code cannot hang the process after the result is written.
    os._exit(code)
