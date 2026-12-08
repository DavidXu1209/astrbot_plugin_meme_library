"""Offline adapter tests: fake AstrBot hooks, real catalogue and selection."""

import asyncio
import base64
import importlib.util
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import AsyncMock, patch


PLUGIN_ROOT = Path(__file__).resolve().parents[1]
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a8XcAAAAASUVORK5CYII="
)


class Plain:
    def __init__(self, text):
        self.text = text


class Image:
    @classmethod
    def fromFileSystem(cls, path):
        value = cls()
        value.path = path
        return value


class Result:
    def __init__(self, chain, llm=False):
        self.chain = chain
        self.llm = llm

    def is_llm_result(self):
        return self.llm


class Event:
    def __init__(self, *, private=False, admin=False, platform="aiocqhttp", session="synthetic:group"):
        self.private = private
        self.admin = admin
        self.platform = platform
        self.unified_msg_origin = session
        self.sender = "synthetic-sender"
        self.self_id = "synthetic-bot"
        self.message_obj = types.SimpleNamespace(raw_message={"message_type": "group"})
        self.is_wake = False
        self.message = "今天挺开心"
        self.result = None
        self.extras = {}

    def get_platform_name(self):
        return self.platform

    def is_private_chat(self):
        return self.private

    def is_admin(self):
        return self.admin

    def get_sender_id(self):
        return self.sender

    def get_self_id(self):
        return self.self_id

    def get_message_str(self):
        return self.message

    def get_result(self):
        return self.result

    def get_extra(self, name):
        return self.extras.get(name)

    def plain_result(self, text):
        return Result([Plain(text)])

    def chain_result(self, chain):
        return Result(chain)


class Storage:
    def __init__(self):
        self.values = {}

    async def get_async(self, *, scope, scope_id, key, default):
        return self.values.get((scope_id, key), default)


class Star:
    def __init__(self, context):
        self.context = context


class StarTools:
    root = None

    @classmethod
    def get_data_dir(cls, name):
        return cls.root


class CustomFilter:
    def __init__(self, raise_error=True):
        pass


def decorator(name):
    def factory(*args, **kwargs):
        def apply(function):
            function.hooks = getattr(function, "hooks", []) + [(name, args, kwargs)]
            return function
        return apply
    return factory


def fake_module(name, **members):
    module = types.ModuleType(name)
    module.__dict__.update(members)
    return module


def load_adapter():
    namespace = "offline_meme_adapter"
    package = fake_module(namespace)
    package.__path__ = [str(PLUGIN_ROOT)]
    hooks = types.SimpleNamespace(**{
        name: decorator(name) for name in (
            "custom_filter", "on_llm_request", "on_decorating_result", "command",
            "permission_type", "event_message_type",
        )
    })
    hooks.EventMessageType = types.SimpleNamespace(PRIVATE_MESSAGE="private")
    replacements = {
        namespace: package,
        namespace + ".downloader": fake_module(
            namespace + ".downloader", download_image=AsyncMock(return_value=PNG),
            extract_sticker_urls=lambda raw: ["https://synthetic.invalid/sticker"],
        ),
        "astrbot": fake_module("astrbot"),
        "astrbot.api": fake_module("astrbot.api", logger=types.SimpleNamespace(
            info=lambda *args: None, debug=lambda *args: None,
        ), sp=Storage()),
        "astrbot.api.event": fake_module("astrbot.api.event", AstrMessageEvent=Event, filter=hooks),
        "astrbot.api.event.filter": fake_module(
            "astrbot.api.event.filter", CustomFilter=CustomFilter,
            PermissionType=types.SimpleNamespace(ADMIN="admin"),
        ),
        "astrbot.api.message_components": fake_module(
            "astrbot.api.message_components", Plain=Plain, Image=Image,
        ),
        "astrbot.api.provider": fake_module("astrbot.api.provider", ProviderRequest=types.SimpleNamespace),
        "astrbot.api.star": fake_module("astrbot.api.star", Context=object, Star=Star, StarTools=StarTools),
    }
    with patch.dict(sys.modules, replacements):
        spec = importlib.util.spec_from_file_location(namespace + ".main", PLUGIN_ROOT / "main.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


adapter = load_adapter()


async def collect(generator):
    return [result async for result in generator]


class PluginTests(unittest.IsolatedAsyncioTestCase):
    def _setupAsyncioRunner(self):
        self._asyncioRunner = asyncio.Runner(debug=True, loop_factory=asyncio.SelectorEventLoop)

    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        StarTools.root = Path(self.temporary.name)
        adapter.sp.values.clear()
        self.config = {"enabled": True, "collect_enabled": True, "reply_enabled": True}
        self.runtime_settings = {
            "provider_settings": {"streaming_response": False},
            "agent_runner": {"runner_type": "local"},
        }
        context = types.SimpleNamespace(get_config=lambda session: self.runtime_settings)
        self.plugin = adapter.MemeLibraryPlugin(context, self.config)
        await self.plugin.initialize()

    async def asyncTearDown(self):
        await self.plugin.terminate()
        self.temporary.cleanup()

    async def test_passive_filter_never_wakes_message(self):
        event = Event()
        with patch.object(self.plugin, "capture") as capture:
            self.assertFalse(adapter.PassiveStickerFilter().filter(event, {}))
            capture.assert_called_once_with(event)
        self.assertFalse(event.is_wake)

    async def test_disabled_private_self_and_other_platform_do_not_collect(self):
        cases = [Event(private=True), Event(platform="webchat"), Event()]
        cases[-1].sender = cases[-1].self_id
        for event in cases:
            self.plugin.capture(event)
        self.config["enabled"] = False
        self.plugin.capture(Event())
        self.assertFalse(self.plugin._checks)
        self.assertTrue(self.plugin._queue.empty())

    async def test_session_and_plugin_shutdown_fail_closed(self):
        adapter.sp.values[("disabled", "session_service_config")] = {"session_enabled": False}
        adapter.sp.values[("plugin-disabled", "session_plugin_config")] = {
            "plugin-disabled": {"disabled_plugins": [adapter.PLUGIN_NAME]},
        }
        for session in ("disabled", "plugin-disabled"):
            await self.plugin._enqueue(["https://synthetic.invalid/sticker"], session)
        with patch.object(adapter.sp, "get_async", AsyncMock(side_effect=RuntimeError("synthetic"))):
            await self.plugin._enqueue(["https://synthetic.invalid/sticker"], "error")
        self.assertTrue(self.plugin._queue.empty())
        self.assertEqual(self.plugin._counts["errors"], 1)

    async def test_queue_is_bounded_and_does_not_store_events(self):
        await self.plugin._enqueue([f"https://synthetic.invalid/{index}" for index in range(20)], "allowed")
        self.assertEqual(self.plugin._queue.qsize(), 16)
        self.assertEqual(self.plugin._counts["busy"], 4)
        self.assertIsInstance(self.plugin._queue.get_nowait(), str)
        self.plugin._queue.task_done()

    async def test_full_pauses_and_drops_queue_without_more_downloads(self):
        self.plugin.store.max_bytes = 1
        download = AsyncMock(return_value=PNG)
        with patch.object(adapter, "download_image", download):
            await self.plugin._enqueue([f"https://synthetic.invalid/{i}" for i in range(4)], "allowed")
            await asyncio.wait_for(self.plugin._queue.join(), 2)
            self.assertTrue(self.plugin._full)
            self.assertEqual(download.await_count, 1)
            await self.plugin._enqueue(["https://synthetic.invalid/again"], "allowed")
            self.assertTrue(self.plugin._queue.empty())
        self.assertEqual(self.plugin.store.stats()["count"], 0)

    async def test_worker_saves_and_deduplicates_without_model(self):
        with patch.object(adapter, "download_image", AsyncMock(return_value=PNG)):
            await self.plugin._enqueue(["https://synthetic.invalid/one", "https://synthetic.invalid/two"], "allowed")
            await asyncio.wait_for(self.plugin._queue.join(), 2)
        self.assertEqual(self.plugin.store.stats()["count"], 1)
        self.assertEqual(self.plugin._counts["saved"], 1)
        self.assertEqual(self.plugin._counts["duplicate"], 1)

    async def test_preview_and_approval_are_private_admin_only(self):
        self.plugin.store.save(PNG)
        for event in (Event(admin=True), Event(private=True), Event(private=True, admin=True, platform="webchat")):
            self.assertEqual(await collect(self.plugin.preview_pending(event)), [])
            self.assertEqual(await collect(self.plugin.approve_sticker(event, 1, "发癫")), [])
        owner = Event(private=True, admin=True, session="owner")
        preview = await collect(self.plugin.preview_pending(owner))
        self.assertEqual(sum(isinstance(part, Image) for part in preview[0].chain), 1)
        self.assertEqual(len(self.plugin._previews["owner"]), 1)
        await collect(self.plugin.approve_sticker(owner, 1, "发癫，嘴硬"))
        self.assertEqual(self.plugin.store.favorites()[0]["tags"], ["发癫", "嘴硬"])

    async def test_approval_cannot_reuse_other_session_preview_or_unknown_tag(self):
        self.plugin.store.save(PNG)
        first = Event(private=True, admin=True, session="first")
        second = Event(private=True, admin=True, session="second")
        await collect(self.plugin.preview_pending(first))
        await collect(self.plugin.approve_sticker(second, 1, "发癫"))
        await collect(self.plugin.approve_sticker(first, 1, "未知"))
        self.assertEqual(self.plugin.store.favorites(), [])

    async def test_commands_have_admin_and_private_filters(self):
        for name in ("library_status", "preview_pending", "approve_sticker"):
            hooks = getattr(self.plugin, name).hooks
            self.assertIn(("permission_type", ("admin",), {"raise_error": False}), hooks)
            self.assertIn(("event_message_type", ("private",), {}), hooks)

    async def test_hint_advertises_only_reviewed_tags(self):
        event = Event()
        request = types.SimpleNamespace(system_prompt="原人设")
        await self.plugin.add_sticker_hint(event, request)
        self.assertEqual(request.system_prompt, "原人设")
        saved = self.plugin.store.save(PNG)
        self.plugin.store.set_favorite(saved.digest, ["发癫"])
        await self.plugin.add_sticker_hint(event, request)
        self.assertIn("[[meme:标签]]", request.system_prompt)
        self.assertIn("仅可选：发癫", request.system_prompt)

    async def test_streaming_and_unknown_mode_never_receive_marker_hint(self):
        saved = self.plugin.store.save(PNG)
        self.plugin.store.set_favorite(saved.digest, ["发癫"])
        event = Event()
        request = types.SimpleNamespace(system_prompt="原人设")
        self.runtime_settings["provider_settings"]["streaming_response"] = True
        await self.plugin.add_sticker_hint(event, request)
        self.runtime_settings["provider_settings"]["streaming_response"] = False
        event.extras["enable_streaming"] = True
        await self.plugin.add_sticker_hint(event, request)
        event.extras.clear()
        event.extras["action_type"] = "live"
        await self.plugin.add_sticker_hint(event, request)
        event.extras.clear()
        self.runtime_settings["agent_runner"]["runner_type"] = "third-party"
        await self.plugin.add_sticker_hint(event, request)
        self.runtime_settings["agent_runner"]["runner_type"] = "local"
        self.plugin.context.get_config = lambda session: None
        await self.plugin.add_sticker_hint(event, request)
        self.assertEqual(request.system_prompt, "原人设")

    async def test_only_reviewed_images_and_one_per_reply(self):
        self.plugin.store.save(PNG)
        event = Event()
        event.result = Result([Plain("好耶[[meme:开心]][[meme:发癫]]")], llm=True)
        await self.plugin.attach_sticker(event)
        self.assertEqual(event.result.chain[0].text, "好耶")
        self.assertEqual(len(event.result.chain), 1)
        saved = self.plugin.store.save(PNG)
        self.plugin.store.set_favorite(saved.digest, ["开心"])
        event.result = Result([Plain("好耶[[meme:开心]]"), Plain("[[meme:发癫]]")], llm=True)
        await self.plugin.attach_sticker(event)
        self.assertEqual(sum(isinstance(part, Image) for part in event.result.chain), 1)
        self.assertFalse(any("[[meme:" in part.text for part in event.result.chain if isinstance(part, Plain)))
        self.assertGreater(self.plugin.store.favorites()[0]["last_used"], 0)

    async def test_concurrent_sessions_cannot_reuse_the_same_image(self):
        saved = self.plugin.store.save(PNG)
        self.plugin.store.set_favorite(saved.digest, ["开心"])
        first, second = Event(session="first"), Event(session="second")
        for event in (first, second):
            event.result = Result([Plain("好耶[[meme:开心]]")], llm=True)
        await asyncio.gather(self.plugin.attach_sticker(first), self.plugin.attach_sticker(second))
        self.assertEqual(sum(
            isinstance(part, Image)
            for event in (first, second) for part in event.result.chain
        ), 1)

    async def test_serious_context_existing_image_and_reply_toggle_skip_image(self):
        saved = self.plugin.store.save(PNG)
        self.plugin.store.set_favorite(saved.digest, ["发癫"])
        event = Event()
        event.message = "我有点难过"
        event.result = Result([Plain("抱抱[[meme:发癫]]")], llm=True)
        await self.plugin.attach_sticker(event)
        self.assertEqual(len(event.result.chain), 1)
        event.message = "开心"
        event.result = Result([Plain("[[meme:发癫]]"), Image.fromFileSystem("synthetic.png")], llm=True)
        await self.plugin.attach_sticker(event)
        self.assertEqual(sum(isinstance(part, Image) for part in event.result.chain), 1)
        self.config["reply_enabled"] = False
        event.result = Result([Plain("[[meme:发癫]]")], llm=True)
        await self.plugin.attach_sticker(event)
        self.assertEqual(event.result.chain[0].text, "")
        self.assertEqual(len(event.result.chain), 1)

    async def test_terminate_stops_worker_and_clears_preview_memory(self):
        self.plugin._previews["synthetic"] = ["digest"]
        worker = self.plugin._worker
        await self.plugin.terminate()
        self.assertTrue(worker.done())
        self.assertFalse(self.plugin._previews)

    async def test_terminate_waits_for_in_progress_file_commit(self):
        entered, release = threading.Event(), threading.Event()
        actual_save = self.plugin.store.save

        def slow_save(data):
            entered.set()
            release.wait(2)
            return actual_save(data)

        with patch.object(self.plugin.store, "save", slow_save), patch.object(
            adapter, "download_image", AsyncMock(return_value=PNG),
        ):
            await self.plugin._enqueue(["https://synthetic.invalid/sticker"], "allowed")
            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
            stopping = asyncio.create_task(self.plugin.terminate())
            await asyncio.sleep(0.01)
            self.assertFalse(stopping.done())
            release.set()
            await asyncio.wait_for(stopping, 2)
        self.assertEqual(self.plugin.store.stats()["count"], 1)


if __name__ == "__main__":
    unittest.main()
