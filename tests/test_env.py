import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from chatroom.env import load_env


class EnvTests(unittest.TestCase):
    def test_loads_dotenv_without_overwriting_exported_values(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"EXISTING_TEST_VALUE": "shell"}, clear=True
        ):
            path = Path(directory) / ".env"
            path.write_text("export OPENROUTER_API_KEY='dummy#key'\n"
                            "EXISTING_TEST_VALUE=file # comment\n")
            load_env(path)
            self.assertEqual(os.environ["OPENROUTER_API_KEY"], "dummy#key")
            self.assertEqual(os.environ["EXISTING_TEST_VALUE"], "shell")

    def test_malformed_value_does_not_disclose_content(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text("OPENROUTER_API_KEY='dummy-secret\n")
            with self.assertRaisesRegex(ValueError, r"^Invalid .env value on line 1\.$"):
                load_env(path)
