"""Run the fake headset in a terminal:

    .venv/bin/python -m simulator                 # talks to http://localhost:3000
    .venv/bin/python -m simulator --fast          # 1.5 s trials instead of 10 s
    .venv/bin/python -m simulator --milestone1    # behave like a Unity app without the test runner
    .venv/bin/python -m simulator --name sim2     # a second, separate headset
    .venv/bin/python -m simulator --reset         # forget the pairing
    .venv/bin/python -m simulator --no-upload     # don't send made-up trial CSVs

Ported from vr-vision-console/simulator. After each ok trial it uploads a made-up CSV with its device token,
like the Unity app will (POST /api/tests/{testId}/trials/{n}).

Keys (type a letter, then Enter):
    l  participant logs in as P099      x  participant presses Cancel
    k  participant keeps going          y  participant confirms Cancel
    d  drop the Wi-Fi for 5 s           q  quit

Like the Unity app's PlayerPrefs, it keeps its deviceId and token in simulator/.state-<name>.json.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Optional

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidURI

from relay import protocol as p
from relay.sample_trial import make_csv

from .headset import FakeHeadset

HERE = Path(__file__).resolve().parent


class SavedPrefs:
    """deviceId and deviceToken, kept between runs like Unity's PlayerPrefs."""

    def __init__(self, name: str, reset: bool, folder: Path = HERE):
        self.path = folder / f".state-{name}.json"
        data = {} if reset or not self.path.exists() else json.loads(self.path.read_text())
        self.device_id: str = data.get("deviceId") or f"sim-{uuid.uuid4()}"
        self.token: Optional[str] = data.get("deviceToken")
        self.save()

    def save(self) -> None:
        self.path.write_text(json.dumps({"deviceId": self.device_id, "deviceToken": self.token}, indent=2))


class Link:
    """The connection to the server: reconnects with backoff, like RemoteLink in Unity."""

    def __init__(self, server: str, prefs: SavedPrefs, headset_args: dict[str, Any]):
        self.server = server.rstrip("/")
        self.url = server.rstrip("/").replace("http", "ws", 1) + f"/ws?role=device&deviceId={prefs.device_id}"
        self.prefs = prefs
        self.ws: Optional[ClientConnection] = None
        self.session_id: Optional[str] = None
        self.headset = FakeHeadset(self.send, log=say, upload=self.upload if headset_args.pop("upload", True) else None,
                                   **headset_args)
        self.offline_until = 0.0
        self.last_code: Optional[str] = None

    async def send(self, type_: str, payload: dict[str, Any]) -> None:
        if self.ws is None:
            return                       # offline: like the real headset, the message is lost
        try:
            await self.ws.send(p.encode(p.make(type_, payload, self.session_id)))
        except ConnectionClosed:
            pass

    async def upload(self, test_id: str, trial: int, attempt: int, covered: str, rows: int) -> Optional[str]:
        """POST a made-up trial CSV with the device token, as the Unity app will. Returns the uploadId or None."""
        if not self.prefs.token:
            return None
        body = make_csv(rows=rows, trial=trial, eye_occluded=covered, seed=trial).encode()
        req = urllib.request.Request(f"{self.server}/api/tests/{test_id}/trials/{trial}?attempt={attempt}", data=body,
                                     method="POST", headers={"Authorization": f"Bearer {self.prefs.token}",
                                                             "Content-Type": "text/csv"})
        def send() -> Optional[str]:
            try:
                with urllib.request.urlopen(req, timeout=10) as res:
                    return json.loads(res.read())["uploadId"]
            except urllib.error.HTTPError as err:
                say(f"upload refused: {err.code} {err.read()[:200]!r}")
            except (OSError, ValueError, KeyError) as err:
                say(f"upload failed: {err}")
            return None
        upload_id = await asyncio.to_thread(send)
        if upload_id:
            say(f"uploaded {upload_id}")
        return upload_id

    async def run_forever(self) -> None:
        backoff = 1.0
        while True:
            loop = asyncio.get_running_loop()
            if loop.time() < self.offline_until:
                await asyncio.sleep(self.offline_until - loop.time())
            try:
                async with connect(self.url, open_timeout=5) as ws:
                    backoff = 1.0
                    await self._session(ws)
            except (OSError, ConnectionClosed, InvalidHandshake, InvalidURI, asyncio.TimeoutError) as err:
                say(f"not connected ({type(err).__name__}); retrying in {backoff:.0f} s")
            self.ws, self.session_id = None, None
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 15.0)

    async def _session(self, ws: ClientConnection) -> None:
        self.ws = ws
        hello = {"deviceId": self.prefs.device_id, "appVersion": "1.0", "model": "Quest Pro",
                 "battery": self.headset.battery, "appMode": "quest"}
        if self.prefs.token:
            hello["deviceToken"] = self.prefs.token
        await self.send("device.hello", hello)
        await self.headset.send_state()
        say("connected" + (" with a saved token" if self.prefs.token else ""))
        heartbeat = asyncio.create_task(self._state_every_minute())
        try:
            async for raw in ws:
                await self._on_message(json.loads(raw))
        finally:
            heartbeat.cancel()

    async def _state_every_minute(self) -> None:
        while True:
            await asyncio.sleep(60)
            await self.headset.send_state()

    async def _on_message(self, msg: dict[str, Any]) -> None:
        type_, payload = msg.get("type"), msg.get("payload", {})
        if type_ == "pair.code":
            code = self.last_code = payload["code"]
            say(f"\n    PAIR CODE  {code[:3]} {code[3:]}    (type it on the website)\n")
        elif type_ == "session.paired":
            self.session_id = msg.get("sessionId")
            if payload.get("deviceToken"):
                self.prefs.token = payload["deviceToken"]
                self.prefs.save()
                say("paired: token saved")
            else:
                say("reconnected with the saved token")
            await self.headset.send_state()
        elif type_ == "device.unpaired" or (type_ == "error" and payload.get("code") == p.ErrorCode.NOT_PAIRED
                                             and not self.session_id and self.prefs.token):
            self.prefs.token, self.session_id = None, None
            self.prefs.save()
            say("unpaired: token deleted, waiting for a new code")
        elif type_ == "error":
            say(f"server error: {payload.get('code')} {payload.get('message', '')}")
        else:
            if type_ in p.COMMANDS and type_ != "ping":
                say(f"<- {type_} {json.dumps(payload) if payload else ''}")
            await self.headset.handle(msg)

    async def drop_wifi(self) -> None:
        self.offline_until = asyncio.get_running_loop().time() + 5
        if self.ws:
            say("Wi-Fi dropped for 5 s")
            await self.ws.close()


def say(text: str) -> None:
    print(text, flush=True)


async def keyboard(link: Link) -> None:
    """Read one-letter commands from the terminal without blocking the connection."""
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    actions = {
        "l": lambda: link.headset.log_in("P099"),
        "x": link.headset.open_cancel,
        "k": link.headset.keep_going,
        "y": link.headset.confirm_cancel,
        "d": link.drop_wifi,
    }
    while line := await reader.readline():
        key = line.decode().strip().lower()
        if key == "q":
            raise SystemExit(0)
        if key in actions:
            await actions[key]()


async def main_async(args: argparse.Namespace) -> None:
    prefs = SavedPrefs(args.name, args.reset)
    battery = None if args.no_battery else 0.82
    link = Link(args.server, prefs, {"trial_seconds": 1.5 if args.fast else args.trial_seconds,
                                     "milestone1": args.milestone1, "gaze": args.gaze, "battery": battery,
                                     "upload": not args.no_upload})
    say(f"fake headset '{args.name}' · deviceId {prefs.device_id} · server {args.server}")
    tasks = [asyncio.create_task(link.run_forever())]
    if sys.stdin.isatty():
        tasks.append(asyncio.create_task(keyboard(link)))
    done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for task in done:
        task.result()


def main() -> None:
    parser = argparse.ArgumentParser(description="Fake VR Vision headset")
    parser.add_argument("--server", default="http://localhost:3000")
    parser.add_argument("--name", default="sim")
    parser.add_argument("--reset", action="store_true", help="forget the saved pairing")
    parser.add_argument("--fast", action="store_true", help="1.5 s trials")
    parser.add_argument("--trial-seconds", type=float, default=10.0)
    parser.add_argument("--milestone1", action="store_true", help="answer test commands with not_supported")
    parser.add_argument("--gaze", action="store_true", help="send gaze.preview at about 15 Hz")
    parser.add_argument("--no-upload", action="store_true", help="don't upload made-up trial CSVs")
    parser.add_argument("--no-battery", action="store_true", help="report battery as unknown, like the Unity editor")
    try:
        asyncio.run(main_async(parser.parse_args()))
    except (KeyboardInterrupt, SystemExit):
        print("bye")


if __name__ == "__main__":
    main()
