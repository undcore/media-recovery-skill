"""Summarize an existing smartctl JSON file. no_flags is limited to this snapshot."""

import argparse
import json
import os
from pathlib import Path
import stat
import sys

from triage import check


MAX_REPORT_BYTES = 4 * 1024 * 1024
ATA_COUNTERS = {
    5: ("Reallocated_Sector_Ct", "ata_reallocated_sectors", "warning"),
    197: ("Current_Pending_Sector", "ata_pending_sectors", "critical"),
    198: ("Offline_Uncorrectable", "ata_offline_uncorrectable", "critical"),
    199: ("UDMA_CRC_Error_Count", "ata_interface_crc_errors", "warning"),
}
ATA_EXIT_FLAGS = (
    (4, "ata_prefail_threshold", "critical"),
    (5, "ata_past_threshold", "warning"),
    (6, "ata_error_log", "warning"),
    (7, "ata_self_test_log", "warning"),
)
ATA_KEY = "ata_smart_attributes"
NVME_KEY = "nvme_smart_health_information_log"
INPUT_ERROR = "SMART report unavailable, unsafe or invalid. Use a saved local JSON file."


class SmartReportError(ValueError):
    """The input was unavailable, unsafe or invalid."""


def field(section, key):
    return section.get(key) if isinstance(section, dict) else None


def uint(value, bits):
    return value if type(value) is int and 0 <= value < 2**bits else None


def finding(code, severity, value=1):
    return {"code": code, "severity": severity, "value": value}


def detect_protocol(report):
    declared = field(report.get("device"), "protocol")
    if declared not in (None, "ATA", "NVMe"):
        return "unknown"
    ata = declared == "ATA" or ATA_KEY in report
    nvme = declared == "NVMe" or NVME_KEY in report
    if ata == nvme:
        return "unknown"
    return "ata" if ata else "nvme"


def ata_findings(report):
    table = field(report.get(ATA_KEY), "table")
    if not isinstance(table, list):
        return [], False
    rows_by_id = {attribute_id: [] for attribute_id in ATA_COUNTERS}
    for row in table:
        attribute_id = uint(field(row, "id"), 8)
        if attribute_id in rows_by_id:
            rows_by_id[attribute_id].append(row)

    findings = []
    valid_ids = set()
    for attribute_id, (expected_name, code, severity) in ATA_COUNTERS.items():
        rows = rows_by_id[attribute_id]
        if len(rows) != 1 or rows[0].get("name") != expected_name:
            continue
        raw = rows[0].get("raw")
        count = uint(field(raw, "value"), 48)
        # An ATA vendor can pack multiple quantities in a single raw value.
        # If smartctl supplied a rendering, accept only agreement with one count.
        if count is None or raw.get("string", str(count)) != str(count):
            continue
        valid_ids.add(attribute_id)
        if count:
            findings.append(finding(code, severity, count))
    complete = {5, 197, 198} <= valid_ids and (not rows_by_id[199] or 199 in valid_ids)
    return findings, complete


def nvme_findings(report):
    log = report.get(NVME_KEY)
    critical = uint(field(log, "critical_warning"), 8)
    media_errors = uint(field(log, "media_errors"), 128)
    spare = uint(field(log, "available_spare"), 8)
    spare_threshold = uint(field(log, "available_spare_threshold"), 8)
    used = uint(field(log, "percentage_used"), 8)
    valid_spare = spare is not None and spare_threshold is not None and max(spare, spare_threshold) <= 100

    findings = []
    if critical:
        findings.append(finding("nvme_critical_warning", "critical", critical))
    if media_errors:
        findings.append(finding("nvme_media_errors", "warning", media_errors))
    if valid_spare and spare < spare_threshold:
        findings.append(finding("nvme_low_available_spare", "warning", spare))
    if used is not None and used >= 100:
        findings.append(finding("nvme_endurance_used", "warning", used))
    return findings, valid_spare and None not in (critical, media_errors, used)


def summarize_smart_report(report):
    """Classify recognized fields from a parsed JSON object."""
    if not isinstance(report, dict):
        raise SmartReportError(INPUT_ERROR)

    protocol = detect_protocol(report)
    findings, complete = [], False
    if protocol == "ata":
        findings, complete = ata_findings(report)
    elif protocol == "nvme":
        findings, complete = nvme_findings(report)

    smart = report.get("smartctl")
    exit_status = uint(field(smart, "exit_status"), 8)
    exit_bits = exit_status or 0
    passed = field(report.get("smart_status"), "passed")
    if passed is False or (protocol != "unknown" and exit_bits & 0x08):
        findings.insert(0, finding("smart_status_failed", "critical"))
    if protocol == "ata":
        findings.extend(finding(code, severity) for bit, code, severity in ATA_EXIT_FLAGS
                        if exit_bits & (1 << bit))

    malformed_exit = isinstance(smart, dict) and "exit_status" in smart and exit_status is None
    complete = complete and type(passed) is bool and not malformed_exit and not (exit_bits & 0x07)
    if not complete:
        findings.append(finding("report_incomplete", "info"))
    severities = {item["severity"] for item in findings}
    status = next((level for level in ("critical", "warning") if level in severities),
                  "no_flags" if complete else "unknown")
    return {"protocol": protocol, "status": status, "findings": findings}


def json_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise SmartReportError(INPUT_ERROR)
    return obj


def invalid_constant(_value):
    raise SmartReportError(INPUT_ERROR)


def load_smart_report(path):
    """Read one bounded, regular local report and return its privacy-filtered summary."""
    try:
        path = Path(path)
        checked = check(path)
        if checked.st_size > MAX_REPORT_BYTES:
            raise SmartReportError(INPUT_ERROR)

        def open_report(name, flags):
            return os.open(name, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))

        with open(path, "rb", opener=open_report) as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(checked, opened):
                raise SmartReportError(INPUT_ERROR)
            data = stream.read(MAX_REPORT_BYTES + 1)
        if len(data) > MAX_REPORT_BYTES:
            raise SmartReportError(INPUT_ERROR)
        report = json.loads(data.decode("utf-8-sig"), object_pairs_hook=json_object,
                            parse_constant=invalid_constant)
        return summarize_smart_report(report)
    except (OSError, TypeError, ValueError, RecursionError, OverflowError):
        raise SmartReportError(INPUT_ERROR) from None


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid arguments. Use --help.\n")


def main():
    parser = Parser(prog="smart_report.py", description=__doc__)
    parser.add_argument("report", type=Path, metavar="REPORT.json")
    args = parser.parse_args()
    try:
        print(json.dumps(load_smart_report(args.report), indent=2))
    except SmartReportError as error:
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
