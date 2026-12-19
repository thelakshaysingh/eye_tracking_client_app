"""Start the VFC server so a Meta Quest on the same Wi-Fi can reach it.

    python3 serve.py

It listens on every network address (0.0.0.0), unlike `uvicorn app:app`, which is this laptop only.
It prints the address to type into the Unity app's RemoteConfig and the upload token the headset must send.
Stop it with Ctrl+C.
"""
import socket
import sys
from pathlib import Path

import uvicorn

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from relay.uploads import upload_token  # noqa: E402  (after the path line above)

PORT = 3000


def wifi_address():
    """The address other devices use to reach this laptop. Sends nothing: it only asks which network is in use."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return None


def main():
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", PORT)) == 0:
            sys.exit(f"Port {PORT} is busy. Is the server already running in another Terminal window?")

    ip, name = wifi_address(), socket.gethostname()
    print("\nVFC server")
    print(f"  This laptop:       http://localhost:{PORT}")
    if ip:
        print(f"  For the Quest:     http://{ip}:{PORT}      (the Quest must be on the same Wi-Fi)")
    else:
        print("  For the Quest:     no Wi-Fi address found. Is this laptop connected to Wi-Fi?")
    if name.endswith(".local"):
        print(f"  Or by name:        http://{name}:{PORT}")
    print(f"  Upload token:      {upload_token()}")
    print("\n  Everyone on this Wi-Fi can reach the sign-in page, and http:// is not encrypted: use made-up accounts here.")
    print("  The admin's password is in credentials.json (copy credentials.example.json); the admin creates the doctors.")
    print("  Press Ctrl+C to stop.\n")
    uvicorn.run("app:app", host="0.0.0.0", port=PORT, app_dir=str(HERE))


if __name__ == "__main__":
    main()
