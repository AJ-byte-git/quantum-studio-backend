"""
device_preload — load the fake IBM devices once, in the forkserver (V2 spec §8, "F5")
=====================================================================================

``pool.PRELOAD_MODULES`` lists this module. The forkserver imports it at start-up; every job
process forked from it then inherits the loaded backends copy-on-write (a device run does not
pay the ~1 s import or the ~0.1 s per backend; the cost is ~110 MB of idle memory, shared).

If anything fails here (the dependency is missing, a snapshot is unreadable) the forkserver
must still start: ``devices.get_backend`` then loads lazily on the first device request.
Importing this module is the only thing that does the work; it exports nothing.
"""

try:
    import devices

    devices.warm()
except Exception:  # noqa: BLE001 — never stop the forkserver over an optional feature
    pass
