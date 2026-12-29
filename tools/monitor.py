"""`monitor`: the live status of the VFC server in a terminal (29 Dec 2026). View only: it changes nothing.

    monitor            on the VM (deploy/azure/setup.sh makes the command)        q quits
    monitor --once     print the screen once and stop

It reads http://127.0.0.1:3000/api/monitor once a second (relay/watch.py says what is in it and who may read it), and asks the
web server on this machine for https://<site>/api/health every 15 s, which also tells how long the certificate is still good.
On a laptop:  VFC_MONITOR=1 .venv/bin/python serve.py   and in a second window   .venv/bin/python tools/monitor.py
Needs `rich`. Everything that comes from the server is printed as plain text, never as commands for the terminal.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import select
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
from datetime import datetime

from rich import box
from rich.console import Console, Group
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

GREEN, RED, AMBER, BLUE, DIM, PLAIN, TRACK = "#7ee787", "#ff7b72", "#e3b341", "#79c0ff", "#7d8590", "#e6edf3", "#30363d"
LEVELS = {"good": GREEN, "bad": RED, "warn": AMBER, "file": BLUE}
TEST_SECONDS = 20
POOR_GAZE = 80
SITE_EVERY_S = 15
SERVICES_EVERY_S = 5
SPARK = "▁▂▃▄▅▆▇█"

# What a request is, in words: first match wins.
WHAT = [(re.compile(p), words) for p, words in (
    (r"POST /api/login$", "sign-in"), (r"POST /api/logout$", "sign-out"), (r"\w+ /api/me", "own account"),
    (r"GET /api/headsets$", "headset status"), (r"POST /api/headsets/.*/command", "command to a headset"), (r"\w+ /api/(headsets|pair)", "headset settings"),
    (r"POST /api/tests/.*/trials/", "recording upload"), (r"GET /api/tests/.*/trace", "gaze graph"), (r"GET /api/tests/.*/file", "recording download"),
    (r"GET /api/tests/.*/download", "session ZIP"), (r"GET /api/tests/.*/session", "session record"), (r"\w+ /api/tests/.*/vfc", "VFC chart"),
    (r"POST /api/tests/.*/fill", "fill in tests"), (r"GET /api/tests/", "list of recordings"), (r"\w+ /api/participants/.*/reports", "report"),
    (r"POST /api/participants/.*/start", "session start"), (r"\w+ /api/participants", "participants"), (r"GET /api/sessions", "list of sessions"),
    (r"\w+ /api/admin", "admin console"), (r"GET /api/health", "health check"), (r"GET /api/device/ping", "headset check"),
    (r"GET /api/", "website data"), (r"GET /(admin)?$", "page opened"), (r"GET /static/", "website file"))]


# ---------------- small pieces ----------------
def t(*parts) -> Text:
    return Text.assemble(*parts, no_wrap=True, overflow="ellipsis")


def panel(body, title: str, color: str) -> Panel:
    return Panel(body, title=Text(title, f"bold {PLAIN}"), title_align="left", border_style=color, box=box.ROUNDED, padding=(0, 1))


def bar(part: float, width: int, color: str) -> list:
    full = round(min(1, max(0, part)) * width)
    return [("━" * full, color), ("━" * (width - full), TRACK)]


def dot(ok: bool | None) -> tuple:
    return ("● ", GREEN if ok else DIM if ok is None else RED)


def grid(*widths) -> Table:
    table = Table.grid(padding=(0, 2), expand=False)
    for width in widths:
        table.add_column(width=width, no_wrap=True)
    return table


def clock(iso: str | None) -> str:
    return (iso or "")[11:16]


def when(iso: str | None, now: str) -> str:
    """12:19 today, else 28 Dec 12:19."""
    if not iso:
        return "never"
    return clock(iso) if iso[:10] == now[:10] else datetime.fromisoformat(iso).strftime("%-d %b %H:%M")


def span(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60} min" if minutes < 1440 else f"{minutes // 1440} d {minutes % 1440 // 60} h"


def size(count: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if count < 1000:
            return f"{count:.0f} {unit}" if unit != "GB" or count >= 10 else f"{count:.1f} {unit}"
        count /= 1000
    return f"{count:.1f} TB"


def battery(level: float | None, width: int = 6) -> list:
    if level is None:
        return [("battery ?", DIM)]
    return [*bar(level, width, RED if level < .3 else AMBER if level < .5 else GREEN), f" {round(level * 100)}%"]


# ---------------- sessions ----------------
STATUS = {"running": ("RECORDING", GREEN), "paused": ("PAUSED", AMBER), "review": ("REVIEW", BLUE), "loading": ("LOADING", BLUE),
          "ready": ("READY", BLUE), "confirmingCancel": ("CANCEL?", AMBER), "done": ("DONE", BLUE), "login": ("STARTING", BLUE)}
PAUSED = {"doctor": "paused by the doctor", "headsetRemoved": "headset taken off", "rest": "rest between the eyes"}
KIND = {"smooth": "smooth", "saccadic": "saccadic"}


def status_of(s: dict) -> tuple[str, str]:
    return ("OFFLINE", RED) if not s["online"] else STATUS.get(s["status"], (str(s["status"]).upper(), BLUE))


def test_name(s: dict) -> str:
    item = next((i for i in s["plan"] if i["trial"] == s["trial"]), None)
    if not item:
        return ""
    number = ((item["test"] or 1) - 1) % 6 + 1
    return f"{str(item['eye']).capitalize()} eye, {KIND.get(item['kind'], item['kind'])} {number}"


def cells(s: dict, eye: str, gap: str = "") -> list:
    out, mine = [], [i for i in s["plan"] if i["eye"] == eye]
    for n, i in enumerate(mine):
        if n and i["kind"] != mine[n - 1]["kind"]:
            out.append("  " if gap else " ")
        if i["trial"] == s["trial"] and s["status"] in ("running", "paused"):
            out.append(("▶", f"bold {AMBER}"))
        elif i["result"] == "ok":
            out.append(("■", RED if i["trial"] in s["poor"] else GREEN))
        else:
            out.append(("×", AMBER) if i["result"] == "skipped" else ("·", DIM))
        out.append(gap)
    return out


def progress(s: dict, width: int, color: str) -> Text:
    if s["status"] == "paused":
        return t("  ", (PAUSED.get(s["pauseReason"], "paused"), AMBER))
    if s["seconds"] is None:
        done = sum(i["result"] == "ok" for i in s["plan"])
        return t("  ", (f"{done} of {len(s['plan'])} tests recorded" if s["plan"] else "", DIM))
    at = min(s["seconds"], TEST_SECONDS)
    return t("  ", *bar(at / TEST_SECONDS, max(8, width - 18), color), (f" 00:{at:02} / 00:{TEST_SECONDS}", color))


def where(s: dict) -> Text:
    repeat = ("  repeat", BLUE) if s["phase"] == "retake" else ""
    if not s["trial"]:
        return t("  ", ("Between tests", PLAIN))
    return t("  ", (f"Test {s['trial']} of {s['total']}", f"bold {PLAIN}"), f"  {test_name(s)}", repeat)


def eyes_of(s: dict) -> list[str]:
    return [e for e in ("left", "right") if any(i["eye"] == e for i in s["plan"])]


def session_block(s: dict, width: int) -> list[Text]:
    word, color = status_of(s)
    row = ["  "]
    for eye in eyes_of(s):
        row += [(f"{eye.capitalize()}  ", DIM), *cells(s, eye), "   "]
    return [t(("● ", color), (f"{word:<10}", f"bold {color}"), (s["id"] or "typed on headset", f"bold {PLAIN}"), "  ", (s["doctor"] or "", DIM), "  ", s["name"], "  ",
              *battery(s["battery"])), where(s), progress(s, width, color), t(*row)]


def session_large(s: dict, width: int) -> list[Text]:
    word, color = status_of(s)
    lines = [t(("● ", color), (word, f"bold {color}"), "   ", (s["id"] or "typed on headset", f"bold {PLAIN}"), "  ", (s["doctor"] or "", DIM)), Text(),
             where(s), progress(s, width, color), Text()]
    if s["plan"]:
        first = [i for i in s["plan"] if i["eye"] == eyes_of(s)[0]] if eyes_of(s) else []
        if len({i["kind"] for i in first}) == 2 and len(first) == 12:
            lines.append(t(("         smooth        saccadic", DIM)))
        lines += [t("  ", f"{eye.capitalize():<7}", *cells(s, eye, " ")) for eye in eyes_of(s)]
        lines += [LEGEND, Text()]
    return lines + [t("  ", ("Headset  ", DIM), s["name"], "  ", ("online", GREEN) if s["online"] else ("offline", RED), "   ", ("Battery ", DIM),
                      *battery(s["battery"], 10))]


LEGEND = t("  ", ("■", GREEN), (" done  ", DIM), ("■", RED), (" poor gaze  ", DIM), ("×", AMBER), (" skipped  ", DIM), ("▶", AMBER), (" now  · to do", DIM))


def sessions_panel(d: dict, width: int, height: int) -> Panel:
    """One session large; two or three as blocks; more as one line each; none: the headsets."""
    all_, inner, room = d["sessions"], width - 4, height - 2
    if not all_:
        lines = [t(("Nobody is being tested", PLAIN)), Text(), t(("Headsets", DIM) if d["headsets"] else ("No headset is paired", DIM))]
        for h in d["headsets"]:
            state = ("online", GREEN) if h["online"] else (f"last seen {when(h['lastSeen'], d['now'])}", DIM)
            lines.append(t(dot(True if h["online"] else None), f"{h['name'][:22]:<22}  ", *(battery(h["battery"]) if h["online"] else []), "  ", state))
        return panel(Group(*lines[:room]), "Live sessions", DIM)
    if len(all_) == 1:
        lines = session_large(all_[0], inner)
        if len(lines) > room:
            lines = session_block(all_[0], inner)
    else:
        blocks = [session_block(s, inner) for s in all_]
        gap = 1 if sum(map(len, blocks)) + len(blocks) - 1 <= room else 0
        if sum(map(len, blocks)) + gap * (len(blocks) - 1) <= room:
            lines = [line for n, b in enumerate(blocks) for line in ([Text()] * gap if n else []) + b]
            if len(lines) + 2 <= room:
                lines += [Text(), LEGEND]
        else:
            lines = []
            for s in all_:
                word, color = status_of(s)
                low = s["battery"] is not None and s["battery"] < .3
                lines.append(t(("● ", color), (f"{word:<10}", f"bold {color}"), (f"{s['id'] or 'typed':<6}", f"bold {PLAIN}"), f"{s['trial'] or '–':>3} of {s['total']}  ",
                               f"{s['name'][:18]:<18} ", (f"{round((s['battery'] or 0) * 100)}%" if s["battery"] is not None else "?", RED if low else PLAIN)))
            if len(lines) > room:
                lines = lines[:room - 1] + [t((f"and {len(lines) - room + 1} more", AMBER))]
    return panel(Group(*lines), "Live session" if len(all_) == 1 else f"Live sessions ({len(all_)})", AMBER)


# ---------------- traffic, health, recordings, activity ----------------
def traffic_graph(minutes: list[int], width: int, height: int) -> list[Text]:
    """The last hour as a filled graph of dots (braille: 2 x 4 dots in each letter)."""
    top = next(n for n in (10, 20, 30, 60, 100, 200, 300, 600, 1000, 2000, 5000, 10**4, 10**5, 10**9) if n >= max(minutes, default=0))
    wide, columns = width - 6, (width - 6) * 2
    values = [minutes[min(len(minutes) - 1, i * len(minutes) // columns)] / top * height * 4 for i in range(columns)] if minutes else [0] * columns
    lines = []
    for y in range(height):
        label = top if y == 0 else top // 2 if y == height // 2 and height > 3 else 0 if y == height - 1 else ""
        part, level = [(f"{label:>5} ", DIM)], (height - y) / height
        letters = ""
        for x in range(wide):
            dots = 0
            for side, bits in ((0, (1, 2, 4, 64)), (1, (8, 16, 32, 128))):
                for k, bit in enumerate(bits):
                    if values[x * 2 + side] > (height - 1 - y) * 4 + (3 - k):
                        dots |= bit
            letters += chr(0x2800 + dots) if dots else " "
        lines.append(t(*part, (letters, RED if level > .85 else AMBER if level > .6 else GREEN)))
    return lines + [t(("      1 hour ago" + "now".rjust(max(4, wide - 10)), DIM))]


def traffic_panel(d: dict, width: int, height: int) -> Panel:
    tr, table = d["traffic"], grid(10, None)
    average = f", {tr['averageMs']} ms on average" if tr["averageMs"] is not None else ""
    slow = tr["slowest"]
    table.add_row(Text("Now", DIM), t(f"{tr['lastMinute']} in the last minute{average}"))
    table.add_row(Text("Signed in", DIM), t(", ".join(d["signedIn"]) or "nobody"))
    table.add_row(Text("Slowest", DIM), t(f"{what_is(slow['method'], slow['path'])}, {slow['ms']} ms" if slow else "–"))
    table.add_row(Text("Failed", DIM), t((str(tr["failed"]), AMBER if tr["failed"] else PLAIN), " in the last hour"))
    room = height - 2 - 4 - 1
    graph = traffic_graph(tr["minutes"], width - 4, room - 1) if room >= 4 else []
    return panel(Group(*graph, *([Text()] if graph else []), table), "Website traffic, requests a minute", GREEN)


def health_panel(d: dict | None, extra: dict, width: int, short: bool = False) -> Panel:
    site, services, table = extra.get("site") or {}, extra.get("services") or {}, grid(10, None)
    def row(name, *parts): table.add_row(Text(name, DIM), t(*parts))
    if extra.get("site_name"):
        if not site:
            row("Website", dot(None), "checking")
        elif site["ok"]:
            most = max(site["history"]) or 1
            row("Website", dot(True), ("up", GREEN), f"  {site['ms']} ms  ", ("".join(SPARK[min(7, int(v / most * 7.99))] for v in site["history"][-max(5, width - 36):]), BLUE))
        else:
            row("Website", dot(False), ("not answering ", RED), site["error"])
    if services:
        bad = [f"{name} {state}" for name, state in services.items() if state != "active"]
        if bad:
            row("Services", dot(False), (", ".join(bad), RED))
    if not d:
        row("Server", dot(False), ("not answering on this machine", RED))
        return panel(table, "Health", RED)
    row("Server", dot(True), ("up", GREEN), f"  {span(d['upSeconds'])}" + (f", {d['memoryMb']} MB memory" if d["memoryMb"] else ""))
    row("Database", dot(True), ("up", GREEN), f"  {d['databaseMs']:g} ms")
    if site.get("days") is not None:
        row("HTTPS", (("● ", GREEN if site["days"] > 14 else AMBER if site["days"] > 3 else RED)), f"{site['days']} days left")
    row("Errors", ("● ", AMBER if d["errors"] else GREEN), (str(d["errors"]), AMBER if d["errors"] else PLAIN), " in the last 24 h")
    if not short:
        used = d["disk"]["used"] / d["disk"]["total"]
        row("Disk", *bar(used, 18 if width > 50 else 8, RED if used > .9 else AMBER if used > .75 else GREEN), f" {used:.0%}, {size(d['disk']['free'])} free")
        row("Recordings", f"{d['files']} files, {size(d['bytes'])}")
    return panel(table, "Health", BLUE)


def recordings_panel(d: dict, rows: int) -> Panel:
    table = Table(box=None, padding=(0, 1), header_style=DIM, expand=True)
    for name, side in (("Time", "left"), ("ID", "left"), ("Test", "left"), ("Rows", "right"), ("Gaze", "right"), ("Model file", "left")):
        table.add_column(name, justify=side, no_wrap=True)
    for r in d["recordings"][:max(0, rows - 1)]:
        empty = r["modelEmpty"]
        model = Text("–", DIM) if empty is None else t(("✓", GREEN), (f" {empty} empty" if empty else "", DIM))
        table.add_row(Text(when(r["at"], d["now"])), Text(r["id"]), Text(r["test"]), Text(str(r["rows"]), AMBER if r["short"] else PLAIN),
                      Text(f"{r['valid']:.0f}%", RED if r["valid"] < POOR_GAZE else GREEN), model)
    return panel(table if d["recordings"] else Text("No recordings yet", DIM), "Latest recordings", GREEN)


def activity_lines(d: dict) -> list[Text]:
    return [t((f"{when(line['at'], d['now']):>5}  ", DIM), (line["event"], LEVELS.get(line["level"], PLAIN)), f"  {line['text']}",
              (f"  ×{line['times']}" if line.get("times", 1) > 1 else "", DIM)) for line in d["log"]]


def what_is(method: str, path: str) -> str:
    return next((words for pattern, words in WHAT if pattern.match(f"{method} {path}")), f"{method} {path}")


def requests_table(d: dict, view: dict, rows: int, width: int) -> Table:
    table = Table(box=None, padding=(0, 1), header_style=DIM, expand=True)
    wide = width >= 105
    for name, side, ratio in (("Time", "left", None), ("Result", "left", None), ("Speed", "right", None), ("Who", "left", None), ("Address", "left", None),
                              ("Request", "left", 1), *([("What it is", "left", None)] if wide else [])):
        table.add_column(name, justify=side, no_wrap=True, ratio=ratio, overflow="ellipsis")
    shown = [r for r in d["requests"] if r["status"] >= 400] if view["errors"] else d["requests"]
    view["scroll"] = max(0, min(view["scroll"], len(shown) - rows + 1))
    for r in shown[view["scroll"]:view["scroll"] + rows - 1]:
        status, api = r["status"], r["path"].startswith("/api/")
        words = {401: "not signed in", 404: "doesn't exist"}.get(status) or what_is(r["method"], r["path"])
        if status == 401 and r["path"] == "/api/login":
            words = "wrong password"
        table.add_row(Text(r["at"], DIM), Text(str(status), RED if status >= 500 else AMBER if status >= 400 else GREEN),
                      Text(f"{r['ms']} ms", AMBER if r["ms"] > 1000 else PLAIN), Text(r["who"] or ("not signed in" if api else "–")), Text(r["address"]),
                      Text(f"{r['method']} {r['path']}"), *([Text(words if not words.startswith(r["method"]) else "", DIM)] if wide else []))
    return table


# ---------------- the screen ----------------
def header(d: dict | None, extra: dict, view: dict, width: int) -> Table:
    top = Table.grid(expand=True)
    for side in ("left", "center", "right"):
        top.add_column(justify=side, no_wrap=True)
    if not d:
        message = t(("The server is not answering", f"bold {RED}"))
    elif extra.get("stale"):
        message = t((f"The server stopped answering {span(extra['stale']) if extra['stale'] >= 60 else str(round(extra['stale'])) + ' s'} ago", f"bold {RED}"))
    elif d["sessions"]:
        n = len(d["sessions"])
        message = t((f"{n} session{'s' if n > 1 else ''} open: do not update" + (" the server" if width >= 100 else ""), f"bold {AMBER}"))
    else:
        message = t(("No session open: safe to update", GREEN))
    now = datetime.fromisoformat(d["now"]) if d else datetime.now()
    frozen = ("FROZEN  ", f"bold {BLUE}") if view["frozen"] else ""
    left = t((" monitor", f"bold {GREEN}"), (f"  {extra['site_name']}" if extra.get("site_name") and width >= 100 else "", DIM))
    top.add_row(left, message, t(frozen, now.strftime("%a %-d %b  %H:%M:%S " if width >= 100 else "%H:%M:%S ")))
    return top


def footer(view: dict) -> Text:
    keys = {"main": (("q", "quit"), ("r", "every request"), ("l", "full log"), ("p", "freeze")),
            "requests": (("q", "back"), ("e", "all" if view["errors"] else "only errors"), ("p", "freeze"), ("↑ ↓", "scroll")),
            "log": (("q", "back"), ("p", "freeze"), ("↑ ↓", "scroll"))}[view["page"]]
    return t(" ", *(part for key, words in keys for part in ((key, BLUE), f" {words}   ")), ("view only", DIM))


def screen(d: dict | None, extra: dict, view: dict, width: int, height: int) -> Layout:
    """The whole screen for this window size. d: the server's answer (None = none yet or not answering)."""
    page = Layout()
    room = height - 2
    if not d:
        body = Layout(Group(health_panel(None, extra, width), Text(), t("  ", (extra.get("error") or "Waiting for the server", PLAIN)),
                            t(("  Its last messages:  ", DIM), "sudo journalctl -u vfc -n 50 --no-pager")))
    elif view["page"] == "requests":
        body = Layout(panel(requests_table(d, view, room - 2, width), "Requests with an error" if view["errors"] else "Every request, newest first", GREEN))
    elif view["page"] == "log":
        lines = activity_lines(d)
        view["scroll"] = max(0, min(view["scroll"], len(lines) - (room - 2)))
        body = Layout(panel(Group(*lines[view["scroll"]:view["scroll"] + room - 2]), "Full log, newest first", DIM))
    else:
        body = Layout()
        if width >= 105 and height >= 28:
            top, middle = min(15, room - 9 - 5), 9
            last = room - top - middle
            half = width // 2
            rows = [Layout(size=top), Layout(size=middle), Layout(panel(Group(*activity_lines(d)[:last - 2]), "Activity", DIM), size=last)]
            rows[0].split_row(Layout(sessions_panel(d, half, top)), Layout(traffic_panel(d, width - half, top)))
            rows[1].split_row(Layout(health_panel(d, extra, half)), Layout(recordings_panel(d, middle - 2)))
        else:                                        # a small window or a phone: one column, the most useful parts first
            need = 6 if len(d["sessions"]) == 1 else 2 + max(4, 4 * len(d["sessions"]))
            first = max(4, min(need, room - 5))
            health = 8 if room - first >= 12 else 0
            rows = [Layout(sessions_panel(d, width, first), size=first)]
            if health:
                rows.append(Layout(health_panel(d, extra, width, short=True), size=health))
            left = room - first - health
            if left >= 3:
                rows.append(Layout(panel(Group(*activity_lines(d)[:left - 2]), "Activity", DIM), size=left))
        body.split_column(*rows)
    page.split_column(Layout(header(d, extra, view, width), size=1), body, Layout(footer(view), size=1))
    return page


# ---------------- reading ----------------
class Reader:
    """Three small loops in the background, so a slow answer never freezes the screen."""

    def __init__(self, port: int, site: str | None, address: str):
        self.port, self.site_name, self.address = port, site, address
        self.data: dict | None = None
        self.answered = 0.0
        self.error: str | None = None
        self.site: dict | None = None
        self.services: dict = {}
        self.history: list[int] = []

    def read_server(self) -> None:
        link = http.client.HTTPConnection("127.0.0.1", self.port, timeout=4)
        try:
            link.request("GET", "/api/monitor", headers={"User-Agent": "vfc-monitor"})
            answer = link.getresponse()
            body = answer.read()
            if answer.status == 404:
                self.error = "The server runs, but doesn't offer its live status (an older version, or VFC_MONITOR=1 is not set)"
            elif answer.status != 200:
                self.error = f"The server answered with error {answer.status}. The database may be unreachable"
            else:
                self.data, self.answered, self.error = json.loads(body), time.monotonic(), None
        except (OSError, http.client.HTTPException, ValueError) as err:
            self.error = f"No answer on port {self.port}: {err}"
        finally:
            link.close()

    def read_site(self) -> None:
        """Through the web server and its certificate, on this machine. It can't see a closed firewall or a wrong DNS name."""
        begun = time.perf_counter()
        try:
            with socket.create_connection((self.address, 443), timeout=8) as raw, \
                    ssl.create_default_context().wrap_socket(raw, server_hostname=self.site_name) as link:
                link.sendall(f"GET /api/health HTTP/1.1\r\nHost: {self.site_name}\r\nUser-Agent: vfc-monitor\r\nConnection: close\r\n\r\n".encode())
                line = link.recv(200).split(b"\r\n")[0].decode("latin-1")
                ends = ssl.cert_time_to_seconds(link.getpeercert()["notAfter"])
            ms = round((time.perf_counter() - begun) * 1000)
            self.history = (self.history + [ms])[-60:]
            code = (line.split(" ") + ["?"])[1]
            self.site = {"ok": code == "200", "ms": ms, "days": int((ends - time.time()) // 86400), "history": self.history, "error": f"answer {code}"}
        except ssl.SSLCertVerificationError as err:
            self.site = {"ok": False, "error": f"certificate: {err.verify_message}"}
        except (OSError, ValueError) as err:
            self.site = {"ok": False, "error": str(err)}

    def read_services(self) -> None:
        try:
            out = subprocess.run(["systemctl", "is-active", "vfc", "caddy"], capture_output=True, text=True, timeout=4).stdout.split()
            self.services = dict(zip(("vfc", "caddy"), out))
        except (OSError, subprocess.SubprocessError):
            self.services = {}

    def start(self) -> None:
        def loop(read, every):
            while True:
                try:
                    read()
                except Exception as err:             # one bad answer must not end the loop
                    self.error = f"{type(err).__name__}: {err}"
                time.sleep(every)
        jobs = [(self.read_server, 1)]
        if self.site_name:
            jobs.append((self.read_site, SITE_EVERY_S))
        if shutil.which("systemctl"):
            jobs.append((self.read_services, SERVICES_EVERY_S))
        for job in jobs:
            threading.Thread(target=loop, args=job, daemon=True).start()

    def now(self) -> tuple[dict | None, dict]:
        """(the server's answer, the rest). An answer that is over a minute old is no longer shown."""
        old = time.monotonic() - self.answered if self.data else 0
        data = self.data if old < 60 else None
        return data, {"site_name": self.site_name, "site": self.site, "services": self.services, "error": self.error,
                      "stale": old if data and old > 6 else None}


def press(key: str, view: dict) -> bool:
    """What a key does. False = quit."""
    page = view["page"]
    if key == "\x03" or (page == "main" and key in ("q", "Q", "\x1b")):
        return False
    if key in ("q", "Q", "\x1b"):
        view.update(page="main", scroll=0)
    elif key in "rR":
        view.update(page="requests", scroll=0)
    elif key in "lL":
        view.update(page="log", scroll=0)
    elif key in "eE" and page == "requests":
        view.update(errors=not view["errors"], scroll=0)
    elif key in "pP":
        view["frozen"] = not view["frozen"]
    elif key in ("\x1b[A", "\x1bOA"):
        view["scroll"] = max(0, view["scroll"] - 1)
    elif key in ("\x1b[B", "\x1bOB"):
        view["scroll"] += 1
    elif key == "\x1b[5~":
        view["scroll"] = max(0, view["scroll"] - 20)
    elif key == "\x1b[6~":
        view["scroll"] += 20
    return True


def keys_in(raw: str) -> list[str]:
    return re.findall(r"\x1b[\[O][0-9;]*[A-Za-z~]|\x1b|[^\x1b]", raw)


def main() -> None:
    options = argparse.ArgumentParser(prog="monitor", description="Live status of the VFC server. View only.")
    options.add_argument("--site", help="the website's name, to check it over https")
    options.add_argument("--site-address", default="127.0.0.1", help="where to reach it (default: this machine)")
    options.add_argument("--port", type=int, default=3000, help="the server's own port (default 3000)")
    options.add_argument("--once", action="store_true", help="print the screen once and stop")
    given = options.parse_args()
    reader = Reader(given.port, given.site, given.site_address)
    view = {"page": "main", "scroll": 0, "errors": False, "frozen": False}
    console = Console()
    if given.once or not (sys.stdin.isatty() and sys.stdout.isatty()):
        reader.read_server()
        if given.site:
            reader.read_site()
        if shutil.which("systemctl"):
            reader.read_services()
        width, height = max(console.width, 60), max(console.height, 34)
        console.print(screen(*reader.now(), view, width, height), height=height, width=width)
        return

    import termios
    import tty
    reader.start()
    before = termios.tcgetattr(sys.stdin)
    try:
        tty.setcbreak(sys.stdin)
        with Live(console=console, screen=True, auto_refresh=False) as live:
            shown = reader.now()
            while True:
                if not view["frozen"]:
                    shown = reader.now()
                live.update(screen(*shown, view, console.width, console.height), refresh=True)
                if select.select([sys.stdin], [], [], 0.5)[0]:
                    raw = os.read(sys.stdin.fileno(), 64).decode("utf-8", "ignore")
                    if not raw or not all([press(key, view) for key in keys_in(raw)]):
                        return
    except KeyboardInterrupt:
        pass
    finally:
        termios.tcsetattr(sys.stdin, termios.TCSADRAIN, before)


if __name__ == "__main__":
    main()
