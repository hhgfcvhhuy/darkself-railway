"""Offline regression tests. Never import bot.py or use real credentials."""
import ast
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from pathlib import Path

# Pyrogram expects an existing event loop at import time on newer Python.
asyncio.set_event_loop(asyncio.new_event_loop())
from pyrogram import Client

SOURCE = Path(__file__).resolve().parents[1] / "bot.py"


def load_definitions(*names, namespace=None):
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    selected = [node for node in tree.body if getattr(node, "name", None) in names]
    if len(selected) != len(names):
        raise AssertionError("Missing or duplicate definitions: " + repr(names))
    ns = {"Client": Client}
    if namespace:
        ns.update(namespace)
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(SOURCE), "exec"), ns)
    return ns


class ClientCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)

    def tearDown(self):
        self.loop.close()
        asyncio.set_event_loop(None)

    def test_self_session_client_can_be_constructed_on_declared_pyrogram(self):
        ns = load_definitions("_darkself_optional_client_kwargs", "ResilientClient")
        client = ns["ResilientClient"](
            "bot_123", api_id=12345, api_hash="test-only-not-a-credential",
            session_string="test-only-session", in_memory=False,
            workdir="/not-used-in-offline-constructor-test", no_updates=False,
            skip_updates=True, device_model="Desktop", system_version="Linux",
            app_version="test", lang_code="fa",
        )
        self.assertIsInstance(client, Client)
        self.assertFalse(client.no_updates)


class ActivationFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_delayed_activation_starts_and_notifies_automatically(self):
        clock = [1000.0]
        stored = {"session_string": "test-only-session", "activation_id": "test-activation",
                  "activation_ready_at": 1120.0}
        active = {}
        manager = SimpleNamespace(
            data={"users": {"123": stored}},
            is_banned=lambda uid: False, is_invalid_session_uid=lambda uid: False,
        )

        async def advance(seconds):
            clock[0] += seconds

        async def connect(*args):
            self.assertGreaterEqual(clock[0], 1120.0)
            active[123] = (SimpleNamespace(_darkself_activation_id="test-activation"), [])

        notify = AsyncMock()
        ns = load_definitions("start_bot_instance", "_activation_wait_left", namespace={
            "asyncio": SimpleNamespace(Lock=asyncio.Lock, sleep=advance),
            "time": SimpleNamespace(time=lambda: clock[0]),
            "data_manager": manager, "ACTIVE_BOTS": active, "SESSION_START_LOCKS": {},
            "_shard_assigns_to_me": lambda uid: True, "_db_decrypt": lambda value: value,
            "_start_bot_instance_now": AsyncMock(side_effect=connect),
            "_notify_activation_result": notify, "logger": Mock(),
        })
        await ns["start_bot_instance"]("test-only-session", "test-only-phone", 123, "stylized")
        self.assertEqual(clock[0], 1120.0)
        ns["_start_bot_instance_now"].assert_awaited_once()
        notify.assert_awaited_once_with(123, "test-activation", True)

    async def test_constructor_failure_is_logged_and_notified_without_deleting_session(self):
        stored = {"session_string": "test-only-session", "activation_id": "test-activation"}
        manager = SimpleNamespace(
            data={"users": {"123": stored}},
            is_banned=lambda uid: False, is_invalid_session_uid=lambda uid: False,
        )
        logger = Mock()
        notify = AsyncMock()
        namespace = {
            "asyncio": asyncio, "data_manager": manager, "ACTIVE_BOTS": {},
            "SESSION_START_LOCKS": {}, "_shard_assigns_to_me": lambda uid: True,
            "_db_decrypt": lambda value: value, "_activation_wait_left": lambda uid: 0,
            "_start_bot_instance_now": AsyncMock(side_effect=TypeError("constructor failure")),
            "_notify_activation_result": notify, "logger": logger,
        }
        ns = load_definitions("start_bot_instance", namespace=namespace)
        await ns["start_bot_instance"]("test-only-session", "test-only-phone", 123, "stylized")
        logger.exception.assert_called_once()
        notify.assert_awaited_once_with(123, "test-activation", False)
        self.assertEqual(stored["session_string"], "test-only-session")


if __name__ == "__main__":
    unittest.main()
