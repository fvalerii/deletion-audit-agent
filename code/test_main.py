import contextlib
import io
import os
import tempfile
import unittest

import main


class MainTest(unittest.TestCase):
    def test_missing_dataset_is_a_clean_error(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = main.main(["--dataset", os.path.join(tempfile.mkdtemp(), "nope"), "--output", os.devnull])
        self.assertEqual(code, 1)
        self.assertIn("error:", err.getvalue())

    def test_defaults_point_at_the_repository_root(self):
        self.assertEqual(main.REPO_ROOT, os.path.dirname(os.path.dirname(os.path.abspath(main.__file__))))

    def test_llm_fallback_can_be_disabled(self):
        self.assertIsNone(main.build_fallback(False))
        os.environ["AUDIT_LLM"] = "off"
        try:
            self.assertIsNone(main.build_fallback(True))
        finally:
            del os.environ["AUDIT_LLM"]


if __name__ == "__main__":
    unittest.main()
