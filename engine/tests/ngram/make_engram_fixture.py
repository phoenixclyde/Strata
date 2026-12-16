#!/usr/bin/env python3
"""Write the tiny EngramShard .strata shard that tests/ngram/hy4_engram_reader_test.cpp opens.

Two 4 KiB pages, 40 rows each (the 100-byte row layout: 4 B float32 scale + 96 int8 values).
Row ids 0..39 fall on page 0 and 40..79 on page 1, so the test's cold pass over ids
{0, 1, 39, 40, 41, 79} reads exactly two pages, and a second pass through a 1024-row LRU is six hits.

Only the standard library is required; the manifest's zstd frame comes from the `zstandard`
module if present, otherwise from the `zstd` command line.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import struct
import subprocess

MAGIC = b"STRATA\x00\x01"
PAGE_SIZE = 4096
NUM_SECTIONS = 6
PROFILE_ENGRAM_SHARD = 2
PAGES = 2
ROWS_PER_PAGE = 40
ROW_BYTES = 100
ENGRAM_DIM = 96


def zstd_compress(data: bytes) -> bytes:
    try:
        import zstandard as zstd  # type: ignore
        return zstd.ZstdCompressor(level=6).compress(data)
    except ImportError:
        exe = shutil.which("zstd")
        if not exe:
            raise SystemExit("make_engram_fixture: neither the zstandard module nor the zstd command is installed")
        return subprocess.run([exe, "-q", "-c", "-6"], input=data, stdout=subprocess.PIPE, check=True).stdout


def row_bytes(page: int, row: int) -> bytes:
    scale = 0.001 * (page * ROWS_PER_PAGE + row + 1)
    vals = bytes(((i * 7 + page * 3 + row) % 127) - 63 & 0xFF for i in range(ENGRAM_DIM))
    out = struct.pack("<f", scale) + vals
    assert len(out) == ROW_BYTES
    return out


def section_entry(section_id: int, offset: int, data: bytes) -> bytes:
    digest = hashlib.sha256(data).digest()
    return struct.pack("<QQ32sIIQ", offset, len(data), digest, section_id, 0, 0)


def build(out_path: str) -> None:
    manifest = zstd_compress(json.dumps({"model_type": "hy4_engram_fixture", "rows_per_page": ROWS_PER_PAGE}).encode("utf-8"))
    pages = bytearray()
    for page in range(PAGES):
        body = b"".join(row_bytes(page, r) for r in range(ROWS_PER_PAGE))
        assert len(body) == ROWS_PER_PAGE * ROW_BYTES
        pages += body + b"\x00" * (PAGE_SIZE - len(body))

    s0_off = PAGE_SIZE
    s4_off = s0_off + ((len(manifest) + PAGE_SIZE - 1) // PAGE_SIZE) * PAGE_SIZE
    empty = hashlib.sha256(b"").digest()
    sections = []
    for i in range(NUM_SECTIONS):
        if i == 0:
            sections.append(section_entry(0, s0_off, manifest))
        elif i == 4:
            sections.append(section_entry(4, s4_off, bytes(pages)))
        else:
            sections.append(struct.pack("<QQ32sIIQ", 0, 0, empty, i, 0, 0))

    frame = bytearray(PAGE_SIZE)
    frame[0:8] = MAGIC
    struct.pack_into("<IHH", frame, 8, 0, PROFILE_ENGRAM_SHARD, NUM_SECTIONS)
    for i, ent in enumerate(sections):
        frame[0x10 + i * 64 : 0x10 + (i + 1) * 64] = ent
    frame[0x190:0x1B0] = hashlib.sha256(b"hy4_engram_fixture").digest()

    with open(out_path, "wb") as f:
        f.write(frame)
        f.write(manifest)
        f.write(b"\x00" * (s4_off - s0_off - len(manifest)))
        f.write(pages)
    print("wrote %s (%d bytes, %d rows)" % (out_path, s4_off + len(pages), PAGES * ROWS_PER_PAGE))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    build(ap.parse_args().out)
