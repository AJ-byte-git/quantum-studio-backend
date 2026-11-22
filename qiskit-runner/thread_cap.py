"""
thread_cap — size BLAS / OpenMP / Aer thread pools to the container's CPU quota (V2-T)
=====================================================================================

Without a cap, numpy's OpenBLAS starts one thread per *host* CPU when it is
imported, and Aer's OpenMP uses as many for every simulation. In a 1-CPU
container (docker-compose ``cpus: "1.0"``) those threads only fight over one
core: the cgroup throttles them, and work gets *slower* (measured on a
12-CPU host: a 12-qubit noisy run 7.1 s → 3.4 s, an 800×800 matmul
175 → 21 ms once capped).

``apply()`` runs in the Flask worker before the forkserver starts, so the
forkserver (which imports numpy and Aer) and every job forked from it see
the variables. The job's stripped environment carries them too (``app.JOB_ENV``),
so libraries that user code loads later (e.g. scipy's own OpenBLAS) are capped
as well. ``aer_options()`` is passed to every ``AerSimulator`` the runner builds.

The cap is ``ceil(quota / period)`` from cgroup v2 ``cpu.max`` (or v1
``cpu.cfs_quota_us`` / ``cpu.cfs_period_us``), at least 1. With no quota
(``max``) or an unreadable file it is 1. An explicit ``OMP_NUM_THREADS`` in the
container environment wins, and any of the three variables already set is
left as it is.
"""

import math
import os

THREAD_VARS = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS")
CPU_MAX_V2 = "/sys/fs/cgroup/cpu.max"
CPU_QUOTA_V1 = "/sys/fs/cgroup/cpu/cpu.cfs_quota_us"
CPU_PERIOD_V1 = "/sys/fs/cgroup/cpu/cpu.cfs_period_us"
FALLBACK_THREADS = 1


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="ascii") as f:
            return f.read().strip()
    except OSError:
        return None


def _threads_from(quota: str, period: str) -> int | None:
    try:
        q, p = int(quota), int(period)
    except ValueError:
        return None   # "max" (no quota) or garbage
    if q <= 0 or p <= 0:
        return None   # cgroup v1 reports -1 for "no quota"
    return max(1, math.ceil(q / p))


def quota_threads(cpu_max: str = CPU_MAX_V2, quota_v1: str = CPU_QUOTA_V1, period_v1: str = CPU_PERIOD_V1) -> int:
    """Whole CPUs the container may use (rounded up), or ``FALLBACK_THREADS`` without a readable quota."""
    text = _read(cpu_max)
    if text is not None:
        parts = text.split()
        n = _threads_from(parts[0], parts[1]) if len(parts) == 2 else None
        return n if n is not None else FALLBACK_THREADS
    quota, period = _read(quota_v1), _read(period_v1)
    if quota is not None and period is not None:
        n = _threads_from(quota, period)
        if n is not None:
            return n
    return FALLBACK_THREADS


def thread_cap(environ=None, **paths) -> int:
    """The thread count to use: an explicit positive ``OMP_NUM_THREADS``, else the CPU quota."""
    environ = os.environ if environ is None else environ
    explicit = str(environ.get("OMP_NUM_THREADS", "")).strip()
    if explicit.isdigit() and int(explicit) > 0:
        return int(explicit)
    return quota_threads(**paths)


def apply(environ=None, **paths) -> int:
    """Set the three thread variables (those not set already) in *environ*; returns the cap."""
    environ = os.environ if environ is None else environ
    n = thread_cap(environ, **paths)
    for name in THREAD_VARS:
        environ.setdefault(name, str(n))
    return n


def job_env() -> dict:
    """The thread variables as they are now (for the job's stripped environment)."""
    return {name: os.environ[name] for name in THREAD_VARS if name in os.environ}


def aer_options() -> dict:
    """Keyword arguments for every ``AerSimulator`` the runner builds."""
    return {"max_parallel_threads": thread_cap()}
