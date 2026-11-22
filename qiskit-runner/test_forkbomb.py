"""
Fork-bomb resilience test for the qiskit-runner (V2-T; deferred from V2-GA). **Slow** (~1–2 min).

Unlike the other ``test_*.py`` files, this one runs on the **host**: it needs Docker and Python 3.10+
(standard library only). It never touches the live ``qiskit-runner`` container: it starts a
**throwaway** container with the same limits as docker-compose.yml (1 CPU, 1 GiB, pids 256,
read-only root, no-new-privileges), runs the checks against it and removes it::

    python3 qiskit-runner/test_forkbomb.py                       # image quantum-studio-backend-qiskit-runner:latest
    python3 qiskit-runner/test_forkbomb.py --image <tag>         # another image
    python3 qiskit-runner/test_forkbomb.py --src qiskit-runner   # mount this source over /app (no rebuild)

What it checks (V2 spec §2.4 item 2, V2_BUILD §4):

1. A job that fork-bombs (``os.fork()`` in a loop, in every child) drives the container to its pids cap.
2. **While the cap is held**, other requests get an answer quickly: ``/health`` answers 200, and
   ``/extract`` / ``/simulate`` either succeed or fail cleanly with ``503 RUNNER_BUSY`` (+ ``Retry-After``)
   — never a hang, never a 500.
3. The bomb's own request ends with a 422 (``EXECUTION_TIMEOUT`` / ``EXECUTION_ERROR``), not a 500.
4. Afterwards the pool **fully recovers**: the pids count drops back, ``/health`` reports ready, and
   sequential + concurrent ``/extract``, ``/simulate`` and a device ``/simulate`` all succeed at normal speed.

The same checks run for a bomb whose children call ``os.setsid()`` (they leave the job's process group).
Exit status 0 = every check passed.
"""

import argparse
import json
import os
import socket
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

PIDS_CAP = 256
HEAD = "from qiskit import QuantumCircuit\n"
BELL = HEAD + "qc = QuantumCircuit(2, 2)\nqc.h(0)\nqc.cx(0, 1)\nqc.measure([0, 1], [0, 1])\n"
BOMB = "import os\nwhile True:\n    try:\n        os.fork()\n    except OSError:\n        pass\n"
SETSID_BOMB = ("import os\nwhile True:\n    try:\n        if os.fork() == 0:\n            os.setsid()\n"
               "    except OSError:\n        pass\n")
DEVICE = {"type": "device", "name": "fake_manila"}

failures = []


def check(ok, what):
    print(("  PASS  " if ok else "  FAIL  ") + what, flush=True)
    if not ok:
        failures.append(what)


class Runner:
    def __init__(self, image, src):
        self.name = f"v2t-forkbomb-{os.getpid()}"
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        cmd = ["docker", "run", "-d", "--name", self.name, "-p", f"127.0.0.1:{self.port}:5001",
               "--read-only", "--tmpfs", "/tmp:size=64M,noexec", "--security-opt", "no-new-privileges:true",
               "--memory", "1g", "--cpus", "1.0", "--pids-limit", str(PIDS_CAP),
               "-e", "EXEC_TIMEOUT=5", "-e", "ANALYZE_TIMEOUT=20", "-e", "MAX_CONCURRENT_JOBS=4"]
        if src:
            cmd += ["-v", f"{os.path.abspath(src)}:/app:ro"]
        cmd.append(image)
        if src:   # the source may be newer than the image's CMD: start it the way the Dockerfile does
            cmd += ["python", "-m", "gunicorn", "--config", "/app/gunicorn_conf.py", "--bind", "0.0.0.0:5001",
                    "--worker-class", "gthread", "--workers", "1", "--threads", "16", "--timeout", "60",
                    "--access-logfile", "-", "--error-logfile", "-", "app:app"]
        cid = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout.strip()
        self.cgroup = f"/sys/fs/cgroup/system.slice/docker-{cid}.scope/"

    def remove(self):
        subprocess.run(["docker", "rm", "-f", self.name], capture_output=True)

    def pids(self):
        with open(self.cgroup + "pids.current") as f:
            return int(f.read())

    def request(self, path, body=None, timeout=60):
        """``(status, json_body, headers, seconds)``; status None = no HTTP answer (timeout, reset)."""
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data,
                                     headers={"Content-Type": "application/json"})
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                status, raw, headers = r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            status, raw, headers = e.code, e.read(), dict(e.headers)
        except Exception as e:  # noqa: BLE001 — timeout / reset: reported as "no answer"
            return None, {"error": f"{type(e).__name__}: {e}"}, {}, time.perf_counter() - t0
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = {"raw": raw[:200].decode("utf-8", "replace")}
        return status, parsed, headers, time.perf_counter() - t0

    def wait_ready(self, limit_s=240):
        end = time.time() + limit_s
        while time.time() < end:
            status, body, _, _ = self.request("/health", timeout=5)
            if status == 200 and body.get("pool", {}).get("ready"):
                return True
            time.sleep(1)
        return False


def clean(status, body, headers):
    """A success, or a clean, retryable refusal."""
    if status == 200 and body.get("success") is not False:
        return True
    return status == 503 and body.get("code") == "RUNNER_BUSY" and headers.get("Retry-After") == "1"


def describe(r):
    status, body, _, secs = r
    return f"{status} {body.get('code', 'ok' if status == 200 else body.get('error', ''))} {secs:.2f}s"


def bomb_round(runner, label, code):
    print(f"\n── {label}", flush=True)
    idle = runner.pids()
    out = {}

    def fire():
        out["bomb"] = runner.request("/extract", {"code": code}, timeout=60)

    t = threading.Thread(target=fire)
    t.start()
    reached = None
    end = time.time() + 5
    while time.time() < end:
        if runner.pids() >= PIDS_CAP - 4:
            reached = time.time()
            break
        time.sleep(0.01)
    check(reached is not None, f"the bomb reaches the pids cap (idle {idle}, cap {PIDS_CAP})")

    probes = []
    if reached is not None:
        probes.append(("health", runner.request("/health", timeout=15)))
        probes.append(("extract", runner.request("/extract", {"code": BELL}, timeout=30)))
        probes.append(("simulate", runner.request("/simulate", {"code": BELL, "circuit": "qc", "shots": 100}, timeout=30)))
        par = []
        ts = [threading.Thread(target=lambda: par.append(runner.request("/extract", {"code": BELL}, timeout=30))) for _ in range(3)]
        [x.start() for x in ts]
        [x.join() for x in ts]
        probes += [("extract (concurrent)", r) for r in par]
        held = runner.pids() >= PIDS_CAP - 4
        print(f"  (cap still held after the probes: {held})")
    t.join()

    for name, r in probes:
        status, body, headers, secs = r
        if name == "health":
            check(status == 200 and secs < 5, f"during the bomb: /health answers 200 quickly ({describe(r)})")
        else:
            check(status is not None and secs < 15 and clean(status, body, headers),
                  f"during the bomb: {name} succeeds or gets 503 RUNNER_BUSY, no hang/500 ({describe(r)})")

    bomb = out.get("bomb")
    check(bomb is not None and bomb[0] == 422 and bomb[1].get("code") in ("EXECUTION_TIMEOUT", "EXECUTION_ERROR"),
          f"the bomb itself ends with 422 EXECUTION_TIMEOUT/ERROR ({describe(bomb) if bomb else 'no answer'})")

    # Recovery
    end = time.time() + 30
    while time.time() < end and runner.pids() > idle + 8:
        time.sleep(0.2)
    after = runner.pids()
    check(after <= idle + 8, f"pids drop back after the bomb ({after}, idle {idle})")
    check(runner.wait_ready(60), "/health reports the pool ready again")
    times = []
    ok = True
    for _ in range(10):
        r = runner.request("/extract", {"code": BELL}, timeout=30)
        ok &= r[0] == 200 and r[1].get("success") is True
        times.append(r[3] * 1000)
    check(ok, "10 sequential /extract succeed after recovery")
    check(statistics.median(times) < 200, f"/extract p50 back to normal ({statistics.median(times):.0f} ms)")
    par = []
    ts = [threading.Thread(target=lambda: par.append(runner.request("/extract", {"code": BELL}, timeout=30))) for _ in range(4)]
    [x.start() for x in ts]
    [x.join() for x in ts]
    check(all(r[0] == 200 for r in par), f"4 concurrent /extract succeed ({[describe(r) for r in par]})")
    r = runner.request("/simulate", {"code": BELL, "circuit": "qc", "shots": 100}, timeout=30)
    check(r[0] == 200 and r[1].get("success") is True, f"/simulate succeeds ({describe(r)})")
    r = runner.request("/simulate", {"code": BELL, "circuit": "qc", "shots": 100, "target": DEVICE}, timeout=60)
    check(r[0] == 200 and r[1].get("success") is True, f"device /simulate succeeds ({describe(r)})")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--image", default="quantum-studio-backend-qiskit-runner:latest")
    ap.add_argument("--src", help="mount this runner source directory over /app (read-only)")
    ap.add_argument("--keep", action="store_true", help="leave the throwaway container running")
    args = ap.parse_args()

    runner = Runner(args.image, args.src)
    print(f"throwaway container {runner.name} on 127.0.0.1:{runner.port} ({args.image}{', src ' + args.src if args.src else ''})")
    try:
        check(runner.wait_ready(), "the runner starts")
        if failures:
            return 1
        # Warm both lanes first: the device lane starts on the first device job.
        r = runner.request("/simulate", {"code": BELL, "circuit": "qc", "shots": 10, "target": DEVICE}, timeout=120)
        check(r[0] == 200, f"device lane warm-up ({describe(r)})")
        r = runner.request("/extract", {"code": BELL})
        check(r[0] == 200, f"baseline /extract ({describe(r)})")
        bomb_round(runner, "fork bomb (children stay in the job's process group)", BOMB)
        bomb_round(runner, "fork bomb whose children call os.setsid()", SETSID_BOMB)
    finally:
        if args.keep:
            print(f"kept {runner.name}")
        else:
            runner.remove()
    print(f"\n{'ALL PASSED' if not failures else f'{len(failures)} FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
