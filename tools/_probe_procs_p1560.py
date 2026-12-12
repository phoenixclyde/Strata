"""P1560 probe: why does `procs.orphans_of(sys.executable)` return [] on a GitHub Windows runner?

Runs the same steps as terminal/tests/terminal/test_procs.py::Procs::
test_an_engine_orphan_of_this_executable_is_found_and_a_live_one_is_not and prints, for every candidate,
which filter in orphans_of() dropped it. Temporary: deleted once the cause is known.
"""

import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "terminal"))
from strata_control import procs  # noqa: E402

try:
    import psutil
except ImportError:
    psutil = None

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SLEEP = [sys.executable, "-c", "import time; time.sleep(120)"]


def main() -> int:
    print("sys.executable =", sys.executable)
    print("platform =", sys.platform, "| os.name =", os.name)
    print("psutil =", getattr(psutil, "__version__", None), "| procs.psutil is None =", procs.psutil is None)
    print("SLEEP =", SLEEP)

    code = ("import subprocess,sys; p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(120)','--serve'],"
            "stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,"
            "creationflags=%d); print(p.pid, flush=True)" % NO_WINDOW)
    middle = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    print("middle rc =", middle.returncode, "| out =", repr(middle.stdout), "| err =", repr(middle.stderr[-300:]))
    if not middle.stdout.strip():
        print("PROBE: no pid printed, cannot continue")
        return 0
    orphan_pid = int(middle.stdout.split()[0])
    print("orphan_pid =", orphan_pid)

    deadline = time.monotonic() + 10
    ident = procs.identify(orphan_pid)
    while ident is None and time.monotonic() < deadline:
        time.sleep(0.05)
        ident = procs.identify(orphan_pid)
    print("identify(orphan) =", ident)

    live = subprocess.Popen([*SLEEP, "--serve"], creationflags=NO_WINDOW)
    deadline = time.monotonic() + 10
    while procs.identify(live.pid) is None and time.monotonic() < deadline:
        time.sleep(0.05)
    print("identify(live) =", procs.identify(live.pid))

    engine_exe = sys.executable
    mine = {os.getpid()}
    if psutil is not None:
        try:
            mine.update(q.pid for q in psutil.Process().parents()
                        if q.pid != 1 and q.name().lower() not in procs.INIT_NAMES)
        except psutil.Error as e:
            print("parents() failed:", e)
    print("test pid =", os.getpid(), "| mine =", sorted(mine))

    print("--- candidates whose image name can be engine_exe ---")
    seen = 0
    for p in procs._engine_candidates(engine_exe):
        seen += 1
        info = p.info or {}
        pid = info.get("pid")
        cmd = info.get("cmdline") or []
        try:
            exe = p.exe()
        except Exception as e:                                  # noqa: BLE001 - the probe reports what it sees
            exe = "<%s: %s>" % (type(e).__name__, e)
        verdict = []
        if "--serve" not in cmd:
            verdict.append("no --serve")
        if pid in mine:
            verdict.append("in mine")
        if not procs.same_file(exe if isinstance(exe, str) else None, engine_exe):
            verdict.append("same_file=False")
        parent, started = info.get("ppid"), info.get("create_time")
        if parent is None or started is None:
            verdict.append("ppid/create_time unreadable")
        if parent in mine:
            verdict.append("parent in mine")
        if psutil is not None and parent and parent != 1:
            try:
                q = psutil.Process(parent)
                adopted = q.name().lower() in procs.INIT_NAMES
                if not adopted and q.create_time() <= started + 1.0 and q.status() != psutil.STATUS_ZOMBIE:
                    verdict.append("live parent %d (%s, started %.3f <= %.3f+1)" % (parent, q.name(), q.create_time(), started))
            except psutil.NoSuchProcess:
                verdict.append("parent gone (ok)")
            except Exception as e:                              # noqa: BLE001
                verdict.append("parent read failed: %s" % type(e).__name__)
        if procs.identify(pid) is None:
            verdict.append("identify=None")
        print("  pid=%s ppid=%s exe=%s cmd=%s -> %s" % (pid, parent, exe, cmd, "; ".join(verdict) or "WOULD BE FOUND"))
    print("candidates seen:", seen)

    print("orphans_of(engine_exe) =", [i.pid for i in procs.orphans_of(engine_exe)])
    print("expected orphan =", orphan_pid, "| live (must be absent) =", live.pid)

    try:
        live.kill()
        live.wait(timeout=10)
    except Exception:                                           # noqa: BLE001
        pass
    if procs.start_token(orphan_pid):
        try:
            os.kill(orphan_pid, 9)
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
