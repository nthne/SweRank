import os
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/collect"))
from local_env import load_local_env


class LocalEnvTests(unittest.TestCase):
    def test_missing_file_does_not_change_environment(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            self.assertFalse(load_local_env(Path(directory) / ".env"))
            self.assertNotIn("GITHUB_TOKEN", os.environ)

    @unittest.skipUnless(importlib.util.find_spec("dotenv"), "python-dotenv is needed when using a .env file")
    def test_loads_windows_file_without_expanding_token(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            path = Path(directory) / ".env"
            path.write_text('GITHUB_TOKEN="fixture-${UNCHANGED}"\nSWERANK_API_INTERVAL=4\n', encoding="utf-8-sig")
            self.assertTrue(load_local_env(path))
            self.assertEqual(os.environ["GITHUB_TOKEN"], "fixture-${UNCHANGED}")
            self.assertEqual(os.environ["SWERANK_API_INTERVAL"], "4")

    @unittest.skipUnless(importlib.util.find_spec("dotenv"), "python-dotenv is needed when using a .env file")
    def test_preserves_shell_and_actions_secrets(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"GITHUB_TOKEN": "shell-fixture"}, clear=True):
            path = Path(directory) / ".env"
            path.write_text("GITHUB_TOKEN=file-fixture\nSWERANK_API_INTERVAL=4\n", encoding="utf8")
            load_local_env(path)
            self.assertEqual(os.environ["GITHUB_TOKEN"], "shell-fixture")
            self.assertEqual(os.environ["SWERANK_API_INTERVAL"], "4")


if __name__ == "__main__":
    unittest.main()
