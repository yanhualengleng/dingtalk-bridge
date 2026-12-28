"""Offline unit tests for bridge message parsing / payload building.

Run: python3 -m unittest discover -s tests -v
No network and no dingtalk-stream SDK required.
"""

import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import bridge  # noqa: E402

SAMPLE = {
    "msgtype": "text",
    "text": {"content": "  帮我查一下明天的安排  "},
    "senderNick": "Lao",
    "senderId": "sender-1",
    "senderStaffId": "staff-1",
    "conversationId": "cid-1",
    "conversationType": "1",
    "msgId": "msg-1",
    "createAt": 1767000000000,
    "sessionWebhook": "https://example.invalid/session",
    "sessionWebhookExpiredTime": 1767003600000,
    "robotCode": "dingzjbh71dqnqhb7eb3",
}


class ParseMessageTest(unittest.TestCase):
    def test_parse_text_message(self):
        message = bridge.parse_message(SAMPLE)
        self.assertEqual(message["msgtype"], "text")
        self.assertEqual(message["text"], "帮我查一下明天的安排")
        self.assertEqual(message["senderNick"], "Lao")
        self.assertEqual(message["conversationId"], "cid-1")
        self.assertEqual(message["sessionWebhook"],
                         "https://example.invalid/session")
        self.assertEqual(message["sessionWebhookExpiredTime"], 1767003600000)

    def test_parse_json_string(self):
        message = bridge.parse_message(json.dumps(SAMPLE))
        self.assertEqual(message["msgId"], "msg-1")

    def test_parse_missing_fields(self):
        message = bridge.parse_message({})
        self.assertEqual(message["msgtype"], "")
        self.assertEqual(message["text"], "")
        self.assertEqual(message["sessionWebhook"], "")


class PayloadTest(unittest.TestCase):
    def test_build_forward_payload(self):
        payload = bridge.build_forward_payload(bridge.parse_message(SAMPLE))
        self.assertEqual(payload["source"], "dingtalk-stream")
        self.assertEqual(payload["text"], "帮我查一下明天的安排")
        self.assertEqual(payload["sender"]["nick"], "Lao")
        self.assertEqual(payload["sender"]["staffId"], "staff-1")
        self.assertEqual(payload["conversationId"], "cid-1")
        self.assertEqual(payload["sessionWebhookExpiredTime"], 1767003600000)
        json.dumps(payload)  # must be JSON-serializable


class HandleMessageTest(unittest.TestCase):
    def test_text_message_forwarded_and_acked(self):
        with mock.patch.object(bridge, "forward_payload",
                               return_value=True) as forward, \
             mock.patch.object(bridge, "reply_text",
                               return_value=True) as reply:
            payload = bridge.handle_message(SAMPLE, "https://example.invalid/inbox")
        self.assertIsNotNone(payload)
        forward.assert_called_once()
        self.assertEqual(forward.call_args[0][1],
                         "https://example.invalid/inbox")
        reply.assert_called_once_with("https://example.invalid/session",
                                      bridge.ACK_TEXT)

    def test_non_text_message_not_forwarded(self):
        sample = dict(SAMPLE, msgtype="picture", text=None)
        with mock.patch.object(bridge, "forward_payload") as forward, \
             mock.patch.object(bridge, "reply_text",
                               return_value=True) as reply:
            payload = bridge.handle_message(sample, "https://example.invalid/inbox")
        self.assertIsNone(payload)
        forward.assert_not_called()
        reply.assert_called_once_with("https://example.invalid/session",
                                      bridge.UNSUPPORTED_TEXT)

    def test_forward_without_inbox_url_logs_only(self):
        payload = bridge.build_forward_payload(bridge.parse_message(SAMPLE))
        self.assertFalse(bridge.forward_payload(payload, ""))


if __name__ == "__main__":
    unittest.main()
