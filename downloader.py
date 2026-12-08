"""Bounded downloads for explicit NapCat stickers; no model or account API calls."""

from __future__ import annotations

import asyncio
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


# NapCatQQ v4.18.38 types/constant.ts and api/msg.ts; keep this list exact.
ALLOWED_HOSTS = frozenset({"gchat.qpic.cn", "multimedia.nt.qq.com.cn", "gxh.vip.qq.com"})


class DownloadError(ValueError):
    """Intentionally contains no signed URL, token, or original exception text."""


def _validate_url(url: str) -> str:
    if not isinstance(url, str) or not url or len(url) > 8192:
        raise DownloadError("invalid image URL")
    if any(ord(char) <= 32 or ord(char) == 127 for char in url) or "\\" in url:
        raise DownloadError("invalid image URL")
    try:
        parsed = urlsplit(url)
        valid = (
            parsed.scheme == "https"
            and parsed.hostname in ALLOWED_HOSTS
            and parsed.port in (None, 443)
            and parsed.username is None
            and parsed.password is None
            and not parsed.fragment
            and parsed.path.startswith("/")
        )
    except ValueError:
        valid = False
    if not valid:
        raise DownloadError("image URL is outside the allowed CDN hosts")
    return url


def extract_sticker_urls(raw: dict) -> list[str]:
    """Read array messages only; ordinary photos and forwarded history stay out."""
    if not isinstance(raw, dict) or raw.get("post_type") != "message" or raw.get("message_type") != "group":
        return []
    segments = raw.get("message")
    if not isinstance(segments, list):
        return []
    urls: list[str] = []
    for segment in segments:
        if not isinstance(segment, dict) or not isinstance(segment.get("data"), dict):
            continue
        kind, data = segment.get("type"), segment["data"]
        # KNORMAL=0; KCUSTOM=1 / KHOT=2 are the explicit custom/hot stickers.
        # shortcut: uncertain subtypes 3..7 are skipped until real samples confirm them.
        subtype = data.get("sub_type")
        sticker = kind == "mface" or (
            kind == "image" and (
                (not isinstance(subtype, bool) and subtype in (1, 2, "1", "2"))
                or bool(data.get("emoji_id"))
                or bool(data.get("emoji_package_id"))
                or data.get("file") == "marketface"
            )
        )
        if not sticker:
            continue
        url = data.get("url")
        if kind == "mface" and not url:
            emoji_id = data.get("emoji_id")
            if isinstance(emoji_id, str) and re.fullmatch(r"[0-9a-fA-F]{32}", emoji_id):
                url = f"https://gxh.vip.qq.com/club/item/parcel/item/{emoji_id[:2]}/{emoji_id}/raw300.gif"
        try:
            _validate_url(url)
        except DownloadError:
            continue
        if url not in urls:
            urls.append(url)
    return urls


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        raise DownloadError("image redirects are disabled")


def _download_image(url: str, max_bytes: int) -> bytes:
    _validate_url(url)
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        raise DownloadError("invalid image size limit")
    # No environment proxy, credentials, cookies, redirects or application identity.
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    request = Request(url, headers={"User-Agent": "DafeiyuMemeLibrary/0.1", "Accept-Encoding": "identity"})
    deadline = time.monotonic() + 10
    try:
        with opener.open(request, timeout=10) as response:
            if response.status != 200:
                raise DownloadError("image download failed")
            length = response.headers.get("Content-Length")
            if length is not None:
                try:
                    declared = int(length)
                except (TypeError, ValueError):
                    raise DownloadError("invalid image length") from None
                if declared < 0 or declared > max_bytes:
                    raise DownloadError("image exceeds the size limit")
            result = bytearray()
            read = getattr(response, "read1", response.read)
            while True:
                if time.monotonic() >= deadline:
                    raise DownloadError("image download timed out")
                chunk = read(min(65536, max_bytes + 1 - len(result)))
                if not chunk:
                    break
                result.extend(chunk)
                if len(result) > max_bytes:
                    raise DownloadError("image exceeds the size limit")
            if not result:
                raise DownloadError("empty image response")
            return bytes(result)
    except DownloadError:
        raise
    except (HTTPError, URLError, OSError, ValueError):
        raise DownloadError("image download failed") from None


async def download_image(url: str, max_bytes: int) -> bytes:
    """Network work stays off AstrBot's event loop and is bounded to one image."""
    return await asyncio.to_thread(_download_image, url, max_bytes)
