"""SQLite consistent copy and integrity verification; no overwrite."""
import sqlite3,sys
from pathlib import Path
if __name__=='__main__':
    if len(sys.argv)!=3:raise SystemExit('Usage: python backup.py source.db backup.db')
    s,d=map(Path,sys.argv[1:]);
    if not s.is_file() or d.exists():raise SystemExit('Source missing or destination exists')
    with sqlite3.connect(s.resolve().as_uri()+'?mode=ro',uri=True) as a,sqlite3.connect(d) as b:
        a.backup(b);print('Integrity:',b.execute('PRAGMA integrity_check').fetchone()[0]);print('Foreign key violations:',len(b.execute('PRAGMA foreign_key_check').fetchall()))
