"""Checks for InputGlow. Needs nothing extra: python -m unittest discover -s tests"""
import asyncio
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import WSMsgType, WSServerHandshakeError
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app  # noqa: E402

LOCAL = {"Host": f"localhost:{app.PORT}"}
W, SHIFT, F8, F9, P = 0x57, 0x10, 0x77, 0x78, 0x50


class TempSettings(unittest.TestCase):
    """Every test gets its own settings.json, so yours is never touched."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "settings.json"
        patch = mock.patch.object(app, "settings_file", lambda: self.file)
        patch.start()
        self.addCleanup(patch.stop)


class Settings(TempSettings):
    def test_a_damaged_file_never_stops_the_app(self):
        for text in ("", "[]", "null", "5", "{", '{"color": "red", "size": "big", "corner": [], "hideKey": {}, "rgb": 1}'):
            self.file.write_text(text, encoding="utf-8")
            self.assertEqual(app.load_settings(), app.DEFAULTS, text)

    def test_good_values_survive_next_to_bad_ones(self):
        self.file.write_text('{"color": "#FF0000", "size": 9999, "old": 1, "hideKey": "F9"}', encoding="utf-8")
        s = app.load_settings()
        self.assertEqual((s["color"], s["size"], s["hideKey"]), ("#ff0000", 200, "F9"))
        self.assertNotIn("old", s)

    def test_save_and_load(self):
        s = dict(app.DEFAULTS, size=150)
        app.save_settings(s)
        self.assertEqual(app.load_settings(), s)
        self.assertEqual([f.name for f in self.file.parent.iterdir()], ["settings.json"])


class Input(TempSettings):
    def setUp(self):
        super().setUp()
        self.hub = app.Hub()
        self.sent = []
        self.hub.emit = self.sent.append
        self.state = app.InputState(self.hub)

    def test_a_held_key_is_sent_once(self):
        for down in (True, True, True, False):
            self.state.key(W, down)
        self.assertEqual(self.sent, [{"t": "key", "k": "w", "d": True}, {"t": "key", "k": "w", "d": False}])

    def test_other_keys_are_never_sent(self):
        self.state.key(P, True)
        self.assertEqual(self.sent, [])

    def test_nothing_is_sent_while_hidden(self):
        self.state.key(F8, True)
        self.state.key(F8, True)  # Windows repeats it: still one press
        self.state.key(F8, False)
        self.state.key(W, True)
        self.state.mouse(0x0001)
        self.assertEqual(self.sent, [{"t": "hidden", "v": True}])

    def test_the_hide_key_can_be_changed(self):
        self.hub.settings["hideKey"] = "F9"
        self.state.key(F8, True)
        self.assertFalse(self.hub.hidden)
        self.state.key(F9, True)
        self.assertTrue(self.hub.hidden)

    def test_keys_come_loose_when_windows_switches_screens(self):
        self.state.key(SHIFT, True)
        self.state.mouse(0x0001)
        self.sent.clear()
        self.state.release_all()
        self.assertCountEqual(self.sent, [{"t": "key", "k": "shift", "d": False}, {"t": "mouse", "b": "ml", "d": False}])
        self.sent.clear()
        self.state.key(SHIFT, True)  # the next press works straight away
        self.assertEqual(self.sent, [{"t": "key", "k": "shift", "d": True}])

    def test_every_mouse_button_and_the_wheel(self):
        for bit, (name, down) in app.InputState.MOUSE_BUTTONS.items():
            self.state.mouse(bit)
            self.assertEqual(self.sent[-1], {"t": "mouse", "b": name, "d": down})
        self.state.mouse(0x0400, -120)
        self.assertEqual(self.hub._wheel, -120)


class Server(TempSettings, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hub = app.Hub()
        self.hub.loop, self.hub.queue = asyncio.get_running_loop(), asyncio.Queue()
        self.client = TestClient(TestServer(app.make_app(self.hub)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_other_websites_are_blocked(self):
        for headers in ({**LOCAL, "Origin": "https://evil.example"}, {**LOCAL, "Origin": "null"}, {"Host": "evil.example:8765"}):
            with self.assertRaises(WSServerHandshakeError):
                await self.client.ws_connect("/ws", headers=headers)
        self.assertEqual((await self.client.get("/", headers={"Host": "evil.example"})).status, 403)

    async def test_pages_and_fonts(self):
        for path in ("/", "/overlay", "/fonts/Rajdhani-Bold.ttf"):
            self.assertEqual((await self.client.get(path, headers=LOCAL)).status, 200)
        self.assertEqual((await self.client.get("/fonts/app.py", headers=LOCAL)).status, 404)

    async def test_junk_messages_do_not_close_the_connection(self):
        ws = await self.client.ws_connect("/ws", headers=LOCAL)
        hello = await ws.receive_json()
        self.assertEqual((hello["t"], hello["reader"]), ("hello", "starting"))
        for junk in ("[]", "5", "null", "{", '{"t": "settings", "settings": 1}'):
            await ws.send_str(junk)
        await ws.send_json({"t": "settings", "settings": {"size": 120, "color": "red"}})
        msg = await ws.receive(timeout=3)
        self.assertEqual(msg.type, WSMsgType.TEXT)
        s = json.loads(msg.data)["settings"]
        self.assertEqual((s["size"], s["color"]), (120, app.DEFAULTS["color"]))

    async def test_dragging_a_slider_saves_once(self):
        with mock.patch.object(app, "save_settings") as save:
            for _ in range(20):
                self.hub.save_soon()
            await asyncio.sleep(0.5)
        self.assertEqual(save.call_count, 1)


class Pages(unittest.TestCase):
    def test_pages_know_what_the_app_knows(self):
        overlay = (ROOT / "web/overlay.html").read_text(encoding="utf-8")
        settings = (ROOT / "web/settings.html").read_text(encoding="utf-8")
        keys = json.loads(re.search(r"const hideKeys = (\[.*?\]);", settings)[1].replace("'", '"'))
        self.assertEqual(set(keys), set(app.HIDE_KEYS))
        for name, _ in app.InputState.MOUSE_BUTTONS.values():
            self.assertIn(f'id="{name}"', overlay)
        for text in (overlay, settings):
            self.assertNotRegex(text, r"https?://(?!' \+)")  # no outside requests


if __name__ == "__main__":
    unittest.main()
