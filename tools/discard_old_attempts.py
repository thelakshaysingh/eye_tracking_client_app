"""Clean up sessions recorded before 19 Dec 2026 (evening), when a repeat was saved beside the earlier recording.
Keeps only the newest recording of every test, under its plain name (left_sm_1_a2.csv -> left_sm_1.csv), and DELETES the
earlier ones. New uploads do this by themselves (relay/uploads.py).

    .venv/bin/python tools/discard_old_attempts.py           # show what would happen (nothing changes)
    .venv/bin/python tools/discard_old_attempts.py --apply   # delete and rename. This cannot be undone: back up first

Sessions open on a headset are skipped. Step 1 uploads (test01-...) are left alone. The attempts stay in the log.
"""
import re
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import datafiles  # noqa: E402
import storage  # noqa: E402
from relay import uploads  # noqa: E402


def main(apply: bool) -> None:
    with closing(storage.get_connection()) as conn:
        rows = [dict(r) for r in conn.execute("SELECT test_id, trial, attempt, path FROM trials ORDER BY test_id, trial, attempt").fetchall()]
    groups: dict = {}
    for r in rows:
        groups.setdefault((r["test_id"], r["trial"]), []).append(r)
    deleted = renamed = 0
    changed = set()
    for (test_id, trial), tries in groups.items():
        folder, newest = uploads.folder_of(test_id), tries[-1]
        if folder is None or storage.open_segment_of(test_id):
            continue
        now = storage.DATA_DIR / newest["path"]
        plain = folder / re.sub(r"_a\d+(?=\.csv$)", "", now.name)
        if len(tries) == 1 and plain == now:
            continue
        if not now.is_file():
            print(f"  the newest recording is missing, skipped: {newest['path']}")
            continue
        show = lambda path: path.relative_to(storage.DATA_DIR).as_posix()
        for old in tries[:-1]:
            print(f"  delete  {old['path']}  (attempt {old['attempt']})")
        if plain != now:
            print(f"  rename  {newest['path']}  ->  {show(plain)}")
        deleted += len(tries) - 1
        renamed += plain != now
        if apply:
            if plain != now:
                datafiles.move(now, plain)                 # takes the place of an earlier recording with that name
            with closing(storage.get_connection()) as conn:
                conn.execute("UPDATE trials SET path = ? WHERE test_id = ? AND trial = ? AND attempt = ?",
                             (show(plain), test_id, trial, newest["attempt"]))
                conn.execute("DELETE FROM trials WHERE test_id = ? AND trial = ? AND attempt < ?", (test_id, trial, newest["attempt"]))
                conn.commit()
            uploads.discard([old["path"] for old in tries[:-1]], keep=plain)
            changed.add(test_id)
    for test_id in changed:
        uploads.write_manifest(test_id)
    print(f"{deleted} file(s) {'deleted' if apply else 'to delete'}, {renamed} {'renamed' if apply else 'to rename'}"
          + ("" if apply else ". Nothing changed yet: run with --apply"))


if __name__ == "__main__":
    main("--apply" in sys.argv[1:])
