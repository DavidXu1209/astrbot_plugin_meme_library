import base64
import hashlib
import importlib.util
import sqlite3
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch


MODULE_PATH = Path(__file__).resolve().parents[1] / "library.py"
SPEC = importlib.util.spec_from_file_location("meme_library_storage_test", MODULE_PATH)
library = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = library
SPEC.loader.exec_module(library)
MemeLibrary = library.MemeLibrary

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j1ioAAAAASUVORK5CYII="
)
GIF = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=MODULE_PATH.parent / "tests")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "library"

    def test_formats_preserve_original_bytes_and_deduplicate(self):
        store = MemeLibrary(self.root)
        examples = [PNG, GIF, b"\xff\xd8\xff\xe0jpeg", b"RIFF\x04\x00\x00\x00WEBPdata"]
        for raw in examples:
            saved = store.save(raw)
            self.assertEqual(saved.status, "saved")
            self.assertEqual(saved.path.read_bytes(), raw)
            self.assertEqual(saved.digest, hashlib.sha256(raw).hexdigest())
            self.assertEqual(store.save(raw).status, "duplicate")
        self.assertEqual(store.stats()["count"], 4)
        self.assertEqual(store.stats()["bytes"], sum(map(len, examples)))
        self.assertEqual(store.favorites(), [])

    def test_invalid_and_oversized_do_not_write(self):
        store = MemeLibrary(self.root, max_file_bytes=len(PNG) - 1)
        self.assertEqual(store.save(PNG).status, "oversized")
        for raw in (b"", b"<svg>bad</svg>", b"<html>error</html>", "GIF89a"):
            self.assertEqual(store.save(raw).status, "invalid")
        self.assertEqual(list(store.images.iterdir()), [])

    def test_exact_cap_keeps_old_images_and_allows_duplicate(self):
        store = MemeLibrary(self.root, max_bytes=len(PNG))
        saved = store.save(PNG)
        self.assertEqual(saved.status, "saved")
        self.assertEqual(store.save(PNG).status, "duplicate")
        self.assertEqual(store.save(GIF).status, "full")
        self.assertEqual(saved.path.read_bytes(), PNG)
        self.assertEqual(store.stats()["bytes"], len(PNG))

    def test_concurrent_writers_and_separate_instances_obey_cap(self):
        first = MemeLibrary(self.root, max_bytes=len(PNG) + len(GIF) - 1)
        second = MemeLibrary(self.root, max_bytes=first.max_bytes)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda item: item[0].save(item[1]), [(first, PNG), (second, GIF)]))
        self.assertEqual(sorted(item.status for item in results), ["full", "saved"])
        self.assertLessEqual(first.stats()["bytes"], first.max_bytes)
        self.assertEqual(first.stats()["count"], 1)

    def test_failed_replace_removes_partial_file(self):
        store = MemeLibrary(self.root)
        with patch.object(library.os, "replace", side_effect=OSError("simulated disk error")):
            with self.assertRaises(OSError):
                store.save(PNG)
        self.assertEqual(list(store.images.iterdir()), [])
        self.assertEqual(store.stats()["count"], 0)
        self.assertEqual(store.save(PNG).status, "saved")

    def test_recovery_imports_orphan_and_keeps_favorites(self):
        store = MemeLibrary(self.root)
        saved = store.save(PNG)
        store.set_favorite(saved.digest, ["发癫", "嘴硬", "发癫"])
        store.mark_used(saved.digest, 123.5)
        orphan_digest = hashlib.sha256(GIF).hexdigest()
        orphan_path = store.images / f"{orphan_digest}.gif"
        orphan_path.write_bytes(GIF)
        reopened = MemeLibrary(self.root)
        self.assertEqual(reopened.stats()["count"], 2)
        self.assertEqual(reopened.save(GIF).status, "duplicate")
        selected = reopened.favorites()
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]["tags"], ["发癫", "嘴硬"])
        self.assertEqual(selected[0]["last_used"], 123.5)
        with closing(sqlite3.connect(reopened.database)) as db:
            columns = [row[1] for row in db.execute("PRAGMA table_info(images)")]
        self.assertFalse(set(columns) & {"group_id", "user_id", "url", "message"})

    def test_missing_and_corrupt_files_are_not_candidates_but_bytes_still_count(self):
        store = MemeLibrary(self.root)
        saved = store.save(PNG)
        store.set_favorite(saved.digest, ["无语"])
        saved.path.unlink()
        self.assertEqual(store.favorites(), [])
        self.assertEqual(store.stats()["count"], 0)
        saved.path.write_bytes(b"corrupt")
        reopened = MemeLibrary(self.root, max_bytes=len(b"corrupt"))
        self.assertEqual(reopened.favorites(), [])
        self.assertEqual(reopened.stats()["count"], 0)
        self.assertEqual(reopened.stats()["bytes"], len(b"corrupt"))
        self.assertEqual(reopened.save(GIF).status, "full")
        self.assertEqual(saved.path.read_bytes(), b"corrupt")

    def test_favorites_are_explicit_and_validate_digest(self):
        store = MemeLibrary(self.root)
        saved = store.save(PNG)
        self.assertEqual(store.favorites(), [])
        store.set_favorite(saved.digest, ["开心"])
        self.assertEqual(store.stats()["favorites"], 1)
        store.set_favorite(saved.digest, [], favorite=False)
        self.assertEqual(store.favorites(), [])
        with self.assertRaises(ValueError):
            store.set_favorite("../outside", ["发癫"])
        with self.assertRaises(KeyError):
            store.set_favorite("0" * 64, ["发癫"])
        with self.assertRaises(ValueError):
            store.mark_used(saved.digest, float("nan"))

    def test_external_file_is_never_selected_or_deleted(self):
        store = MemeLibrary(self.root, max_bytes=len(PNG))
        (store.images / "unrelated.bin").write_bytes(PNG)
        self.assertEqual(store.save(GIF).status, "full")
        reopened = MemeLibrary(self.root)
        self.assertEqual(reopened.stats()["count"], 0)
        self.assertEqual((store.images / "unrelated.bin").read_bytes(), PNG)

    def test_pending_pages_skip_missing_and_favorited_files(self):
        store = MemeLibrary(self.root)
        saved = [store.save(raw) for raw in (PNG, GIF, PNG + b"extra")]
        ordered = sorted(saved, key=lambda item: item.digest)
        self.assertEqual([item["digest"] for item in store.pending(2)], [item.digest for item in ordered[:2]])
        self.assertEqual(store.pending(2, 2)[0]["digest"], ordered[2].digest)
        store.set_favorite(ordered[0].digest, ["嘴硬"])
        ordered[1].path.unlink()
        self.assertEqual([item["digest"] for item in store.pending()], [ordered[2].digest])
        self.assertEqual(store.pending(5, 1), [])
        for limit, offset in ((0, 0), (51, 0), (True, 0), (1, -1)):
            with self.assertRaises(ValueError):
                store.pending(limit, offset)

    def test_invalid_limits(self):
        for maximum in (0, -1, 1.5, True):
            with self.assertRaises(ValueError):
                MemeLibrary(self.root, max_bytes=maximum)


if __name__ == "__main__":
    unittest.main()
