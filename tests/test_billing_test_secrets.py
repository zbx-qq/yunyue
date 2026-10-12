"""使用虚构数据测试 DPAPI 存储，不连接生产服务。"""

import sys
import io
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from billing_test_secrets import TestCardDataError, load_test_card_data, save_test_card_data
import billing_test_secrets as secrets


@unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
class TestCardStorageTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "test.dpapi"
        self.card = {"card_no": "4" + "1" * 15, "cvv": "0" * 3, "expired_at": "12/30"}

    def tearDown(self):
        self.directory.cleanup()

    def test_round_trip_preserves_all_fields_and_leading_zero(self):
        save_test_card_data(self.card, self.path)
        self.assertEqual(load_test_card_data(self.path), self.card)
        self.assertNotIn(self.card["card_no"].encode(), self.path.read_bytes())
        self.assertFalse(self.path.with_name(self.path.name + ".tmp").exists())

    def test_corrupted_data_fails_without_revealing_content(self):
        save_test_card_data(self.card, self.path)
        self.path.write_bytes(b"invalid protected data")
        with self.assertRaises(TestCardDataError) as result:
            load_test_card_data(self.path)
        self.assertNotIn(self.card["card_no"], str(result.exception))

    def test_missing_data_fails_without_prompt(self):
        with self.assertRaises(TestCardDataError):
            load_test_card_data(self.path)

    def test_invalid_cvv_does_not_create_file(self):
        with self.assertRaises(TestCardDataError):
            save_test_card_data({**self.card, "cvv": 9}, self.path)
        self.assertFalse(self.path.exists())

    def interactive(self, responses, terminal=True):
        with patch.object(sys,'argv',['configure','--interactive']), \
                patch('billing_test_secrets.sys.stdin.isatty',return_value=terminal), \
                patch('billing_test_secrets.getpass.getpass',side_effect=responses) as prompt, \
                patch('billing_test_secrets.default_data_path',return_value=self.path), \
                patch('billing_test_secrets.sys.stdout',new_callable=io.StringIO) as output:
            code=secrets.main()
        return code,output.getvalue(),prompt.call_count

    def test_interactive_input_is_encrypted_without_echoing_values(self):
        code,output,calls=self.interactive([self.card['card_no'],self.card['cvv'],self.card['expired_at']])
        self.assertEqual(code,0);self.assertEqual(calls,3)
        self.assertEqual(load_test_card_data(self.path),self.card)
        for value in self.card.values():self.assertNotIn(value,output)
        self.assertNotIn(self.card['card_no'].encode(),self.path.read_bytes())

    def test_interactive_invalid_values_preserve_existing_encrypted_data(self):
        save_test_card_data(self.card,self.path);before=self.path.read_bytes()
        code,output,_=self.interactive([self.card['card_no'],'invalid-private-value',self.card['expired_at']])
        self.assertEqual(code,1);self.assertEqual(self.path.read_bytes(),before)
        self.assertNotIn('invalid-private-value',output)

    def test_interactive_pipe_input_is_rejected_before_prompt_or_write(self):
        code,_,calls=self.interactive([],terminal=False)
        self.assertEqual(code,1);self.assertEqual(calls,0);self.assertFalse(self.path.exists())

    def test_interactive_echo_fallback_is_rejected_without_writing(self):
        def unavailable(_):
            warnings.warn('hidden input unavailable',secrets.getpass.GetPassWarning)
            return 'would-echo'
        code,output,_=self.interactive(unavailable)
        self.assertEqual(code,1);self.assertFalse(self.path.exists());self.assertNotIn('would-echo',output)

    def test_interactive_cancel_preserves_existing_data(self):
        save_test_card_data(self.card,self.path);before=self.path.read_bytes()
        code,_,_=self.interactive([self.card['card_no'],KeyboardInterrupt()])
        self.assertEqual(code,1);self.assertEqual(self.path.read_bytes(),before)


if __name__ == "__main__":
    unittest.main()
