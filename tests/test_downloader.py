"""Synthetic events and mocked HTTP; never fetch a real QQ image."""

import importlib.util
import io
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError


spec = importlib.util.spec_from_file_location("meme_downloader_test", Path(__file__).resolve().parents[1] / "downloader.py")
downloader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(downloader)

URL = "https://gchat.qpic.cn/gchatpic_new/synthetic/0"


def event(*segments):
    return {"post_type": "message", "message_type": "group", "message": list(segments)}


def image(**data):
    return {"type": "image", "data": {"url": URL, **data}}


class ExtractionChecks(TestCase):
    def test_explicit_custom_hot_and_market_stickers(self):
        for data in ({"sub_type": 1}, {"sub_type": "2"}, {"emoji_id": "synthetic"}, {"emoji_package_id": 3}, {"file": "marketface"}):
            with self.subTest(data=data):
                self.assertEqual(downloader.extract_sticker_urls(event(image(**data))), [URL])

    def test_normal_photos_unknown_subtypes_and_text_are_skipped(self):
        for subtype in (None, 0, "0", 3, 6, -1, True, {}, []):
            with self.subTest(subtype=subtype):
                self.assertEqual(downloader.extract_sticker_urls(event(image(sub_type=subtype))), [])
        self.assertEqual(downloader.extract_sticker_urls(event({"type": "face", "data": {"url": URL}})), [])

    def test_only_group_array_messages_and_no_forward_recursion(self):
        good = event(image(sub_type=1))
        for raw in (None, [], {}, {**good, "message_type": "private"}, {**good, "post_type": "message_sent"}, {**good, "message": "[CQ:image]"}):
            self.assertEqual(downloader.extract_sticker_urls(raw), [])
        forward = {"type": "forward", "data": {"content": [image(sub_type=1)]}}
        self.assertEqual(downloader.extract_sticker_urls(event(forward)), [])

    def test_invalid_url_and_duplicate_segments(self):
        self.assertEqual(downloader.extract_sticker_urls(event(image(sub_type=1), image(sub_type=1))), [URL])
        self.assertEqual(downloader.extract_sticker_urls(event(image(sub_type=1, url="file:///private/image.gif"))), [])

    def test_mface_uses_only_supplied_safe_url_or_validated_emoji_id(self):
        emoji_id = "a" * 32
        raw = event({"type": "mface", "data": {"emoji_id": emoji_id}})
        self.assertEqual(downloader.extract_sticker_urls(raw), [f"https://gxh.vip.qq.com/club/item/parcel/item/aa/{emoji_id}/raw300.gif"])
        self.assertEqual(downloader.extract_sticker_urls(event({"type": "mface", "data": {"emoji_id": "../../secret"}})), [])


class URLChecks(TestCase):
    def test_exact_hosts_and_https_only(self):
        for host in downloader.ALLOWED_HOSTS:
            self.assertEqual(downloader._validate_url(f"https://{host}:443/synthetic?key=fixture"), f"https://{host}:443/synthetic?key=fixture")
        for url in (
            "http://gchat.qpic.cn/synthetic", "https://gchat.qpic.cn.evil.invalid/a",
            "https://evil.invalid@gchat.qpic.cn/a", "https://gchat.qpic.cn:444/a",
            "https://127.0.0.1/a", "https://multimedia.nt.qq.com/a", "https://gchat.qpic.cn/a#b",
            "https://gchat.qpic.cn/a\r\nX-Header: bad", "https://gchat.qpic.cn\\@evil.invalid/a",
            "file:///private", "data:image/png;base64,AAAA", "https://gchat.qpic.cn:bad/a", None,
        ):
            with self.subTest(url=url), self.assertRaises(downloader.DownloadError):
                downloader._validate_url(url)

    def test_redirect_handler_rejects_even_allowed_target(self):
        with self.assertRaises(downloader.DownloadError):
            downloader._NoRedirect().redirect_request(None, None, 302, "", {}, URL)


class DownloadChecks(TestCase):
    def fetch(self, data=b"GIF89a", headers=None, status=200, limit=10):
        body = io.BytesIO(data)
        response = Mock()
        response.status, response.headers = status, headers or {}
        response.read = body.read
        response.read1 = body.read
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        opener = Mock()
        opener.open.return_value = response
        with patch.object(downloader, "build_opener", return_value=opener):
            value = downloader._download_image(URL, limit)
        return value, opener

    def test_bounded_success_and_no_proxy(self):
        data, opener = self.fetch(b"GIF89a", {"Content-Length": "6"}, limit=6)
        self.assertEqual(data, b"GIF89a")
        self.assertEqual(opener.open.call_args.kwargs, {"timeout": 10})
        with patch.object(downloader, "build_opener", wraps=downloader.build_opener) as build:
            with patch("urllib.request.OpenerDirector.open", side_effect=URLError("fixture")):
                with self.assertRaises(downloader.DownloadError):
                    downloader._download_image(URL, 10)
            self.assertEqual(build.call_args.args[0].proxies, {})

    def test_declared_and_streamed_size_limits(self):
        for headers, data in (({"Content-Length": "999"}, b"x"), ({}, b"x" * 11), ({"Content-Length": "1"}, b"x" * 11)):
            with self.subTest(headers=headers), self.assertRaises(downloader.DownloadError):
                self.fetch(data, headers, limit=10)

    def test_empty_bad_status_and_invalid_lengths(self):
        for data, headers, status in ((b"", {}, 200), (b"x", {}, 302), (b"x", {"Content-Length": "oops"}, 200), (b"x", {"Content-Length": "-1"}, 200)):
            with self.subTest(headers=headers, status=status), self.assertRaises(downloader.DownloadError):
                self.fetch(data, headers, status)

    def test_download_deadline_is_checked_between_reads(self):
        with patch.object(downloader.time, "monotonic", side_effect=[0, 11]):
            with self.assertRaisesRegex(downloader.DownloadError, "timed out"):
                self.fetch()

    def test_invalid_limits_and_urls_fail_before_open(self):
        for limit in (0, -1, True, "10"):
            with patch.object(downloader, "build_opener") as build, self.assertRaises(downloader.DownloadError):
                downloader._download_image(URL, limit)
            build.assert_not_called()

    def test_network_errors_do_not_expose_signed_urls(self):
        for error in (URLError("secret-signed-url"), HTTPError(URL, 403, "secret", {}, None), OSError("secret")):
            opener = Mock()
            opener.open.side_effect = error
            with patch.object(downloader, "build_opener", return_value=opener), self.assertRaises(downloader.DownloadError) as caught:
                downloader._download_image(URL, 10)
            self.assertEqual(str(caught.exception), "image download failed")
