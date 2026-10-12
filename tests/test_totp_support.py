import base64
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from totp_support import TotpCandidate, extract_totp_candidates, generate_totp


class TotpTests(unittest.TestCase):
    def test_rfc6238_sha1_sha256_sha512_vectors(self):
        keys = [(b"12345678901234567890", "SHA1", "94287082"),
                (b"12345678901234567890123456789012", "SHA256", "46119246"),
                (b"1234567890123456789012345678901234567890123456789012345678901234", "SHA512", "90693936")]
        for key, algorithm, expected in keys:
            candidate = TotpCandidate(base64.b32encode(key).decode().rstrip("="), algorithm, 8, 30)
            self.assertEqual(generate_totp(candidate, 59), expected)

    def test_grouped_secret_extraction_does_not_uppercase_password(self):
        secret = base64.b32encode(b"12345678901234567890").decode().rstrip("=")
        grouped = " ".join(secret[index:index+4] for index in range(0, len(secret), 4))
        remark = "account@example.test|aMixedPassword0123|" + secret.lower() + "|" + grouped + "|other@example.test"
        self.assertEqual([candidate.secret for candidate in extract_totp_candidates(remark)], [secret])

    def test_labeled_uri_priority_dedup_and_limit(self):
        keys = [base64.b32encode(value).decode().rstrip("=") for value in
                [b"12345678901234567890", b"abcdefghijklmnopqrst", b"ABCDEFGHIJKLMNOPQRST"]]
        remark = keys[2] + "|" + keys[0] + "|totp=" + keys[0].lower() + "|otpauth://totp/example?secret=" + keys[1] + "&algorithm=SHA256&digits=8&period=60"
        candidates = extract_totp_candidates(remark)
        self.assertEqual(len(candidates), 2)
        self.assertEqual({candidate.secret for candidate in candidates}, {keys[0], keys[1]})
        uri = next(candidate for candidate in candidates if candidate.secret == keys[1])
        self.assertEqual((uri.algorithm, uri.digits, uri.period), ("SHA256", 8, 60))
        self.assertNotIn(keys[0], repr(candidates))

    def test_invalid_or_short_unlabeled_values_not_candidates(self):
        for remark in [None, "12345678901234567890123456789012", "A" * 31, "ABCDEF234567ABCD", "B" * 52,
                       "otpauth://totp/example?secret=INVALID&algorithm=MD5"]:
            self.assertEqual(extract_totp_candidates(remark), [])


if __name__ == "__main__":
    unittest.main()
