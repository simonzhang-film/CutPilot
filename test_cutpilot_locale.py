import ast
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from string import Formatter

from cutpilot_locale import ASSETS, catalog, editor_keys, preference_path, read_language, resolve_language


class LocaleTest(unittest.TestCase):
    def test_language_resolution(self):
        for tag in ("zh-Hant", "zh-TW", "zh_HK", "zh-Hant-MO"):
            self.assertEqual(resolve_language("system", tag), "zh-Hant")
        for tag in ("zh-Hans-TW", "zh_CN", "fr-FR", ""):
            self.assertEqual(resolve_language("system", tag), "zh-Hans")
        self.assertEqual(resolve_language("system", "en-GB"), "en")
        self.assertEqual(resolve_language("zh-Hans", "en-US"), "zh-Hans")
        self.assertEqual(resolve_language("zh-Hant", "zh-CN"), "zh-Hant")
        self.assertEqual(resolve_language("en", "zh-Hant"), "en")

    def test_invalid_preferences_and_reload(self):
        with TemporaryDirectory() as home, patch.dict(os.environ, HOME=home):
            path = preference_path()
            path.parent.mkdir()
            for value in ('{', 'null', '{"language":[]}', '{"language":"xx"}'):
                path.write_text(value)
                self.assertEqual(read_language(), 'system')
            path.write_text(json.dumps(dict(language="zh-Hant")))
            self.assertEqual(read_language(), "zh-Hant")

    def test_catalog_keys_and_placeholders(self):
        en, tw = catalog("en"), catalog("zh-Hant")
        self.assertEqual(en.keys(), tw.keys())
        self.assertTrue(set(editor_keys()) <= en.keys())
        fields = lambda text: [name for _, name, _, _ in Formatter().parse(text) if name is not None]
        for key in en:
            for translation in (en[key], tw[key]):
                self.assertTrue(translation.strip())
                self.assertEqual(fields(key), fields(translation), key)
        for filename in ("app_latest.py", "cutpilot_model_ui.py", "cutpilot_locale.py"):
            tree = ast.parse((ASSETS.parent / filename).read_text())
            for call in ast.walk(tree):
                if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "ui" and isinstance(call.args[0], ast.Constant):
                    self.assertIn(call.args[0].value, en)
