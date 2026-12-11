"""Write the snapshot of every (machine class, model set) as golden/<machine>/<set>.json, or print a table.

  python -m tests.snapshot.generate --out tests/snapshot/golden            (rewrite the golden files; the only way they change)
  python -m tests.snapshot.generate --out DIR --machine nv_resident --set iq3_s
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .driver import drive
from .matrix import ENTRY_POINTS, MACHINES, MODEL_SETS

GOLDEN = Path(__file__).resolve().parent / "golden"


def platform_tag() -> str:
    """The key suffix a golden entry uses when a cell genuinely differs between operating systems.

    W1346/P1559: `arc_a750 / ud_q4_k_xl / launch` is such a cell.  `strata launch` hands setup.py
    `--backend sycl` on Linux unconditionally, while on Windows the same decision is gated by
    `intel_app.QWEN_SYCL_WINDOWS_PACKS` (only the packs QFN-B70 tested are gated; UD-Q4_K_XL is
    not).  Both behaviours are intended -- a Windows person on that pack does not get the Arc route
    -- so one golden entry cannot describe both.  The file keeps the platform-neutral entry (what
    Linux produces, and what every other cell produces on both platforms) and may add
    `<entry>@<tag>` for a platform that genuinely differs.  Nothing is normalized away: an
    unrecorded difference still fails.

    One implementation, two readers (the snapshot comparison and the entry-points agreement), so
    the two cannot drift apart.
    """
    if sys.platform.startswith("win"):
        return "win32"
    if sys.platform == "darwin":
        return "darwin"
    return "linux"


def want_entry(entries: dict, entry: str, tag: str):
    """The entry for this platform: the platform variant when the file carries one, else the plain one."""
    if entry + "@" + tag in entries:
        return entries[entry + "@" + tag]
    return entries.get(entry)


def cell(machine_key: str, set_key: str, entries=ENTRY_POINTS) -> dict:
    return {"machine": machine_key, "set": set_key, "entries": {e: drive(machine_key, set_key, e) for e in entries}}


def dump(data: dict) -> str:
    return json.dumps(data, indent=1, sort_keys=False, ensure_ascii=False) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(GOLDEN))
    ap.add_argument("--machine", action="append")
    ap.add_argument("--set", action="append")
    a = ap.parse_args(argv)
    out = Path(a.out)
    for m in MACHINES:
        if a.machine and m.key not in a.machine:
            continue
        for s in MODEL_SETS:
            if a.set and s.key not in a.set:
                continue
            path = out / m.key / f"{s.key}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(dump(cell(m.key, s.key)), encoding="utf-8", newline="\n")
            print("wrote", path, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
