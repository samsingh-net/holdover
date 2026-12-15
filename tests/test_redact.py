import unittest

from helpers import ROOT  # noqa: F401  (puts the package on sys.path)
from holdover.redact import redact


class RedactTests(unittest.TestCase):
    def test_known_token_shapes(self):
        samples = [
            "sk-ant-api03-" + "a" * 40,
            "sk-proj-" + "b" * 40,
            "ghp_" + "c" * 36,
            "github_pat_" + "d" * 40,
            "AKIA" + "E" * 16,
            "xoxb-1234567890-abcdefghij",
            "AIza" + "f" * 35,
            "sk_live_" + "g" * 24,
        ]
        for sample in samples:
            with self.subTest(sample=sample[:8]):
                self.assertNotIn(sample, redact(f"use {sample} please"))

    def test_assignments_keep_name_hide_value(self):
        out = redact("export API_KEY=hunter2 and password: 'p@ss word'")
        self.assertIn("API_KEY=[REDACTED]", out)
        self.assertIn("password: [REDACTED]", out)
        self.assertNotIn("hunter2", out)
        self.assertNotIn("p@ss", out)

    def test_bearer_and_url_credentials(self):
        out = redact("curl -H 'Authorization: Bearer abcdefghijklmnop123' https://bob:s3cret@example.com/x")
        self.assertNotIn("abcdefghijklmnop123", out)
        self.assertNotIn("s3cret", out)
        self.assertIn("https://[REDACTED]@example.com/x", out)

    def test_json_flags_and_basic_auth(self):
        cases = ['{"api_key": "abc123xyz"}', '"password": "hunter2"', "mysql --password hunter2 -u root",
                 "--api-key=zzz123", "Authorization: Basic dXNlcjpwYXNzd29yZA=="]
        for text in cases:
            with self.subTest(text=text):
                out = redact(text)
                for secret in ("abc123xyz", "hunter2", "zzz123", "dXNlcjpwYXNzd29yZA"):
                    self.assertNotIn(secret, out)
        self.assertEqual(redact("--token-file ~/.tok"), "--token-file ~/.tok")

    def test_private_key_block(self):
        block = "-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----"
        self.assertEqual(redact(block), "[REDACTED]")

    def test_plain_text_untouched(self):
        text = "Fix the token refresh bug in auth.py and add a test"
        self.assertEqual(redact(text), text)

    def test_empty(self):
        self.assertEqual(redact(""), "")
        self.assertEqual(redact(None), "")


if __name__ == "__main__":
    unittest.main()
