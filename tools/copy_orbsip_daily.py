"""Copy orb-sip universe daily bars into orderflow-lab, read-only on the source.

Run from the orderflow-lab root:
    .venv\\Scripts\\python.exe -B tools\\copy_orbsip_daily.py

- Byte-copies every chunk_NNN.parquet and delta_NNN.parquet from SRC_DIR into
  DST_DIR (shutil.copyfile). The source is only opened for reading.
- Verifies size and sha256 of source vs. destination for every file.
- Writes DST_DIR/MANIFEST.json (per-file hashes, row/symbol/date stats, totals,
  and a (symbol, date) duplicate check across all files; duplicates are
  reported, not dropped).
- Re-runnable: overwrites only the parquet files it copies and MANIFEST.json.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

SRC_DIR = Path(r"C:\path\to\Projects\orb-sip\data\raw\daily_raw")
DST_DIR = Path(r"C:\path\to\Projects\orderflow-lab\data\orbsip\raw\daily_raw")
MANIFEST_NAME = "MANIFEST.json"
NAME_RE = re.compile(r"^(chunk_\d{3}|delta_\d{3})\.parquet$")
EXAMPLE_LIMIT = 10
HASH_BLOCK = 8 * 1024 * 1024


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(HASH_BLOCK), b""):
            h.update(block)
    return h.hexdigest()


def fmt(v):
    if v is None:
        return None
    return v.isoformat() if hasattr(v, "isoformat") else str(v)


def fail(msg: str) -> None:
    print(f"FAILED: {msg}", file=sys.stderr)
    raise SystemExit(1)


def main() -> int:
    if not SRC_DIR.is_dir():
        fail(f"source directory missing: {SRC_DIR}")

    src_files = sorted(p for p in SRC_DIR.iterdir() if p.is_file() and p.suffix == ".parquet")
    if not src_files:
        fail(f"no parquet files in {SRC_DIR}")
    unexpected = [p.name for p in src_files if not NAME_RE.match(p.name)]
    if unexpected:
        fail(f"unexpected source file names: {unexpected}")

    DST_DIR.mkdir(parents=True, exist_ok=True)

    per_file = []
    key_tables = []
    for src in src_files:
        dst = DST_DIR / src.name
        src_size = src.stat().st_size
        shutil.copyfile(src, dst)
        dst_size = dst.stat().st_size
        sha_src = sha256_of(src)
        sha_dst = sha256_of(dst)
        if src_size != dst_size or sha_src != sha_dst:
            fail(
                f"verification mismatch for {src.name}: "
                f"size {src_size} vs {dst_size}, sha256 equal={sha_src == sha_dst}"
            )

        # Stats are read from the verified destination copy.
        tbl = pq.read_table(dst, columns=["symbol", "date"])
        n_rows = tbl.num_rows
        n_symbols = pc.count_distinct(tbl["symbol"]).as_py()
        mm = pc.min_max(tbl["date"]).as_py() if n_rows else {"min": None, "max": None}
        per_file.append(
            {
                "name": src.name,
                "bytes": dst_size,
                "sha256_source": sha_src,
                "sha256_dest": sha_dst,
                "rows": n_rows,
                "n_symbols": n_symbols,
                "min_date": fmt(mm["min"]),
                "max_date": fmt(mm["max"]),
            }
        )
        key_tables.append(tbl)
        print(f"copied+verified {src.name}: rows={n_rows} symbols={n_symbols} bytes={dst_size}")

    keys = pa.concat_tables(key_tables)
    grouped = keys.group_by(["symbol", "date"]).aggregate([([], "count_all")])
    dups = grouped.filter(pc.greater(grouped["count_all"], 1))
    dups = dups.sort_by([("symbol", "ascending"), ("date", "ascending")])
    extra = pc.sum(pc.subtract(dups["count_all"], 1)).as_py() if dups.num_rows else 0
    examples = [
        {"symbol": r["symbol"], "date": fmt(r["date"]), "count": r["count_all"]}
        for r in dups.slice(0, EXAMPLE_LIMIT).to_pylist()
    ]
    all_mm = pc.min_max(keys["date"]).as_py()

    totals = {
        "file_count": len(per_file),
        "total_bytes": sum(f["bytes"] for f in per_file),
        "total_rows": sum(f["rows"] for f in per_file),
        "distinct_symbols": pc.count_distinct(keys["symbol"]).as_py(),
        "min_date": fmt(all_mm["min"]),
        "max_date": fmt(all_mm["max"]),
    }
    duplicates = {
        "key": ["symbol", "date"],
        "unique_keys": grouped.num_rows,
        "duplicate_keys": dups.num_rows,
        "extra_rows": int(extra or 0),
        "examples_shown": len(examples),
        "examples": examples,
        "policy": "reported only; no rows dropped",
    }

    manifest = {
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source_root": str(SRC_DIR),
        "destination_root": str(DST_DIR),
        "copy_method": "shutil.copyfile byte copy; source opened read-only",
        "files": per_file,
        "totals": totals,
        "duplicates": duplicates,
    }
    manifest_path = DST_DIR / MANIFEST_NAME
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    print("---- SUMMARY ----")
    print(f"files={totals['file_count']} bytes={totals['total_bytes']} rows={totals['total_rows']}")
    print(f"distinct_symbols={totals['distinct_symbols']} date_range={totals['min_date']}..{totals['max_date']}")
    print(
        f"duplicates: duplicate_keys={duplicates['duplicate_keys']} "
        f"extra_rows={duplicates['extra_rows']} examples_shown={len(examples)}"
    )
    print(f"manifest: {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
