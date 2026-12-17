"""The phone can borrow one live Skydive recorder, only for the current connection."""

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

from weave import skydive


class MicTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.mic = skydive.SkydiveMic()
        self.phone = Mock()
        self.original = {"index": 60, "source": 10}
        self.current = self.original.copy()
        self.proc = Mock(returncode=None, wait=AsyncMock())
        self.proc.stdin.is_closing.return_value = False
        self.proc.stdin.transport.get_write_buffer_size.return_value = 0
        self.enterContext(patch.object(skydive, "available", return_value=True))
        self.check = self.enterContext(patch.object(skydive, "check_live"))
        self.enterContext(patch.object(skydive, "recorder", side_effect=lambda: self.current.copy()))
        self.enterContext(patch.object(skydive, "source_index", return_value=20))
        self.enterContext(patch.object(asyncio, "create_subprocess_exec", return_value=self.proc))
        self.move = self.enterContext(patch.object(skydive, "move", side_effect=self.switch))

    def switch(self, stream, source):
        self.assertEqual(stream, self.current)
        self.current["source"] = source

    async def start(self):
        await self.mic.request(self.phone, dict(on=True, id=123))
        await asyncio.sleep(0)
        self.phone.send_json.assert_called_once_with(dict(t="skydive", on=True, id=123))

    async def test_only_owner_can_send_or_stop(self):
        await self.start()
        other = Mock()
        await self.mic.request(other, dict(on=True, id=2))
        self.assertFalse(other.send_json.call_args.args[0]["on"])
        await self.mic.stop(other)
        await self.mic.request(self.phone, dict(on=False, id=122))
        self.mic.feed(other, bytes(640))
        self.mic.feed(self.phone, bytes(641))
        self.mic.feed(self.phone, bytes(640))
        self.proc.stdin.write.assert_called_once_with(bytes(640))
        await self.mic.stop(self.phone)
        self.assertEqual(self.current, self.original)
        self.proc.kill.assert_called_once()
        self.assertIsNone(self.mic.owner)

    async def test_leave_manual_change_alone(self):
        await self.start()
        self.current["source"] = 50
        await self.mic.stop(self.phone)
        self.assertEqual(self.current["source"], 50)

    async def test_muted_session_never_moves(self):
        self.check.side_effect = ValueError("Muted")
        await self.mic.request(self.phone, dict(on=True, id=4))
        await self.mic.task
        self.move.assert_not_called()
        self.phone.send_json.assert_called_once_with(dict(t="skydive", on=False, error="Muted", id=4))

    async def test_only_the_skydive_service(self):
        stream = {"properties": {"application.name": "freefall", "application.process.id": "123"}}
        with patch.object(skydive.Path, "read_text", return_value="0::/app.slice/freefall.service\n"):
            self.assertFalse(skydive.is_recorder(stream))
        with patch.object(skydive.Path, "read_text", return_value="0::/app.slice/freefall-skydive.service\n"):
            self.assertTrue(skydive.is_recorder(stream))
