import json
import unittest
from argparse import Namespace
from unittest.mock import patch, Mock
from pathlib import Path

import bridge
import live_search as web


class RedTests(unittest.TestCase):
    def test_pcm(self):
        self.assertEqual(bridge.rms_pcm(bytes([0, 128])), 32768)
        self.assertEqual(bridge.rms_pcm(bridge.SILENCE), 0)
        self.assertEqual(bridge.FRAME_BYTES, 640)

    @patch("bridge.start_call")
    def test_speech_trigger(self, start):
        call = start.return_value
        call.stop.is_set.return_value = False
        call.started = call.last_assistant_voice = bridge.time.monotonic()
        call.mute_until.return_value = 0
        frame = bytes([0, 4]) * 320
        esp = Mock()
        esp.recv.side_effect = [frame[:17], frame[17:] + frame, frame, b""]
        args = Namespace(threshold=500, debug=False, idle=45, max_call=300, barge_in=False)
        bridge.handle_esp(esp, args, "test", "test")
        start.assert_called_once()
        self.assertEqual(call.ws.send_binary.call_count, 3)
        call.close.assert_called_once()

    def test_auth(self):
        client = web.app.test_client()
        self.assertEqual(client.get("/health").status_code, 200)
        self.assertEqual(client.post("/vapi/tools", json={}).status_code, 401)

    @patch.object(web, "WEBHOOK_SECRET", "test")
    @patch.object(web, "live_search", return_value="mock result")
    def test_tool(self, search):
        fn = json.loads(Path("vapi/search_live_web.json").read_text())["function"]
        for args in [{"query": "weather"}, '{"query":"weather"}']:
            item = {"id": "1", "function": {"name": fn["name"], "arguments": args}}
            msg = {"type": "tool-calls", "toolCallList": [item]}
            res = web.app.test_client().post("/vapi/tools", json={"message": msg},
                                              headers={"X-Nova-Secret": "test"})
            self.assertEqual(res.json["results"], [{"toolCallId": "1", "result": "mock result"}])
            search.assert_called_with("weather")

    def test_query_limit(self):
        with patch.object(web, "API_KEY", "test"), self.assertRaises(ValueError):
            web.live_search("x" * 351)
