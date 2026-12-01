"""Unit tests for tools/chat bridge.py (in-game ChatManager2 bridge and CommunityZ relay)."""

from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CHAT_BRIDGE_PATH = REPO_ROOT / "tools" / "chat bridge.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("test_chat_bridge_mod", str(CHAT_BRIDGE_PATH))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestChatBridge(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="heinz_cb_test_")
        self._old_data_dir = os.environ.get("HEINZ_DATA_DIR")
        os.environ["HEINZ_DATA_DIR"] = self._tmp.name
        self.cb = _load_mod()

    def tearDown(self) -> None:
        if self._old_data_dir is None:
            os.environ.pop("HEINZ_DATA_DIR", None)
        else:
            os.environ["HEINZ_DATA_DIR"] = self._old_data_dir
        self._tmp.cleanup()

    def test_sanitize_outbound_message_validation(self) -> None:
        ok, err = self.cb.sanitize_outbound_message("   \n\t  ")
        self.assertFalse(ok)
        self.assertIn("empty", err.lower())

        ok2, err2 = self.cb.sanitize_outbound_message("x" * 501)
        self.assertFalse(ok2)
        self.assertIn("500", err2)

        ok3, cleaned = self.cb.sanitize_outbound_message("Hello\r\nWorld\x07!")
        self.assertTrue(ok3)
        self.assertEqual(cleaned, "Hello World!")

    def test_config_roundtrip_filters_invalid_channels(self) -> None:
        default_cfg = self.cb.load_chat_bridge_config()
        self.assertFalse(default_cfg["enabled"])
        self.assertEqual(default_cfg["channels"], ["alliance", "dm", "group"])

        saved = self.cb.save_chat_bridge_config(
            enabled=True,
            channels=["alliance", "invalid_channel", "country"],
            allow_web_send=False,
        )
        self.assertTrue(saved["enabled"])
        self.assertEqual(saved["channels"], ["alliance", "country"])
        self.assertFalse(saved["allow_web_send"])

        reloaded = self.cb.load_chat_bridge_config()
        self.assertEqual(reloaded["channels"], ["alliance", "country"])
        self.assertFalse(reloaded["allow_web_send"])

    def test_send_chat_message_rate_limits_bursts(self) -> None:
        calls: list[tuple[int, str]] = []

        def fake_eval(pid: int, lua: str) -> tuple[bool, str]:
            calls.append((pid, lua))
            return True, json.dumps({"ok": True, "roomId": "alliance_702_test", "lastSeqId": 42})

        r1 = self.cb.send_chat_message(9991, "alliance_702_test", "First msg", min_interval_sec=10.0, eval_fn=fake_eval)
        self.assertTrue(r1["ok"])
        self.assertEqual(len(calls), 1)
        self.assertIn("SendChatMsg", calls[0][1])

        r2 = self.cb.send_chat_message(9991, "alliance_702_test", "Burst msg", min_interval_sec=10.0, eval_fn=fake_eval)
        self.assertFalse(r2["ok"])
        self.assertEqual(r2.get("code"), "RATE_LIMITED")
        self.assertEqual(len(calls), 1)

    def test_relay_run_once_pushes_and_delivers_outbox_with_channel_guard(self) -> None:
        self.cb.save_chat_bridge_config(enabled=True, channels=["alliance"], allow_web_send=True)

        fake_snap = {
            "ok": True,
            "connected": True,
            "status": 3,
            "playerUid": "1000000001000999",
            "playerName": "Tester",
            "allianceTag": "TEST",
            "serverId": 702,
            "rooms": [
                {
                    "roomId": "alliance_702_abc",
                    "group": "alliance",
                    "category": "alliance",
                    "displayName": "[TEST] Alliance Chat",
                    "otherUid": "",
                    "isPrivate": False,
                    "isPin": 0,
                    "msgCount": 1,
                    "lastSeqId": 10,
                    "lastMsgTime": 1700000000000,
                    "lastSender": "Ally1",
                    "lastPreview": "Rally now",
                }
            ],
            "messages": {
                "alliance_702_abc": [
                    {
                        "roomId": "alliance_702_abc",
                        "seqId": 10,
                        "serverTime": 1700000000000,
                        "sendLocalTime": 1700000000,
                        "senderUid": "1000000001000888",
                        "senderName": "Ally1",
                        "senderAlliance": "TEST",
                        "senderHq": 30,
                        "senderServer": 702,
                        "isSelf": False,
                        "msg": "Rally now",
                        "translatedMsg": "",
                        "post": 0,
                        "group": "alliance",
                        "revert": 0,
                        "isAt": False,
                    }
                ]
            },
        }

        def fake_eval(pid: int, lua: str) -> tuple[bool, str]:
            if "SendChatMsg" in lua:
                return True, json.dumps({"ok": True, "roomId": "alliance_702_abc", "lastSeqId": 11})
            return True, json.dumps(fake_snap)

        api_calls: list[tuple[str, str, dict]] = []

        def fake_api(method: str, path: str, body=None, bearer_token=None, timeout=6.0):
            api_calls.append((method, path, body or {}))
            if path == "/api/chat-bridge/push":
                return {"ok": True, "bridgedRooms": 1}
            if path == "/api/chat-bridge/pull-outbox":
                return {
                    "ok": True,
                    "items": [
                        {"id": "cb_1", "roomId": "alliance_702_abc", "text": "On my way"},
                        {"id": "cb_2", "roomId": "country_702", "text": "Blocked channel"},
                    ],
                }
            if path == "/api/chat-bridge/ack":
                return {"ok": True, "updated": 2}
            return {"ok": False, "error": "unexpected"}

        relay = self.cb.ChatBridgeRelay(
            get_target_pid=lambda: 9992,
            is_enhanced_active=lambda: True,
            get_bearer_token=lambda: "mock-desktop-bearer",
            api_request=fake_api,
            eval_fn=fake_eval,
        )
        res = relay.run_once()
        self.assertTrue(res["ok"])
        self.assertEqual(res["bridged_rooms"], 1)
        self.assertEqual(res["delivered"], 1)

        ack_call = next(b for (_m, p, b) in api_calls if p == "/api/chat-bridge/ack")
        acks_by_id = {a["id"]: a for a in ack_call["acks"]}
        self.assertEqual(acks_by_id["cb_1"]["status"], "sent")
        self.assertEqual(acks_by_id["cb_2"]["status"], "failed")
        self.assertIn("not opted into", acks_by_id["cb_2"]["error"])

    def test_relay_skips_when_enhanced_inactive_or_no_token(self) -> None:
        self.cb.save_chat_bridge_config(enabled=True)
        relay = self.cb.ChatBridgeRelay(
            get_target_pid=lambda: 9993,
            is_enhanced_active=lambda: False,
            get_bearer_token=lambda: "mock-desktop-bearer",
            api_request=lambda *_a, **_k: {"ok": True},
        )
        res = relay.run_once()
        self.assertFalse(res["ok"])
        self.assertEqual(res["skipped"], "enhanced_inactive")

    def test_enrich_strips_tmp_tags_and_decodes_rich_cards_stickers_and_photos(self) -> None:
        # 1. Mention with Unity TMP tags stripped cleanly
        m_mention = self.cb.enrich_chat_message({
            "post": 0,
            "msg": "<color=#3982c6><link=abc><u>@Eggman74</u></link> </color>congratulations",
            "displayMsg": "",
            "translatedMsg": "",
        })
        self.assertEqual(m_mention["msg"], "@Eggman74 congratulations")
        self.assertNotIn("<color", m_mention["msg"])
        self.assertIsNone(m_mention["richCard"])

        # 2. Truck rich card + coords
        m_truck = self.cb.enrich_chat_message({
            "post": 604,
            "msg": "?",
            "displayMsg": "State 695[KGR7]Pilot's A Truck",
            "attachmentId": json.dumps({"sid": 695, "x": 435, "y": 304, "power": 94872194, "quality": 4, "truckCfgId": 120}),
        })
        self.assertEqual(m_truck["richCard"]["kind"], "truck")
        self.assertEqual(m_truck["richCard"]["iconKey"], "truck")
        self.assertIn("Tier A", m_truck["richCard"]["subtitle"])
        self.assertEqual(m_truck["coords"], {"state": 695, "x": 435, "y": 304})

        # 3. Dynamic sticker (<e:4;6/> -> Joy Dice Roll 6)
        m_sticker = self.cb.enrich_chat_message({
            "post": 334,
            "msg": "<e:4;6/>",
            "displayMsg": "",
        })
        self.assertIsNotNone(m_sticker["sticker"])
        self.assertEqual(m_sticker["sticker"]["iconKey"], "chat_emoji_4")
        self.assertIn("Roll 6", m_sticker["sticker"]["name"])

        # 4. Shared photo (post 335 -> live CDN URL)
        m_photo = self.cb.enrich_chat_message({
            "post": 335,
            "msg": "?",
            "displayMsg": "[Image]",
            "imageInfo": "20261201/abcd1234|558|738|jpg|387|511",
            "imgBaseUrl": "https://lm-s3.omnilojoapps.com/chat/",
        })
        self.assertIsNotNone(m_photo["image"])
        self.assertEqual(m_photo["image"]["url"], "https://lm-s3.omnilojoapps.com/chat/20261201/abcd1234.jpg")
        self.assertEqual(m_photo["image"]["thumbUrl"], "https://lm-s3.omnilojoapps.com/chat/20261201/abcd1234_small.jpg")

    def test_revert_chat_message_sends_chat_revert_packet(self) -> None:
        captured: list[str] = []

        def fake_eval(_pid: int, lua: str) -> tuple[bool, str]:
            captured.append(lua)
            return True, json.dumps({"ok": True, "roomId": "alliance_702_demo", "seqId": 77})

        res = self.cb.revert_chat_message(9991, "alliance_702_demo", 77, eval_fn=fake_eval)
        self.assertTrue(res["ok"])
        self.assertEqual(len(captured), 1)
        self.assertIn("ChatRevert", captured[0])
        self.assertIn("msgSeq = seq", captured[0])


if __name__ == "__main__":
    unittest.main()
