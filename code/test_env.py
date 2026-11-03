import os
import tempfile
import unittest

from env import load_env


class EnvTest(unittest.TestCase):
    def test_loads_without_overriding_and_skips_empty(self):
        keys = ["T_NEW", "T_QUOTED", "T_EXISTING", "T_EMPTY", "T_EXPORT"]
        for k in keys:
            os.environ.pop(k, None)
        os.environ["T_EXISTING"] = "real"
        self.addCleanup(lambda: [os.environ.pop(k, None) for k in keys])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, ".env")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("# comment\nT_NEW=abc\nT_QUOTED=\"x y\"\nT_EXISTING=file\nT_EMPTY=\nexport T_EXPORT=1\nnonsense\n")
            self.assertEqual(load_env(path), 3)
            self.assertEqual(load_env(os.path.join(d, "missing")), 0)
        self.assertEqual(
            (os.environ["T_NEW"], os.environ["T_QUOTED"], os.environ["T_EXISTING"], os.environ["T_EXPORT"]),
            ("abc", "x y", "real", "1"))
        self.assertNotIn("T_EMPTY", os.environ)


if __name__ == "__main__":
    unittest.main()
