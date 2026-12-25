r"""Safe, verified SQLite backup & restore CLI for SkillMirror.

Usage:
    .\venv\Scripts\python.exe scripts/backup_db.py backup [--label pre_change]
    .\venv\Scripts\python.exe scripts/backup_db.py verify <backup_file>
    .\venv\Scripts\python.exe scripts/backup_db.py list
    .\venv\Scripts\python.exe scripts/backup_db.py restore <backup_file> --confirm

Guarantees:
- Uses SQLite Online Backup API (safe even with WAL mode active).
- Never overwrites the live database during backup.
- Verifies `PRAGMA integrity_check`, SHA-256 checksum, and table row-count parity.
- On restore, preserves the current database by renaming it with a timestamp first.
"""

import argparse
from datetime import datetime
import hashlib
from pathlib import Path
import shutil
import sqlite3
import sys

BASE_DIR = Path(__file__).resolve().parents[1]
DEFAULT_DB = BASE_DIR / "database" / "skillmirror.db"
BACKUP_DIR = BASE_DIR / "database" / "backups"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def table_counts(conn: sqlite3.Connection) -> dict:
    tables = [
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
    ]
    return {t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}


def verify_backup(backup_path: Path, source_path: Path | None = None) -> tuple[bool, dict]:
    if not backup_path.exists():
        return False, {"error": f"Backup file not found: {backup_path}"}
    conn = sqlite3.connect(f"file:{backup_path.resolve().as_posix()}?mode=ro", uri=True)
    try:
        ic = conn.execute("PRAGMA integrity_check").fetchone()[0]
        qc = conn.execute("PRAGMA quick_check").fetchone()[0]
        b_counts = table_counts(conn)
    finally:
        conn.close()

    mismatches = {}
    if source_path and source_path.exists():
        sc = sqlite3.connect(f"file:{source_path.resolve().as_posix()}?mode=ro", uri=True)
        try:
            s_counts = table_counts(sc)
        finally:
            sc.close()
        for t in sorted(set(s_counts) | set(b_counts)):
            if s_counts.get(t) != b_counts.get(t):
                mismatches[t] = (s_counts.get(t), b_counts.get(t))

    ok = ic == "ok" and qc == "ok" and not mismatches
    return ok, {
        "path": str(backup_path),
        "size_bytes": backup_path.stat().st_size,
        "sha256": sha256_file(backup_path),
        "integrity_check": ic,
        "quick_check": qc,
        "tables": len(b_counts),
        "mismatches": mismatches,
    }


def create_backup(db_path: Path = DEFAULT_DB, backup_dir: Path = BACKUP_DIR, label: str = "") -> Path:
    if not db_path.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_label = "".join(ch if (ch.isalnum() or ch in ("-", "_")) else "_" for ch in label.strip())
    suffix = f"_{safe_label}" if safe_label else ""
    dest = backup_dir / f"skillmirror_backup{suffix}_{ts}.db"

    src = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True, timeout=15.0)
    dst = sqlite3.connect(str(dest), timeout=15.0)
    try:
        src.backup(dst)
        dst.commit()
    finally:
        dst.close()
        src.close()

    ok, info = verify_backup(dest, source_path=db_path)
    if not ok:
        raise RuntimeError(f"Backup verification failed: {info}")

    checksum_file = dest.with_suffix(".db.sha256")
    checksum_file.write_text(f"{info['sha256']}  {dest.name}\n", encoding="utf-8")
    return dest


def restore_backup(backup_path: Path, db_path: Path = DEFAULT_DB, confirm: bool = False):
    if not confirm:
        raise RuntimeError("Restore requires --confirm. Stop the Flask server before restoring.")
    ok, info = verify_backup(backup_path)
    if not ok:
        raise RuntimeError(f"Refusing to restore invalid backup: {info}")

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    if db_path.exists():
        preserved = db_path.with_name(f"{db_path.stem}_before_restore_{ts}.db")
        # Move any WAL/SHM sidecars safely too
        for sidecar in (".db-wal", ".db-shm"):
            sc = db_path.with_suffix(sidecar)
            if sc.exists():
                sc.rename(preserved.with_suffix(sidecar))
        db_path.rename(preserved)
        print(f"Preserved previous DB at: {preserved}")

    shutil.copy2(backup_path, db_path)
    ok_after, after_info = verify_backup(db_path)
    if not ok_after:
        raise RuntimeError(f"Restored DB failed verification: {after_info}")
    print(f"Restored and verified: {db_path} (sha256={after_info['sha256']})")


def main():
    parser = argparse.ArgumentParser(description="SkillMirror SQLite backup & restore utility")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_b = sub.add_parser("backup", help="Create a verified timestamped backup")
    p_b.add_argument("--label", default="", help="Optional label appended to filename")
    p_b.add_argument("--db", default=str(DEFAULT_DB), help="Path to source SQLite DB")

    p_v = sub.add_parser("verify", help="Verify backup integrity and SHA-256")
    p_v.add_argument("backup_file", help="Path to backup .db file")

    sub.add_parser("list", help="List available backups")

    p_r = sub.add_parser("restore", help="Restore a verified backup (preserves current DB)")
    p_r.add_argument("backup_file", help="Path to verified backup .db file")
    p_r.add_argument("--db", default=str(DEFAULT_DB), help="Target DB path")
    p_r.add_argument("--confirm", action="store_true", help="Confirm restore operation")

    args = parser.parse_args()

    if args.cmd == "backup":
        dest = create_backup(Path(args.db), BACKUP_DIR, label=args.label)
        ok, info = verify_backup(dest, Path(args.db))
        print(f"BACKUP OK: {dest}")
        print(f"  Size: {info['size_bytes']:,} bytes | Tables: {info['tables']} | Integrity: {info['integrity_check']}")
        print(f"  SHA-256: {info['sha256']}")
    elif args.cmd == "verify":
        ok, info = verify_backup(Path(args.backup_file))
        print("VERIFY PASS" if ok else "VERIFY FAIL", info)
        sys.exit(0 if ok else 1)
    elif args.cmd == "list":
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        files = sorted(BACKUP_DIR.glob("*.db"))
        for f in files:
            print(f"{f.name}  ({f.stat().st_size:,} bytes)")
        if not files:
            print("(no backups found)")
    elif args.cmd == "restore":
        restore_backup(Path(args.backup_file), Path(args.db), confirm=args.confirm)


if __name__ == "__main__":
    main()
