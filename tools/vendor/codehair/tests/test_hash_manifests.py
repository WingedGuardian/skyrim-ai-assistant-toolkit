"""CH-SEC-001: a hash manifest keyed by file paths is not a credential, even when a path says 'token' or 'secret'."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from bench import fixtures  # noqa: E402
from codehair import config, inventory  # noqa: E402
from codehair.checks import Context, run_all  # noqa: E402


def digest(seed: str, n: int = 64) -> str:
    return hashlib.sha512(seed.encode()).hexdigest()[:n]


class HashManifests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="codehair-hash-")
        self.pkg = fixtures.build_clean(os.path.join(self.tmp, "pkg"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def sec(self, name, payload):
        fixtures.write(self.pkg, name, json.dumps(payload, indent=1).encode("utf-8"))
        package = inventory.open_package(self.pkg)
        findings, _, _ = run_all(Context(package, config.load(None, {}), None, {"only": ["CH-SEC"]}))
        return [f.rule for f in findings]

    def test_file_paths_with_token_or_secret_in_them_map_to_digests(self):
        manifest = {
            "C:\\\\Program Files\\\\VS\\\\include\\\\stop_token": digest("a"),
            "prompts/farengar_secret-fire_67E.prompt": digest("b"),
            "lib/tokenizer.json": digest("c", 40),
            "src/Token.py": digest("d", 32),
        }
        self.assertEqual(self.sec("manifest.json", manifest), [])

    def test_a_credential_name_with_a_hex_value_is_still_reported(self):
        self.assertEqual(self.sec("cfg.json", {"api_token": digest("e")}), ["CH-SEC-001"])

    def test_a_file_named_key_with_a_non_hex_value_is_still_reported(self):
        self.assertEqual(self.sec("cfg.json", {"secret.json": "Zq8Xv2Lm9Rt4Wb7Nc3Hd6Ks1Pj5Fg0YaE"}), ["CH-SEC-001"])

    def test_a_dotted_credential_name_is_not_a_file_path(self):
        # a Steam Web API key is 32 hex characters, an old GitHub token 40: `.apikey` / `.token` is no file extension
        # (values chosen to pass the rule's own entropy floor, so only the path-or-not decision is tested)
        self.assertEqual(self.sec("cfg.json", {"steam.apikey": "0f1e2d3c4b5a69788796a5b4c3d2e1f0"}), ["CH-SEC-001"])

    def test_a_dotted_token_name_is_not_a_file_path(self):
        self.assertEqual(self.sec("cfg.json", {"github.token": digest("g", 40)}), ["CH-SEC-001"])


if __name__ == "__main__":
    unittest.main()
