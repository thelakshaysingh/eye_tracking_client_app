"""Send one trial to the server the way the headset does, to check the server and the Wi-Fi without a Quest.

    python3 tools/send_sample.py                              made-up recording to http://localhost:3000
    python3 tools/send_sample.py --url http://192.168.1.20:3000        from another computer or a phone's Python
    python3 tools/send_sample.py --file test01_t01_a1.csv     a real recording copied off the headset
    python3 tools/send_sample.py --plain                      send plain CSV instead of gzip
    python3 tools/send_sample.py --token WRONG                should be refused (401)

The token is read from --token, then $VFC_UPLOAD_TOKEN, then data/upload_token.txt next to this folder.
"""
import argparse
import gzip
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

from relay.sample_trial import make_csv  # noqa: E402


def find_token(given):
    if given:
        return given
    if os.environ.get("VFC_UPLOAD_TOKEN"):
        return os.environ["VFC_UPLOAD_TOKEN"]
    saved = HERE / "data" / "upload_token.txt"
    return saved.read_text().strip() if saved.exists() else ""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://localhost:3000")
    ap.add_argument("--token")
    ap.add_argument("--test-id", default=time.strftime("sample-%Y%m%d-%H%M%S"))
    ap.add_argument("--trial", type=int, default=1)
    ap.add_argument("--attempt", type=int, default=1)
    ap.add_argument("--participant", default="P001")
    ap.add_argument("--file", help="send this CSV (or .csv.gz) instead of made-up data")
    ap.add_argument("--plain", action="store_true", help="send plain CSV, not gzip")
    ap.add_argument("--rows", type=int, default=1000)
    args = ap.parse_args()

    if args.file:
        raw = Path(args.file).read_bytes()
        body = raw if raw[:2] == b"\x1f\x8b" or args.plain else gzip.compress(raw)
    else:
        raw = make_csv(rows=args.rows, trial=args.trial).encode()
        body = raw if args.plain else gzip.compress(raw)

    url = f"{args.url.rstrip('/')}/api/tests/{args.test_id}/trials/{args.trial}?attempt={args.attempt}"
    request = urllib.request.Request(url, data=body, method="POST", headers={
        "Authorization": f"Bearer {find_token(args.token)}",
        "Content-Type": "text/csv" if args.plain else "application/gzip",
        "X-Participant": args.participant,
        "X-Device-Id": "desktop-sample",
    })
    print(f"POST {url}  ({len(body) // 1024} KB)")
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            print(response.status, json.dumps(json.loads(response.read()), indent=2))
    except urllib.error.HTTPError as err:
        print(err.code, err.read().decode(errors="replace"))
        sys.exit(1)
    except OSError as err:
        print("Could not reach the server:", err)
        sys.exit(2)


if __name__ == "__main__":
    main()
