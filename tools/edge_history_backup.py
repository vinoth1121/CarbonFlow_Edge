"""Online SQLite backup and integrity verification for the NEW local research history only."""
import argparse,os,sqlite3
from pathlib import Path
from contextlib import closing
from backend.app.services.edge_history import connect


def backup(destination,source=None):
    destination=Path(destination)
    fd=os.open(destination,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600);os.close(fd)
    try:
        with closing(connect(source)) as src,closing(sqlite3.connect(destination)) as dst:
            src.backup(dst)
            if dst.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise ValueError('backup failed integrity check')
            count=dst.execute('SELECT COUNT(*) FROM records').fetchone()[0]
        return count
    except Exception:
        destination.unlink();raise

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True);a=p.parse_args();print('Verified research history backup; records:',backup(a.output))
