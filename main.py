"""Passive group sticker collection and reviewed stickers for text replies."""

from __future__ import annotations

import asyncio
from collections import Counter, OrderedDict
from contextlib import suppress
from pathlib import Path
import re
import time
import weakref

from astrbot.api import logger, sp
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.event.filter import CustomFilter, PermissionType
from astrbot.api.message_components import Image, Plain
from astrbot.api.provider import ProviderRequest
from astrbot.api.star import Context, Star, StarTools

from .downloader import download_image, extract_sticker_urls
from .library import MemeLibrary
from .selector import TAGS, MemeSelector, strip_marker


PLUGIN_NAME = "astrbot_plugin_meme_library"
_ACTIVE: weakref.ReferenceType | None = None


class PassiveStickerFilter(CustomFilter):
    def filter(self, event: AstrMessageEvent, cfg) -> bool:
        plugin = _ACTIVE() if _ACTIVE is not None else None
        if plugin is not None:
            plugin.capture(event)
        # A matching normal handler would wake the LLM for every group message.
        return False


class MemeLibraryPlugin(Star):
    def __init__(self, context: Context, config: dict):
        super().__init__(context)
        global _ACTIVE
        self.config = config
        self.store: MemeLibrary | None = None
        self.selector = MemeSelector()
        self._selection_lock = asyncio.Lock()
        self._queue: asyncio.Queue[str] = asyncio.Queue(maxsize=16)
        self._checks: set[asyncio.Task] = set()
        self._worker: asyncio.Task | None = None
        self._saving: asyncio.Task | None = None
        self._stopping = False
        self._full = False
        self._counts: Counter = Counter()
        self._previews: OrderedDict[str, list[str]] = OrderedDict()
        _ACTIVE = weakref.ref(self)

    async def initialize(self):
        root = StarTools.get_data_dir(PLUGIN_NAME)
        self.store = await asyncio.to_thread(
            MemeLibrary, Path(root),
            self.config.get("max_bytes", 5_000_000_000),
            self.config.get("max_file_bytes", 20 * 1024 * 1024),
        )
        self._worker = asyncio.create_task(self._collect_worker())

    def _enabled(self) -> bool:
        return bool(self.config.get("enabled", False)) and not self._stopping

    def capture(self, event: AstrMessageEvent):
        if (
            not self._enabled() or not self.config.get("collect_enabled", True)
            or self.store is None or self._full
            or event.get_platform_name() != "aiocqhttp"
            or event.is_private_chat()
            or str(event.get_sender_id()) == str(event.get_self_id())
        ):
            return
        raw = getattr(event.message_obj, "raw_message", None)
        if not isinstance(raw, dict) or raw.get("message_type") != "group":
            return
        urls = extract_sticker_urls(raw)[:3]
        if not urls:
            return
        if len(self._checks) >= 16:
            self._counts["busy"] += len(urls)
            return
        # Retain only URLs and the in-memory session key, never a message object.
        task = asyncio.create_task(self._enqueue(urls, event.unified_msg_origin))
        self._checks.add(task)
        task.add_done_callback(self._checks.discard)

    async def _session_enabled(self, session: str) -> bool:
        try:
            services = await sp.get_async(
                scope="umo", scope_id=session, key="session_service_config", default={},
            )
            plugins = await sp.get_async(
                scope="umo", scope_id=session, key="session_plugin_config", default={},
            )
            if not isinstance(services, dict) or not isinstance(plugins, dict):
                return False
            session_plugins = plugins.get(session, {})
            return (
                services.get("session_enabled", True) is not False
                and isinstance(session_plugins, dict)
                and PLUGIN_NAME not in session_plugins.get("disabled_plugins", [])
            )
        except Exception:
            self._counts["errors"] += 1
            return False

    async def _enqueue(self, urls: list[str], session: str):
        if not await self._session_enabled(session):
            return
        for url in urls:
            if not self._enabled() or self._full:
                return
            try:
                self._queue.put_nowait(url)
            except asyncio.QueueFull:
                self._counts["busy"] += 1

    async def _collect_worker(self):
        while True:
            url = await self._queue.get()
            try:
                if not self._enabled() or self._full:
                    continue
                data = await download_image(
                    url, self.config.get("max_file_bytes", 20 * 1024 * 1024),
                )
                if not self._enabled() or self._full:
                    continue
                self._saving = asyncio.create_task(asyncio.to_thread(self.store.save, data))
                result = await asyncio.shield(self._saving)
                self._saving = None
                self._counts[result.status] += 1
                if result.status == "full":
                    self._full = True
                    while not self._queue.empty():
                        self._queue.get_nowait()
                        self._queue.task_done()
                    logger.info("群表情库达到容量限制，已暂停收集；已有文件保留。")
            except asyncio.CancelledError:
                # A cancelled to_thread await does not stop its filesystem work.
                if self._saving is not None:
                    with suppress(Exception):
                        await self._saving
                    self._saving = None
                raise
            except Exception:
                self._counts["errors"] += 1
                logger.debug("群表情收藏失败，已跳过该资源。")
            finally:
                self._saving = None
                self._queue.task_done()

    @filter.custom_filter(PassiveStickerFilter)
    async def passive_stickers(self, event: AstrMessageEvent):
        pass

    def _non_streaming(self, event: AstrMessageEvent) -> bool:
        try:
            config = self.context.get_config(event.unified_msg_origin)
            settings = config.get("provider_settings", {})
            runner = config.get("agent_runner", {})
            return (
                isinstance(settings, dict)
                and isinstance(runner, dict) and runner.get("runner_type") == "local"
                and settings.get("streaming_response", False) is False
                and event.get_extra("enable_streaming") in (None, False)
                and event.get_extra("action_type") != "live"
            )
        except Exception:
            return False

    @filter.on_llm_request()
    async def add_sticker_hint(self, event: AstrMessageEvent, req: ProviderRequest):
        if (
            not self._enabled() or not self.config.get("reply_enabled", False)
            or self.store is None or event.get_platform_name() != "aiocqhttp"
            or not self._non_streaming(event)
            or not await self._session_enabled(event.unified_msg_origin)
        ):
            return
        favorites = await asyncio.to_thread(self.store.favorites)
        available = [tag for tag in TAGS if any(tag in item["tags"] for item in favorites)]
        if not available:
            return
        req.system_prompt += (
            "\n如语气合适，可在本次文字回复末尾加一个 [[meme:标签]]，"
            "由程序从主人已精选的本地表情中配一张图；标签仅可选："
            + "、".join(available)
            + "。不必每次配图，不向用户解释标记；严肃、难过、学习讲解和用户要求别闹时不加。"
        )

    @filter.on_decorating_result()
    async def attach_sticker(self, event: AstrMessageEvent):
        if not self._enabled() or event.get_platform_name() != "aiocqhttp":
            return
        result = event.get_result()
        if result is None or not result.is_llm_result():
            return
        tag = None
        for part in result.chain:
            if isinstance(part, Plain):
                part.text, found = strip_marker(part.text)
                if tag is None:
                    tag = found
        if (
            tag is None or not self.config.get("reply_enabled", False)
            or self.store is None or any(isinstance(part, Image) for part in result.chain)
            or not await self._session_enabled(event.unified_msg_origin)
        ):
            return
        context = event.get_message_str() + "\n" + "\n".join(
            part.text for part in result.chain if isinstance(part, Plain)
        )
        async with self._selection_lock:
            favorites = await asyncio.to_thread(self.store.favorites)
            now = time.time()
            selected = self.selector.choose(tag, favorites, event.unified_msg_origin, context, now)
            if selected is not None:
                await asyncio.to_thread(self.store.mark_used, selected["digest"], now)
                result.chain.append(Image.fromFileSystem(str(selected["path"])))

    @staticmethod
    def _admin_private(event: AstrMessageEvent) -> bool:
        return (
            event.get_platform_name() == "aiocqhttp"
            and event.is_private_chat() and event.is_admin()
        )

    @filter.command("表情库")
    @filter.permission_type(PermissionType.ADMIN, raise_error=False)
    @filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE)
    async def library_status(self, event: AstrMessageEvent, action: str = "状态"):
        if not self._admin_private(event):
            return
        if action != "状态":
            yield event.plain_result("用法：/表情库 状态；/表情待选 1；/表情精选 1 发癫,嘴硬")
            return
        if self.store is None:
            yield event.plain_result("表情库还在初始化。")
            return
        stats = await asyncio.to_thread(self.store.stats)
        state = "已暂停（容量限制）" if self._full else ("已启用" if self._enabled() else "未启用")
        yield event.plain_result(
            f"表情库{state}：{stats['count']} 张，精选 {stats['favorites']} 张；"
            f"图片占用 {stats['bytes'] / 1_000_000_000:.3f}/{stats['max_bytes'] / 1_000_000_000:g} GB。"
            f"排队 {self._queue.qsize()}/16，繁忙跳过 {self._counts['busy']}，失败 {self._counts['errors']}。"
        )

    @filter.command("表情待选")
    @filter.permission_type(PermissionType.ADMIN, raise_error=False)
    @filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE)
    async def preview_pending(self, event: AstrMessageEvent, page: int = 1):
        if not self._admin_private(event):
            return
        if type(page) is not int or page < 1 or page > 1_000_000:
            yield event.plain_result("页码请填大于 0 的整数。")
            return
        if self.store is None:
            yield event.plain_result("表情库还在初始化。")
            return
        rows = await asyncio.to_thread(self.store.pending, 5, (page - 1) * 5)
        session = event.unified_msg_origin
        self._previews[session] = [row["digest"] for row in rows]
        self._previews.move_to_end(session)
        while len(self._previews) > 256:
            self._previews.popitem(last=False)
        if not rows:
            yield event.plain_result("这一页没有待选表情。")
            return
        chain = [Plain(f"待选第 {page} 页。精选：/表情精选 序号 标签；标签：{'、'.join(TAGS)}。")]
        for number, row in enumerate(rows, 1):
            chain.extend([Plain(f"\n{number}："), Image.fromFileSystem(str(row["path"]))])
        yield event.chain_result(chain)

    @filter.command("表情精选")
    @filter.permission_type(PermissionType.ADMIN, raise_error=False)
    @filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE)
    async def approve_sticker(self, event: AstrMessageEvent, number: int, tags: str):
        if not self._admin_private(event):
            return
        preview = self._previews.get(event.unified_msg_origin, [])
        if type(number) is not int or not 1 <= number <= len(preview):
            yield event.plain_result("请先用 /表情待选 1 看图，再填本次预览里的序号。")
            return
        chosen_tags = list(dict.fromkeys(re.split(r"[,，\s]+", tags.strip())))
        if not chosen_tags or any(tag not in TAGS for tag in chosen_tags):
            yield event.plain_result("标签仅支持：" + "、".join(TAGS) + "；多个标签用逗号分隔。")
            return
        try:
            await asyncio.to_thread(self.store.set_favorite, preview[number - 1], chosen_tags)
        except KeyError:
            yield event.plain_result("这张图已不在表情库，请重新预览。")
            return
        yield event.plain_result(f"已精选第 {number} 张，标签：{'、'.join(chosen_tags)}。")

    async def terminate(self):
        global _ACTIVE
        self._stopping = True
        if _ACTIVE is not None and _ACTIVE() is self:
            _ACTIVE = None
        tasks = list(self._checks)
        if self._worker is not None:
            tasks.append(self._worker)
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task
        self._previews.clear()
