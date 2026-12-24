"""Opens the built InputGlow.exe on Windows and checks that it really reads a key.

Only used by the automatic tests on GitHub. The key press here is made by this test, never by InputGlow.
Usage: python tests/smoke_windows.py dist/InputGlow.exe
"""
import asyncio
import ctypes
import subprocess
import sys

import aiohttp

URL = "http://localhost:8765"
KEY_W, KEY_UP = 0x57, 0x0002


async def connect(session):
    for _ in range(60):
        try:
            return await session.ws_connect(f"{URL}/ws")
        except aiohttp.ClientError:
            await asyncio.sleep(0.5)
    raise SystemExit("InputGlow did not start within 30 seconds")


async def wait_for(ws, wanted, seconds=10):
    async with asyncio.timeout(seconds):
        while True:
            msg = await ws.receive_json()
            if wanted(msg):
                return msg


async def main(exe):
    async with aiohttp.ClientSession() as session:
        ws = await connect(session)
        hello = await ws.receive_json()
        if hello["reader"] != "ok":
            await wait_for(ws, lambda m: m == {"t": "reader", "v": "ok"})
        print("The input reader is running")

        user32 = ctypes.windll.user32
        user32.keybd_event(KEY_W, 0x11, 0, 0)
        await wait_for(ws, lambda m: m == {"t": "key", "k": "w", "d": True})
        user32.keybd_event(KEY_W, 0x11, KEY_UP, 0)
        await wait_for(ws, lambda m: m == {"t": "key", "k": "w", "d": False})
        print("Pressing and letting go of W reaches the overlay")

        second = await asyncio.to_thread(subprocess.run, [exe, "--no-browser"], capture_output=True, text=True, timeout=60)
        assert "already open" in second.stdout, second.stdout
        print("A second copy says it is already open")


if __name__ == "__main__":
    app = subprocess.Popen([sys.argv[1], "--no-browser"])
    try:
        asyncio.run(main(sys.argv[1]))
    finally:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(app.pid)], check=False)
