"""Feed the running Skydive tray's recorder without changing the desktop's default source."""

import asyncio
import json
import os
from pathlib import Path
import secrets
import shutil
import sys
import time

from .proc import run


def tray():
    return Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "freefall/app.sock"


def available():
    return sys.platform == "linux" and tray().is_socket() and all(shutil.which(c) for c in ("pw-cat", "pactl"))


async def check_live():
    reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(tray()), 1)
    try:
        writer.write(b'{"cmd":"status"}\n')
        status = json.loads(await asyncio.wait_for(reader.readline(), 1))
    finally:
        writer.close()
    if status.get("skydive") != "live":
        raise ValueError("Connect Skydive in the PC tray first")
    if status.get("micEnabled") is not True:
        raise ValueError("Unmute Skydive in the PC tray first")


def is_recorder(stream):
    props = stream["properties"]
    if props.get("application.name") != "freefall":
        return False
    try:
        pid = int(props["application.process.id"])
        group = Path(f"/proc/{pid}/cgroup").read_text()
        return any(line.endswith("/freefall-skydive.service") for line in group.splitlines())
    except (KeyError, ValueError, OSError):
        return False


async def recorder():
    data = await run("pactl", "-f", "json", "list", "source-outputs", timeout=1)
    streams = [s for s in json.loads(data or "[]") if is_recorder(s)]
    if len(streams) != 1:
        raise ValueError("Couldn't find a single Skydive microphone")
    return streams[0]


async def source_index(name):
    for row in (await run("pactl", "list", "short", "sources", timeout=1)).splitlines():
        fields = row.split("\t")
        if len(fields) > 1 and fields[1] == name:
            return int(fields[0])
    return None


async def move(stream, target):
    # WirePlumber applies a successful pactl request asynchronously.
    await run("pactl", "move-source-output", str(stream["index"]), str(target), timeout=1)
    for _ in range(12):
        await asyncio.sleep(.04)
        current = await recorder()
        if current["index"] != stream["index"]:
            break
        if current["source"] == target:
            return
    raise ValueError("Couldn't switch Skydive's microphone")


class SkydiveMic:
    """One owner across all paired phones. Never carry a route into a new tray session."""

    def __init__(self):
        self.owner = self.task = self.pipe = None
        self.done = asyncio.Event()

    async def request(self, session, msg):
        number = msg.get("id")
        if type(number) is not int:
            return
        if msg.get("on") is not True:
            if self.owner is session and self.number == number:
                await self.stop(session)
            return
        if self.owner or not available():
            error = "Skydive mic is busy" if self.owner else "Skydive tray is unavailable"
            session.send_json(dict(t="skydive", id=number, on=False, error=error))
            return
        self.owner, self.number = session, number
        self.done.clear()
        self.task = asyncio.create_task(self.route())

    async def stop(self, session):
        if self.owner is session:
            self.done.set()
            await self.task

    def feed(self, session, data):
        if self.owner is session and self.pipe and not self.done.is_set() and 0 < len(data) <= 640 and len(data) % 2 == 0:
            if not self.pipe.is_closing() and self.pipe.transport.get_write_buffer_size() < 3200:
                self.pipe.write(data)
                self.last = time.monotonic()

    async def route(self):
        error = "Couldn't connect to Skydive"
        try:
            await self.stream()
        except json.JSONDecodeError:
            pass
        except ValueError as exc:
            error = str(exc)
        except OSError:
            pass
        finally:
            session, self.owner = self.owner, None
            if not self.done.is_set():
                session.send_json(dict(t="skydive", id=self.number, on=False, error=error))

    async def stream(self):
        await check_live()
        original = await recorder()
        name = "weave_mic_" + secrets.token_hex(6)
        # A virtual source has no playback path to the speakers. It dies with pw-cat.
        proc = await asyncio.create_subprocess_exec(
            "pw-cat", "-p", "--raw", "--rate=16000", "--channels=1", "--format=s16",
            "--latency=40ms", "--target=0", "-P",
            f'{{ media.class=Audio/Source node.name={name} node.description="Weave phone" priority.session=1 }}',
            "-", stdin=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        index = None
        try:
            for _ in range(20):
                if self.done.is_set() or proc.returncode is not None:
                    return
                index = await source_index(name)
                if index is not None:
                    break
                await asyncio.sleep(.05)
            if index is None or self.done.is_set():
                return
            await move(original, index)
            self.last = time.monotonic()
            while not self.done.is_set():
                current = await recorder()
                if current["index"] != original["index"] or current["source"] != index:
                    raise ValueError("Skydive's microphone changed")
                await check_live()
                if not self.pipe:
                    self.pipe = proc.stdin
                    self.owner.send_json(dict(t="skydive", id=self.number, on=True))
                if proc.returncode is not None or time.monotonic() - self.last > 4:
                    raise ValueError("Lost the phone microphone")
                try:
                    await asyncio.wait_for(self.done.wait(), 1)
                except asyncio.TimeoutError:
                    pass
        finally:
            self.pipe = None
            try:
                if index is not None:
                    # Respect a manual switch, or a different session opened since the tap.
                    current = await recorder()
                    if current["index"] == original["index"] and current["source"] == index:
                        await move(current, original["source"])
            finally:
                if proc.returncode is None:
                    proc.kill()
                await proc.wait()
