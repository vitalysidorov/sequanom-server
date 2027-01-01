import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_test_reports


class ReportGuardTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        mock = patch.object(check_test_reports, "REPORTS", self.directory)
        mock.start()
        self.addCleanup(mock.stop)

    def reports(self, skipped=0):
        for suite in check_test_reports.SUITES:
            (self.directory / f"TEST-fixture.{suite}.xml").write_text(
                f'<testsuite tests="2" failures="0" errors="0" skipped="{skipped}"/>'
            )

    def test_passes_complete_reports(self):
        self.reports()
        check_test_reports.main()

    def test_fails_missing_reports(self):
        with self.assertRaises(SystemExit):
            check_test_reports.main()

    def test_fails_skipped_reports(self):
        self.reports(skipped=1)
        with self.assertRaises(SystemExit):
            check_test_reports.main()
