"""Tests for the secrets rules (CH-SEC-*). Credentials are assembled at run time: this file holds none."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from bench import fixtures, mutation  # noqa: E402
from codehair import config, inventory, scope  # noqa: E402
from codehair.checks import Context, run_all  # noqa: E402


def check(path, **cfg):
    package = inventory.open_package(path)
    return run_all(Context(package, config.load(None, cfg), None, {"only": ["CH-SEC"]}))


class Secrets(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="codehair-sec-")
        self.pkg = fixtures.build_clean(os.path.join(self.tmp, "pkg"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def rules(self, **cfg):
        findings, _, _ = check(self.pkg, **cfg)
        return [f for f in findings]

    def test_clean_package_has_no_secret_findings(self):
        self.assertEqual(self.rules(), [])

    def test_a_vendor_token_is_a_blocker_and_is_never_printed(self):
        mutation._m_sec001(self.pkg)
        hit = self.rules()
        self.assertEqual([(f.rule, f.severity, f.line) for f in hit], [("CH-SEC-001", "blocker", 3)])
        token = mutation.fake_github_token()
        self.assertNotIn(token, hit[0].title + hit[0].detail)
        self.assertIn(token[:4], hit[0].detail)

    def test_every_vendor_format_is_recognised(self):
        samples = {
            "AWS": "AK" + "IA" + "ABCDEFGHIJKLMNOP",
            "Google": "AI" + "za" + "A" * 35,
            "Slack": "xo" + "xb-" + "1234567890-abcdefghij",
            "Anthropic": "sk-" + "ant-" + "a1b2c3d4e5f6g7h8i9j0",
            "key block": "-----BEGIN " + "RSA PRIVATE KEY-----",
        }
        for name, value in samples.items():
            fixtures.write(self.pkg, "t.txt", ("x " + value + "\n").encode("ascii"))
            self.assertEqual([f.rule for f in self.rules()], ["CH-SEC-001"], name)

    def test_a_generic_assignment_needs_a_high_entropy_value(self):
        fixtures.write(self.pkg, "a.json", b'{"apikey": "Zq8Xv2Lm9Rt4Wb7Nc3Hd6Ks1Pj5Fg0YaE"}')
        self.assertEqual([f.rule for f in self.rules()], ["CH-SEC-001"])

    def test_placeholders_and_plain_words_are_not_secrets(self):
        fixtures.write(self.pkg, "a.json", b'{"apikey": "YOUR_API_KEY_GOES_HERE_PLEASE", "token": "aaaaaaaaaaaaaaaaaaaaaaaa", '
                                           b'"secret": "ScriptNameWithoutDigitsAtAll"}')
        self.assertEqual(self.rules(), [])

    def test_a_key_inside_a_binary_is_found_by_its_vendor_format_only(self):
        fixtures.write(self.pkg, "SKSE/Plugins/Thing.dll", b"MZ\x00\x00" + mutation.fake_github_token().encode("ascii") + b"\x00")
        self.assertEqual([f.rule for f in self.rules()], ["CH-SEC-001"])
        fixtures.write(self.pkg, "SKSE/Plugins/Thing.dll", b"MZ\x00\x00password=Zq8Xv2Lm9Rt4Wb7Nc3Hd6Ks1Pj5Fg0\x00")
        self.assertEqual(self.rules(), [])

    def test_a_key_inside_a_zip_is_found(self):
        out = os.path.join(self.tmp, "p.zip")
        with zipfile.ZipFile(out, "w") as z:
            z.writestr("readme.txt", "hi\n")
            z.writestr("notes.txt", "token " + mutation.fake_github_token())
        findings, _, _ = check(out)
        self.assertEqual([f.rule for f in findings], ["CH-SEC-001"])

    def test_credential_files_by_name(self):
        for name in (".env", "id_rsa", "nexus_api_key.txt", "creds/server.pem"):
            fixtures.write(self.pkg, name, b"x")
        self.assertEqual(sorted(f.file for f in self.rules() if f.rule == "CH-SEC-002"),
                         [".env", "creds/server.pem", "id_rsa", "nexus_api_key.txt"])
        fixtures.write(self.pkg, "key.pub", b"x")
        self.assertNotIn("key.pub", [f.file for f in self.rules()])

    def test_allow_secrets_silences_one_path(self):
        mutation._m_sec002(self.pkg)
        self.assertEqual(self.rules(allow_secrets=[".env"]), [])

    def test_a_personal_path_is_minor_and_a_placeholder_is_not(self):
        fixtures.write(self.pkg, "a.txt", b"C:\\Users\\you\\x and C:\\Users\\Public\\y and C:/Users/%USERNAME%/z\n")
        self.assertEqual(self.rules(), [])
        mutation._m_sec003(self.pkg)
        self.assertEqual([(f.rule, f.severity) for f in self.rules()], [("CH-SEC-003", "minor")])

    def test_a_credential_is_never_filed_as_pre_existing(self):
        mutation._m_sec001(self.pkg)
        finding = self.rules()[0]
        diff = {"changed": [], "new": []}
        out = scope.classify([finding], diff, [finding.file])
        self.assertEqual(out[0].scope, "in-diff")

    def test_a_file_over_the_read_limit_is_a_note_not_a_pass(self):
        fixtures.write(self.pkg, "big.txt", b"a")
        from codehair.checks import secrets
        saved, secrets.MAX_READ = secrets.MAX_READ, 0
        try:
            findings, notes, _ = check(self.pkg)
        finally:
            secrets.MAX_READ = saved
        self.assertIn("CH-SEC-001", {n.rule for n in notes})


if __name__ == "__main__":
    unittest.main()
