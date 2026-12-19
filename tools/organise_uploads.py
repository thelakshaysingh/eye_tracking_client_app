"""Move uploaded trials of console tests into the folder convention (relay/uploads.py):
    data/doctors/<username>/<ID>/<YYYY-MM-DD_HH-MM-SS>/<left|right>_<sm|sa>_<N>.csv
and update their paths in data/vfc.db. Step 1 uploads (headset-made IDs such as test01-...) stay where they are.

    .venv/bin/python tools/organise_uploads.py           # show what would move (nothing changes)
    .venv/bin/python tools/organise_uploads.py --apply   # move the files and update the database

Moving participants from before doctor accounts into doctor1's folder is done by the server itself at its start
(storage.give_old_participants).

A file that is already in its session folder keeps its name, whatever it is (left_t01, left_sm_1_a2, replaced/...).

Files are moved, never copied or deleted. Old folders left empty are removed when possible.
"""
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import storage  # noqa: E402
from relay.uploads import destination, folder_of  # noqa: E402


def main(apply: bool) -> None:
    with closing(storage.get_connection()) as conn:
        rows = conn.execute("SELECT test_id, trial, attempt, eye_occluded, path FROM trials ORDER BY received_at").fetchall()
        moved = 0
        for r in rows:
            old = storage.DATA_DIR / r["path"]
            if storage.test_info(r["test_id"]) and folder_of(r["test_id"]) is None:
                print(f"  its participant has no doctor yet, skipped: {r['path']}")
                continue
            if folder_of(r["test_id"]) and storage.inside(old, folder_of(r["test_id"])):
                continue
            new = destination(r["test_id"], r["trial"], r["attempt"], r["eye_occluded"])
            if new == old:
                continue
            if not old.is_file():
                print(f"  missing, skipped: {r['path']}")
                continue
            if new.exists():
                print(f"  already there, skipped: {new.relative_to(storage.DATA_DIR)}")
                continue
            print(f"  {r['path']}  ->  {new.relative_to(storage.DATA_DIR)}")
            if apply:
                new.parent.mkdir(parents=True, exist_ok=True)
                old.replace(new)
                conn.execute("UPDATE trials SET path = ? WHERE test_id = ? AND trial = ? AND attempt = ?",
                             (str(new.relative_to(storage.DATA_DIR)), r["test_id"], r["trial"], r["attempt"]))
                conn.commit()
                try:
                    old.parent.rmdir()          # only if now empty
                except OSError:
                    pass
            moved += 1
    print(f"{moved} file(s) {'moved' if apply else 'to move (run with --apply)'}")


if __name__ == "__main__":
    main("--apply" in sys.argv[1:])
