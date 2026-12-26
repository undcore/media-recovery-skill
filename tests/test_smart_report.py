"""Saved SMART report checks using synthetic data only."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".agents/skills/media-recovery/scripts/smart_report.py"
sys.path.insert(0, str(SCRIPT.parent))
import smart_report


def ata_report(reallocated=0, pending=0, uncorrectable=0, crc=0):
    table = [
        {"id": num, "name": name, "raw": {"value": count, "string": str(count)}}
        for num, name, count in (
            (5, "Reallocated_Sector_Ct", reallocated),
            (197, "Current_Pending_Sector", pending),
            (198, "Offline_Uncorrectable", uncorrectable),
            (199, "UDMA_CRC_Error_Count", crc),
        )
    ]
    return {"device": {"protocol": "ATA", "name": "PRIVATE-device"},
            "smart_status": {"passed": True}, "smartctl": {"exit_status": 0},
            "ata_smart_attributes": {"table": table}, "serial_number": "PRIVATE-serial"}


def nvme_report(**overrides):
    fields = {"critical_warning": 0, "media_errors": 0, "available_spare": 100,
              "available_spare_threshold": 10, "percentage_used": 0}
    fields.update(overrides)
    return {"device": {"protocol": "NVMe"}, "smart_status": {"passed": True},
            "nvme_smart_health_information_log": fields}


class SmartReportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name).resolve()
        self.path = self.directory / "PRIVATE-report.json"

    def load(self, report):
        self.path.write_text(json.dumps(report), encoding="utf-8-sig")
        return smart_report.load_smart_report(self.path)

    def cli(self, *args, code=0):
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), *args],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, code, result.stderr)
        for output in (result.stdout, result.stderr):
            self.assertNotIn("PRIVATE", output)
            self.assertNotIn(str(self.directory), output)
        return result

    def test_no_flags_requires_sufficient_observations(self):
        for report, protocol in ((ata_report(), "ata"), (nvme_report(), "nvme")):
            with self.subTest(protocol=protocol):
                self.assertEqual(self.load(report), {"protocol": protocol, "status": "no_flags",
                                                     "findings": []})
                del report["smart_status"]
                self.assertEqual(self.load(report)["status"], "unknown")

    def test_ata_pending_and_uncorrectable_override_pass(self):
        report = ata_report(reallocated=2, pending=7, uncorrectable=4, crc=12)
        report["smartctl"].update(argv=["PRIVATE-command"], output=["PRIVATE-raw"])
        self.load(report)
        before = self.path.read_bytes()
        result = self.cli(self.path)
        self.assertFalse(result.stderr)
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(json.loads(result.stdout), {"protocol": "ata", "status": "critical",
            "findings": [
                {"code": "ata_reallocated_sectors", "severity": "warning", "value": 2},
                {"code": "ata_pending_sectors", "severity": "critical", "value": 7},
                {"code": "ata_offline_uncorrectable", "severity": "critical", "value": 4},
                {"code": "ata_interface_crc_errors", "severity": "warning", "value": 12},
            ]})

    def test_ata_vendor_specific_or_duplicate_rows_do_not_imply_clean_counters(self):
        for edits in ({"name": "PRIVATE_vendor_metric"}, {"raw": {"value": True}},
                      {"raw": {"value": 65536, "string": "0 (1 0)"}},
                      {"raw": {"value": "99", "string": "99"}}):
            with self.subTest(edits=edits):
                report = ata_report()
                table = report["ata_smart_attributes"]["table"]
                table[1].update(edits)
                self.assertEqual(self.load(report)["status"], "unknown")
        report = ata_report()
        table = report["ata_smart_attributes"]["table"]
        table.append(table[1])
        self.assertEqual(self.load(report)["status"], "unknown")

    def test_ata_collection_error_and_exit_flags(self):
        report = ata_report()
        report["smartctl"]["exit_status"] = 4
        self.assertEqual(self.load(report)["status"], "unknown")
        report["smartctl"]["exit_status"] = 4 | 8 | 16 | 32 | 64 | 128
        result = self.load(report)
        self.assertEqual(result["status"], "critical")
        self.assertEqual([item["code"] for item in result["findings"]], [
            "smart_status_failed", "ata_prefail_threshold", "ata_past_threshold",
            "ata_error_log", "ata_self_test_log", "report_incomplete",
        ])

    def test_nvme_reports_critical_byte_and_selected_health_counters(self):
        result = self.load(nvme_report(critical_warning=8, media_errors=2**100,
                                      available_spare=5, percentage_used=130))
        self.assertEqual(result["status"], "critical")
        self.assertEqual({item["code"]: item["value"] for item in result["findings"]}, {
            "nvme_critical_warning": 8, "nvme_media_errors": 2**100,
            "nvme_low_available_spare": 5, "nvme_endurance_used": 130,
        })
        self.assertEqual(self.load(nvme_report(media_errors=3))["status"], "warning")
        for overrides in ({"critical_warning": -1}, {"media_errors": False},
                          {"available_spare": 101}, {"percentage_used": 256}):
            with self.subTest(overrides=overrides):
                self.assertEqual(self.load(nvme_report(**overrides))["status"], "unknown")

    def test_unknown_or_conflicting_report(self):
        for report in ({}, {"device": {"protocol": "PRIVATE-unknown"}},
                       {**ata_report(), "nvme_smart_health_information_log": {}},
                       {"device": {"protocol": "SCSI"}, "smart_status": {"passed": True}}):
            result = self.load(report)
            self.assertEqual((result["protocol"], result["status"]), ("unknown", "unknown"))
        result = self.load({"smart_status": {"passed": False}})
        self.assertEqual((result["protocol"], result["status"]), ("unknown", "critical"))

    def test_invalid_file_errors_are_private(self):
        for data in (b'{"PRIVATE":', b'[]', b'{"PRIVATE":0,"PRIVATE":0}', b'{"PRIVATE":NaN}',
                     b'\xffPRIVATE'):
            with self.subTest(data=data[:20]):
                self.path.write_bytes(data)
                result = self.cli(self.path, code=2)
                self.assertFalse(result.stdout)
                self.assertEqual(result.stderr.strip(), smart_report.INPUT_ERROR)
        self.cli(self.directory, code=2)
        self.cli(self.directory / "PRIVATE-missing.json", code=2)
        self.cli("--PRIVATE-invalid-argument", code=2)

    def test_size_limit_rejects_report_before_opening(self):
        self.path.write_bytes(b'{"PRIVATE":12345}')
        with patch.object(smart_report, "MAX_REPORT_BYTES", 4), patch("builtins.open") as opener:
            with self.assertRaisesRegex(smart_report.SmartReportError, "SMART report unavailable"):
                smart_report.load_smart_report(self.path)
            opener.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32", "Windows path syntax")
    def test_windows_device_and_pipe_names_rejected_without_opening(self):
        with patch("pathlib.Path.lstat") as lstat, patch("builtins.open") as opener:
            for path in (r"\\.\PhysicalDrive99", r"\\.\pipe\PRIVATE", r"\\PRIVATE\share\file.json",
                         r"C:\PRIVATE\NUL.json", r"C:\PRIVATE.json:stream"):
                with self.subTest(path=path), self.assertRaises(smart_report.SmartReportError):
                    smart_report.load_smart_report(path)
            lstat.assert_not_called()
            opener.assert_not_called()

    def test_link_report_rejected(self):
        self.load(ata_report())
        link = self.directory / "PRIVATE-link.json"
        try:
            link.symlink_to(self.path)
        except OSError:
            self.skipTest("Symlink creation unavailable")
        with self.assertRaises(smart_report.SmartReportError):
            smart_report.load_smart_report(link)


if __name__ == "__main__":
    unittest.main()
