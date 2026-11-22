"""
Tests for the V2-T runner hardening: the thread cap (thread_cap.py), the pids headroom check and the
stray-process finder (pool.py), and what /health reports.

Run inside the runner image (or any environment with the runner's requirements)::

    docker run --rm -v "$PWD/qiskit-runner":/runner:ro --entrypoint python \\
        quantum-studio-backend-qiskit-runner /runner/test_hardening.py

The fork-bomb end-to-end test is test_forkbomb.py (host-side, slow).
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import thread_cap  # noqa: E402

passed = failed = 0


def check(label, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"  PASS  {label}")
    else:
        failed += 1
        print(f"  FAIL  {label}  {detail}")


def write(dirname, name, text):
    path = os.path.join(dirname, name)
    with open(path, "w") as f:
        f.write(text)
    return path


def run_thread_cap():
    print("thread_cap")
    with tempfile.TemporaryDirectory() as d:
        missing = os.path.join(d, "missing")
        q = lambda text: thread_cap.quota_threads(write(d, "cpu.max", text), missing, missing)  # noqa: E731
        check("cpu.max '100000 100000' (cpus 1.0) → 1", q("100000 100000\n") == 1)
        check("cpu.max '150000 100000' (cpus 1.5) → 2 (rounded up)", q("150000 100000") == 2)
        check("cpu.max '400000 100000' (cpus 4) → 4", q("400000 100000") == 4)
        check("cpu.max '50000 100000' (cpus 0.5) → 1 (at least one)", q("50000 100000") == 1)
        check("cpu.max 'max 100000' (no quota) → fallback 1", q("max 100000") == 1)
        check("cpu.max garbage → fallback 1", q("nonsense") == 1)
        check("no cgroup files at all → fallback 1", thread_cap.quota_threads(missing, missing, missing) == 1)
        v1q, v1p = write(d, "quota", "300000"), write(d, "period", "100000")
        check("cgroup v1 quota 300000 / period 100000 → 3", thread_cap.quota_threads(missing, v1q, v1p) == 3)
        check("cgroup v1 quota -1 (none) → fallback 1",
              thread_cap.quota_threads(missing, write(d, "quota1", "-1"), v1p) == 1)

        paths = {"cpu_max": write(d, "cpu2.max", "200000 100000"), "quota_v1": missing, "period_v1": missing}
        env = {}
        n = thread_cap.apply(env, **paths)
        check("apply(): all three variables set from the quota (2)",
              n == 2 and env == {"OMP_NUM_THREADS": "2", "OPENBLAS_NUM_THREADS": "2", "MKL_NUM_THREADS": "2"}, str(env))
        env = {"OMP_NUM_THREADS": "3"}
        n = thread_cap.apply(env, **paths)
        check("an explicit OMP_NUM_THREADS wins and sets the others",
              n == 3 and env == {"OMP_NUM_THREADS": "3", "OPENBLAS_NUM_THREADS": "3", "MKL_NUM_THREADS": "3"}, str(env))
        env = {"OPENBLAS_NUM_THREADS": "5"}
        thread_cap.apply(env, **paths)
        check("a variable that is already set is left as it is", env["OPENBLAS_NUM_THREADS"] == "5" and env["OMP_NUM_THREADS"] == "2")
        env = {"OMP_NUM_THREADS": "0"}
        check("OMP_NUM_THREADS=0 is ignored (the quota is used)", thread_cap.thread_cap(env, **paths) == 2)
    check("aer_options() → max_parallel_threads", set(thread_cap.aer_options()) == {"max_parallel_threads"})


def run_pids():
    print("pool: pids headroom")
    import pool
    with tempfile.TemporaryDirectory() as d:
        check("headroom = pids.max - pids.current", pool.pids_headroom(write(d, "max", "256\n"), write(d, "cur", "200\n")) == 56)
        check("pids.max 'max' → None (no limit)", pool.pids_headroom(write(d, "max2", "max"), write(d, "cur2", "10")) is None)
        check("unreadable → None", pool.pids_headroom(os.path.join(d, "x"), os.path.join(d, "y")) is None)


def run_strays():
    print("pool: stray finder")
    import pool
    W = 7   # the gunicorn worker
    base = {1: ("S", 0), W: ("S", 1), 19: ("S", W), 20: ("S", W), 18: ("S", W)}   # master, worker, 2 forkservers, tracker
    check("idle runner: nothing is a stray", pool.find_strays(dict(base), W) == [])
    t = {**base, **{100: ("R", 19), 101: ("R", 100), 102: ("R", 101)}}   # a job and its children
    check("a running job and its descendants are kept", pool.find_strays(t, W) == [])
    t = {**base, **{200: ("R", 1), 201: ("R", 200), 202: ("R", 201)}}   # orphans re-parented to PID 1
    check("orphans re-parented to PID 1 (and their children) are strays", sorted(pool.find_strays(t, W)) == [200, 201, 202])
    t = {**base, **{300: ("S", 0), 301: ("S", 300)}}   # docker exec (parent 0) and its child
    check("processes entered with docker exec (parent 0) are kept", pool.find_strays(t, W) == [])
    t = {**base, **{400: ("Z", 1)}}
    check("zombies are skipped (PID 1 reaps them)", pool.find_strays(t, W) == [])
    t = {**base, **{500: ("R", 999)}}   # parent vanished during the scan
    check("a process whose parent vanished mid-scan is left for the next sweep", pool.find_strays(t, W) == [])
    t = {**base, **{600: ("R", 1), 601: ("R", 19)}}
    check("mixed: only the orphan", pool.find_strays(t, W) == [600])
    check("not the container worker here: the sweeper stays off", pool._is_container_worker() is False
          or os.getppid() == 1)


def run_app():
    print("app: /health limits and the job environment")
    import app as runner
    client = runner.app.test_client()
    runner.POOL.warm_up()
    health = client.get("/health").get_json()
    limits = health.get("limits", {})
    check("/health limits: execTimeoutS 5, analyzeTimeoutS 20 (defaults), threads ≥ 1",
          limits.get("execTimeoutS") == runner.EXEC_TIMEOUT and limits.get("analyzeTimeoutS") == runner.ANALYZE_TIMEOUT
          and isinstance(limits.get("threads"), int) and limits["threads"] >= 1, str(health))
    check("the worker's environment has the thread variables",
          all(os.environ.get(v) == str(runner.THREADS) or os.environ.get(v) for v in thread_cap.THREAD_VARS))
    probe = ("import os, numpy\nfrom qiskit import QuantumCircuit\n"
             f"assert os.environ.get('OMP_NUM_THREADS') == '{os.environ['OMP_NUM_THREADS']}', dict(os.environ)\n"
             f"assert os.environ.get('OPENBLAS_NUM_THREADS') == '{os.environ['OPENBLAS_NUM_THREADS']}'\n"
             "threads = int([l for l in open('/proc/self/status') if l.startswith('Threads')][0].split()[1])\n"
             f"assert threads <= {runner.THREADS} + 2, threads\n"
             "qc = QuantumCircuit(1)\nqc.h(0)\n")
    resp = client.post("/extract", json={"code": probe})
    body = resp.get_json()
    check("a job sees the thread variables and runs ≤ cap + 2 threads", resp.status_code == 200 and body["success"],
          f"{resp.status_code} {body}")
    # Lanes (V2-T): /extract forks from the lean lane (no qiskit_ibm_runtime: cheap forks); every analysis job
    # forks from the device lane, started at boot, which has it (its transpiler plugins cost ~1.1 s per process).
    health = client.get("/health").get_json()["pool"]
    check("warm_up started the device lane too", health["deviceLane"]["started"], str(health))
    lean = "import sys\nassert 'qiskit_ibm_runtime' not in sys.modules\nfrom qiskit import QuantumCircuit\nqc = QuantumCircuit(1)\nqc.h(0)\n"
    resp = client.post("/extract", json={"code": lean})
    check("/extract forks from the lean lane (no qiskit_ibm_runtime)", resp.status_code == 200 and resp.get_json()["success"], str(resp.get_json()))
    full = "import sys\nassert 'qiskit_ibm_runtime' in sys.modules\nfrom qiskit import QuantumCircuit\nqc = QuantumCircuit(1, 1)\nqc.h(0)\nqc.measure(0, 0)\n"
    resp = client.post("/simulate", json={"code": full, "circuit": "qc", "shots": 10})
    check("an ideal /simulate forks from the device lane (qiskit_ibm_runtime already imported)", resp.status_code == 200 and resp.get_json()["success"], str(resp.get_json()))
    bell = "from qiskit import QuantumCircuit\nqc = QuantumCircuit(2, 2)\nqc.h(0)\nqc.cx(0, 1)\nqc.measure([0, 1], [0, 1])\n"
    resp = client.post("/simulate", json={"code": bell, "circuit": "qc", "shots": 200, "seed": 7})
    body = resp.get_json()
    check("/simulate still works with max_parallel_threads", resp.status_code == 200 and body["success"]
          and set(body["result"]["counts"]) <= {"00", "11"}, f"{resp.status_code} {body}")


if __name__ == "__main__":
    run_thread_cap()
    run_pids()
    run_strays()
    run_app()
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
