"""Ticket P1.3 - copy an approved, fixed subset of orb-sip cached data into
orderflow-lab/data/orbsip with a SHA-256 manifest.

Scope (decision D-Q25): raw/full1m, selection/top20_*, raw/run_config.json,
and the SPY/QQQ rows of raw/daily_raw and raw/daily_split.

READ-ONLY on the source. Writes only under DEST_ROOT. Safe to re-run.
Run:  .venv\\Scripts\\python.exe -B tools\\copy_orbsip_data.py
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

SRC_ROOT = Path(r"C:\path\to\Projects\orb-sip\data")
DEST_ROOT = Path(r"C:\path\to\Projects\orderflow-lab\data\orbsip")
SYMBOLS = ["SPY", "QQQ"]
EXPECTED = {"full1m": 697, "top20": 697, "run_config": 1}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:  # read-only
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def byte_copy(src: Path, dst: Path) -> dict:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    s_hash, d_hash = sha256_file(src), sha256_file(dst)
    assert s_hash == d_hash, f"SHA-256 mismatch: {src} -> {dst}"
    assert src.stat().st_size == dst.stat().st_size, f"size mismatch: {src}"
    return {
        "path": dst.relative_to(DEST_ROOT).as_posix(),
        "source_path": src.relative_to(SRC_ROOT).as_posix(),
        "bytes": dst.stat().st_size,
        "sha256_source": s_hash,
        "sha256_dest": d_hash,
    }


def filter_daily(folder: str, out_name: str) -> dict:
    src_dir = SRC_ROOT / "raw" / folder
    files = sorted(src_dir.glob("chunk_*.parquet")) + sorted(src_dir.glob("delta_*.parquet"))
    tables, per_file = [], []
    for f in files:
        t = pq.read_table(f)
        value_set = pa.array(SYMBOLS, type=t.schema.field("symbol").type)
        kept = t.filter(pc.is_in(t["symbol"], value_set=value_set))
        counts = {s: int(pc.sum(pc.equal(kept["symbol"], s)).as_py() or 0) for s in SYMBOLS}
        per_file.append({"file": f.relative_to(SRC_ROOT).as_posix(), "source_rows": t.num_rows,
                         "rows_kept": kept.num_rows, "rows_per_symbol": counts})
        tables.append(kept.replace_schema_metadata(None))
    schemas = {str(t.schema) for t in tables}
    assert len(schemas) == 1, f"{folder}: schemas differ across source files"
    combined = pa.concat_tables(tables)  # same schema, values untouched
    combined = combined.sort_by([("symbol", "ascending"), ("date", "ascending")])

    # duplicate (symbol, date) check - REPORT only, never drop
    df = combined.to_pandas()
    dup_mask = df.duplicated(subset=["symbol", "date"], keep=False)
    dup_df = df[dup_mask]
    n_extra = int(df.duplicated(subset=["symbol", "date"], keep="first").sum())
    examples, differing = [], []
    n_groups = 0
    for (sym, d), g in dup_df.groupby(["symbol", "date"], sort=True):
        n_groups += 1
        rec = {"symbol": sym, "date": str(d), "copies": len(g)}
        vals = g.drop(columns=["symbol", "date"])
        identical = bool(vals.fillna(-1.234e99).drop_duplicates().shape[0] == 1)
        rec["identical_values"] = identical
        if len(examples) < 10:
            examples.append(dict(rec))
        if not identical:
            rec["rows"] = g.astype(str).to_dict("records")
            differing.append(rec)

    out = DEST_ROOT / "daily" / out_name
    out.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(combined, out)
    per_sym = {}
    for s in SYMBOLS:
        sub = df[df["symbol"] == s]
        per_sym[s] = {"rows": int(len(sub)),
                      "min_date": str(sub["date"].min()) if len(sub) else None,
                      "max_date": str(sub["date"].max()) if len(sub) else None}
    return {
        "path": out.relative_to(DEST_ROOT).as_posix(),
        "bytes": out.stat().st_size,
        "sha256": sha256_file(out),
        "rows": int(combined.num_rows),
        "rows_per_symbol": {s: per_sym[s]["rows"] for s in SYMBOLS},
        "date_range_per_symbol": {s: {"min": per_sym[s]["min_date"], "max": per_sym[s]["max_date"]}
                                  for s in SYMBOLS},
        "columns": combined.schema.names,
        "dtypes": {n: str(combined.schema.field(n).type) for n in combined.schema.names},
        "source_files": per_file,
        "source_file_count": len(files),
        "duplicates": {
            "duplicate_symbol_date_groups": n_groups,
            "extra_rows_beyond_first": n_extra,
            "examples": examples,
            "groups_with_differing_values": len(differing),
            "differing_examples": differing[:10],
            "note": "duplicates are REPORTED, not dropped",
        },
    }


def main() -> int:
    assert SRC_ROOT.is_dir(), SRC_ROOT
    full1m = sorted((SRC_ROOT / "raw" / "full1m").glob("*.parquet"))
    top20 = sorted((SRC_ROOT / "selection").glob("top20_*.parquet"))
    run_cfg = SRC_ROOT / "raw" / "run_config.json"
    actual = {"full1m": len(full1m), "top20": len(top20), "run_config": int(run_cfg.is_file())}
    print("source counts:", actual, "expected:", EXPECTED)
    count_mismatch = actual != EXPECTED

    copied = []
    for f in full1m:
        copied.append(byte_copy(f, DEST_ROOT / "raw" / "full1m" / f.name))
    for f in top20:
        copied.append(byte_copy(f, DEST_ROOT / "selection" / f.name))
    if run_cfg.is_file():
        copied.append(byte_copy(run_cfg, DEST_ROOT / "raw" / "run_config.json"))

    filtered = [filter_daily("daily_raw", "daily_raw_spy_qqq.parquet"),
                filter_daily("daily_split", "daily_split_spy_qqq.parquet")]

    def n_in(prefix: str) -> int:
        return sum(1 for c in copied if c["path"].startswith(prefix))

    manifest = {
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source_root": str(SRC_ROOT),
        "dest_root": str(DEST_ROOT),
        "script_path": str(Path(__file__).resolve()),
        "scope": "D-Q25: raw/full1m, selection/top20_*, raw/run_config.json, "
                 "SPY/QQQ rows of raw/daily_raw and raw/daily_split",
        "symbols_filtered": SYMBOLS,
        "expected_counts": EXPECTED,
        "actual_source_counts": actual,
        "count_mismatch": count_mismatch,
        "byte_copied_files": copied,
        "filtered_files": filtered,
        "totals": {
            "byte_copied_file_counts": {"raw/full1m": n_in("raw/full1m/"), "selection": n_in("selection/"),
                                        "raw/run_config.json": n_in("raw/run_config.json")},
            "byte_copied_files": len(copied),
            "byte_copied_bytes": sum(c["bytes"] for c in copied),
            "filtered_files": len(filtered),
            "filtered_bytes": sum(f["bytes"] for f in filtered),
            "total_bytes": sum(c["bytes"] for c in copied) + sum(f["bytes"] for f in filtered),
        },
    }
    (DEST_ROOT / "MANIFEST.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    t = manifest["totals"]
    print("byte-copied:", t["byte_copied_file_counts"], "files", t["byte_copied_files"],
          "bytes", t["byte_copied_bytes"], "(all SHA-256 verified equal)")
    for f in filtered:
        d = f["duplicates"]
        print(f"{f['path']}: bytes={f['bytes']} rows={f['rows']} per_symbol={f['rows_per_symbol']} "
              f"ranges={f['date_range_per_symbol']} src_files={f['source_file_count']}")
        print(f"   duplicates: groups={d['duplicate_symbol_date_groups']} extra_rows={d['extra_rows_beyond_first']} "
              f"differing_groups={d['groups_with_differing_values']} examples={d['examples'][:3]}")
    print("TOTAL bytes:", t["total_bytes"], "| count_mismatch:", count_mismatch)
    return 1 if count_mismatch else 0


if __name__ == "__main__":
    sys.exit(main())
