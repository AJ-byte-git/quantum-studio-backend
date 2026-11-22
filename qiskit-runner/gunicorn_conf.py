"""
gunicorn settings that need code (V2-T). Loaded with ``--config /app/gunicorn_conf.py``; every
other setting is on the command line in the Dockerfile.

``post_worker_init`` starts all of the gthread worker's request threads at once. The thread pool
normally creates them one by one as connections arrive; if a job fork-bombs the container to its
pids cap, creating a thread fails ("can't start new thread"), which would end the worker.
Started up front, every thread already exists, so requests keep being answered (``pool.py``).
"""

import threading


def post_worker_init(worker):
    tpool = getattr(worker, "tpool", None)
    threads = int(getattr(worker.cfg, "threads", 0) or 0)
    if tpool is None or threads < 1:
        return
    barrier = threading.Barrier(threads + 1)
    for _ in range(threads):
        tpool.submit(barrier.wait, 30)   # each task blocks until all of them run: one thread each
    barrier.wait(30)
