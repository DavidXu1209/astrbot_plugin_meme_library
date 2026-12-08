import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


spec = importlib.util.spec_from_file_location("meme_selector", Path(__file__).parents[1] / "selector.py")
selector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(selector)


class SelectorTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "synthetic.gif"
        self.path.write_bytes(b"GIF89a")
        self.item = {
            "path": self.path, "digest": "a" * 64,
            "tags": ["发癫", "无语"], "favorite": True, "last_used": 0,
        }

    def test_marker_removal_and_first_known_tag(self):
        cleaned, tag = selector.strip_marker("先吐槽[[meme:未知]][[meme:发癫]]然后[[meme:无语]]")
        self.assertEqual(cleaned, "先吐槽然后")
        self.assertEqual(tag, "发癫")
        self.assertEqual(selector.strip_marker("正常回复"), ("正常回复", None))

    def test_only_reviewed_matching_existing_images(self):
        select = selector.MemeSelector()
        self.assertIsNone(select.choose("开心", [self.item], "session", "", 100))
        self.assertIsNone(select.choose("发癫", [{**self.item, "favorite": False}], "session", "", 100))
        self.assertIsNone(select.choose("发癫", [{**self.item, "path": self.path.parent / "missing"}], "session", "", 100))
        self.assertIs(select.choose("发癫", [self.item], "session", "今天整活", 100), self.item)

    def test_context_suppresses_a_bad_model_choice(self):
        for text in ["今天面试没过，挺难受", "认真说，帮我推导这题", "不要发表情", "住院了", "报警怎么处理"]:
            with self.subTest(text=text):
                self.assertIsNone(selector.MemeSelector().choose("发癫", [self.item], "session", text, 100))

    def test_session_and_file_cooldown_are_independent(self):
        select = selector.MemeSelector()
        self.assertIsNotNone(select.choose("发癫", [self.item], "one", "", 100))
        self.assertIsNone(select.choose("发癫", [self.item], "one", "", 189))
        self.assertIsNotNone(select.choose("发癫", [self.item], "two", "", 189))
        used = {**self.item, "last_used": 100}
        self.assertIsNone(select.choose("发癫", [used], "three", "", 3699))
        self.assertIsNotNone(select.choose("发癫", [used], "three", "", 3700))

    def test_older_used_image_wins_and_state_is_bounded(self):
        select = selector.MemeSelector()
        newer = {**self.item, "digest": "b" * 64, "last_used": 1}
        self.assertIs(select.choose("发癫", [newer, self.item], "session", "", 4000), self.item)
        for i in range(300):
            select.choose("发癫", [self.item], str(i), "", 5000)
        self.assertEqual(len(select._last_sent), 256)


if __name__ == "__main__":
    unittest.main()
