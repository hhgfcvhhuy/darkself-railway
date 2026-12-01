"""Offline coverage of the actual activation code; Telegram I/O is mocked."""
import ast
import asyncio
import binascii
import logging
import os
import random
import re
import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from test_login_activation import Client, SOURCE, load_definitions
from pyrogram import filters
from pyrogram.handlers import MessageHandler, RawUpdateHandler
from pyrogram.errors import (AuthKeyUnregistered, UserDeactivated, UserDeactivatedBan,
                             SessionRevoked, AuthKeyInvalid, FloodWait)


class Manager:
    def __init__(self, user=None):
        self.data = {"users": {"123": user or {}}, "global_bot_status": True}
        self.saves = 0
        self.banned = False
        self.invalid = False
        self.delete_session = Mock()

    def get_user_data(self, uid):
        return self.data["users"][str(uid)]

    def save_data(self):
        self.saves += 1

    def update_user_data(self, uid, values):
        self.get_user_data(uid).update(values)

    def is_banned(self, uid):
        return self.banned

    def is_invalid_session_uid(self, uid):
        return self.invalid

    def get_admins(self):
        return []


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.manager = Manager()
        self.now = [1000.0]
        self.ns = load_definitions("_safe_session_start_allowed", namespace={
            "time": SimpleNamespace(time=lambda: self.now[0]),
            "SESSION_START_THROTTLE": {}, "data_manager": self.manager,
        })

    def test_first_attempt_is_allowed_and_recorded(self):
        self.assertTrue(self.ns["_safe_session_start_allowed"](123))
        self.assertEqual(self.manager.get_user_data(123)["last_start_attempt_ts"], 1000)
        self.assertEqual(self.manager.saves, 1)

    def test_duplicate_within_twenty_seconds_is_blocked(self):
        self.assertTrue(self.ns["_safe_session_start_allowed"](123))
        self.now[0] += 19
        self.assertFalse(self.ns["_safe_session_start_allowed"](123))

    def test_attempt_after_cooldown_is_allowed(self):
        self.ns["_safe_session_start_allowed"](123)
        self.now[0] += 20
        self.assertTrue(self.ns["_safe_session_start_allowed"](123))

    def test_persisted_cooldown_is_respected_after_restart(self):
        self.manager.get_user_data(123)["last_start_attempt_ts"] = 995
        self.assertFalse(self.ns["_safe_session_start_allowed"](123))
        self.manager.delete_session.assert_not_called()


class ActivationStateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.clock = [1000.0]
        self.user = {"activation_id": "current", "session_string": "offline-session",
                     "activation_ready_at": 1120.0}
        self.manager = Manager(self.user)
        self.active = {}
        self.start = AsyncMock()
        self.notify = AsyncMock()
        self.after_sleep = lambda: None

        async def sleep(seconds):
            self.clock[0] += seconds
            self.after_sleep()

        self.ns = load_definitions("start_bot_instance", "_activation_wait_left", namespace={
            "asyncio": SimpleNamespace(Lock=asyncio.Lock, sleep=sleep),
            "time": SimpleNamespace(time=lambda: self.clock[0]),
            "data_manager": self.manager, "ACTIVE_BOTS": self.active,
            "SESSION_START_LOCKS": {}, "_shard_assigns_to_me": lambda uid: True,
            "_db_decrypt": lambda value: value, "_start_bot_instance_now": self.start,
            "_notify_activation_result": self.notify, "logger": Mock(),
        })

    async def run_activation(self):
        await self.ns["start_bot_instance"]("offline-session", "offline-phone", 123, "stylized")

    async def test_deleted_session_during_wait_cancels_connection(self):
        self.after_sleep = lambda: self.user.update(session_string="")
        await self.run_activation()
        self.start.assert_not_awaited()
        self.notify.assert_not_awaited()

    async def test_stale_session_argument_is_ignored(self):
        self.user["session_string"] = "replacement-session"
        await self.run_activation()
        self.start.assert_not_awaited()

    async def test_existing_matching_client_is_not_started_twice(self):
        self.user["activation_ready_at"] = 0
        self.active[123] = (SimpleNamespace(_darkself_activation_id="current"), [])
        await self.run_activation()
        self.start.assert_not_awaited()
        self.notify.assert_awaited_once_with(123, "current", True)

    async def test_banned_user_is_not_connected(self):
        self.user["activation_ready_at"] = 0
        self.manager.banned = True
        await self.run_activation()
        self.start.assert_not_awaited()

    async def test_disabled_service_is_not_connected(self):
        self.user["activation_ready_at"] = 0
        self.manager.data["global_bot_status"] = False
        await self.run_activation()
        self.start.assert_not_awaited()

    async def test_other_shard_is_not_connected(self):
        self.ns["_shard_assigns_to_me"] = lambda uid: False
        await self.run_activation()
        self.start.assert_not_awaited()


class NotificationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.user = {"activation_id": "current", "activation_notice_pending": True,
                     "activation_notice_chat": 123}
        self.manager = Manager(self.user)
        self.active = {}
        self.api = AsyncMock(return_value={"ok": True})
        self.ns = load_definitions("_notify_activation_result", namespace={
            "data_manager": self.manager, "ACTIVE_BOTS": self.active,
            "_activation_wait_left": lambda uid: 0, "bot_api_request": self.api,
            "_commit_and_broadcast_shards": Mock(),
        })

    async def test_success_message_requires_an_active_session(self):
        await self.ns["_notify_activation_result"](123, "current", True)
        self.api.assert_not_awaited()

    async def test_no_result_message_before_activation_deadline(self):
        self.ns["_activation_wait_left"] = lambda uid: 30
        await self.ns["_notify_activation_result"](123, "current", False)
        self.api.assert_not_awaited()

    async def test_success_message_is_sent_once(self):
        self.active[123] = (object(), [])
        await self.ns["_notify_activation_result"](123, "current", True)
        await self.ns["_notify_activation_result"](123, "current", True)
        self.api.assert_awaited_once()
        self.assertFalse(self.user["activation_notice_pending"])

    async def test_old_activation_cannot_send_result(self):
        await self.ns["_notify_activation_result"](123, "old", False)
        self.api.assert_not_awaited()

    async def test_failure_notice_does_not_delete_or_reset_session(self):
        self.user["session_string"] = "offline-session"
        await self.ns["_notify_activation_result"](123, "current", False)
        self.api.assert_awaited_once()
        self.assertTrue(self.user["activation_failure_notified"])
        self.assertEqual(self.user["session_string"], "offline-session")
        self.manager.delete_session.assert_not_called()

    async def test_failed_delivery_remains_pending_for_retry(self):
        self.api.return_value = {"ok": False}
        await self.ns["_notify_activation_result"](123, "current", False)
        self.assertTrue(self.user["activation_notice_pending"])
        self.assertFalse(self.user.get("activation_failure_notified", False))


class RealClientStartupTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_constructor_and_handler_registration_reach_client_start(self):
        # Run the actual startup function with actual Pyrogram Client, filters and
        # handlers. Only Telegram I/O and unrelated background jobs are replaced.
        async def no_job(*args, **kwargs):
            return None

        source_tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
        startup = next(node for node in source_tree.body
                       if getattr(node, "name", None) == "_start_bot_instance_now")
        ns = {}
        # Supply callback names without importing the production module, which
        # would initialize the manager bot and read real environment/database.
        for call in ast.walk(startup):
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Name):
                if call.func.id in ("MessageHandler", "RawUpdateHandler") and call.args:
                    if isinstance(call.args[0], ast.Name):
                        ns[call.args[0].id] = no_job
        for name in ("update_profile_clock", "anti_login_task", "status_action_task",
                     "tabchi_controller_loop", "tabchi_repeater_loop",
                     "private_channel_save_jobs_loop", "avatar_loop"):
            ns[name] = no_job
        manager = Manager({"activation_id": "current"})
        active = {}
        with tempfile.TemporaryDirectory() as workdir:
            ns.update({
                "asyncio": asyncio, "os": os, "random": SimpleNamespace(uniform=lambda *args: 0),
                "re": re, "binascii": binascii, "struct": struct,
                "data_manager": manager, "ACTIVE_BOTS": active,
                "ROOT_ADMIN": 999, "SESSIONS_DIR": workdir, "psutil": None,
                "API_ID": 12345, "API_HASH": "offline-only-not-a-real-credential",
                "filters": filters, "MessageHandler": MessageHandler,
                "RawUpdateHandler": RawUpdateHandler, "logger": Mock(),
                "_shard_assigns_to_me": lambda uid: True,
                "_safe_session_start_allowed": lambda uid: True,
                "_load_target_reply_texts": Mock(), "_get_client_fingerprint": lambda uid: {},
                "_load_user_states": Mock(), "_report_guard_start_session": Mock(),
                "AuthKeyUnregistered": AuthKeyUnregistered, "UserDeactivated": UserDeactivated,
                "UserDeactivatedBan": UserDeactivatedBan, "SessionRevoked": SessionRevoked,
                "AuthKeyInvalid": AuthKeyInvalid, "FloodWait": FloodWait,
            })
            ns = load_definitions("_darkself_optional_client_kwargs", "ResilientClient",
                                  "me_cmd", "_start_bot_instance_now", namespace=ns)
            with patch.object(Client, "start", new_callable=AsyncMock) as start:
                await ns["_start_bot_instance_now"]("offline-session", "offline-phone", 123, "stylized")
            start.assert_awaited_once()
            self.assertIn(123, active)
            self.assertIsInstance(active[123][0], Client)
            self.assertEqual(active[123][0]._darkself_activation_id, "current")
            self.assertEqual(len(active[123][1]), 7)
            await asyncio.gather(*active[123][1])
            manager.delete_session.assert_not_called()
            ns["logger"].exception.assert_not_called()


if __name__ == "__main__":
    unittest.main()
