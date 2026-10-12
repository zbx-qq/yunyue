"""独立文件日志只收集主动发送的流程消息。"""

import io
import logging
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import billing_test_log


class TestBillingLog(unittest.TestCase):
    def test_file_log_survives_disabled_external_logging_and_writes_console(self):
        old_path = billing_test_log._log_path
        disabled = logging.root.manager.disable
        try:
            with tempfile.TemporaryDirectory() as directory, patch.object(sys, "stdout", io.StringIO()) as console:
                path = Path(directory) / "logs" / "test.log"
                billing_test_log.enable_file_logging(path)
                logging.disable(logging.CRITICAL)
                billing_test_log.emit("已进入地区编辑；未提交银行卡")
                self.assertIn("已进入地区编辑；未提交银行卡", path.read_text(encoding="utf-8"))
                self.assertIn("已进入地区编辑；未提交银行卡", console.getvalue())
        finally:
            billing_test_log._log_path = old_path
            logging.disable(disabled)


if __name__ == "__main__":
    unittest.main()
