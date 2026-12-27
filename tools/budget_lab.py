"""Compare budgeted selection on a synthetic flat donor. No hardware access."""
import errno
import json
from pathlib import Path
import sys
import tempfile
from threading import Event
from unittest.mock import patch

from recovery_lab import B, ROOT, expect

sys.path.insert(0, str(ROOT / "tests"))
from test_guided import fixture

from guided import ImageReader
from live import recover
from meter import Meter
from project import Project
from windows import Spans, range_groups

BUDGET = 26 * B
WEIGHTS = {"NOTES.TXT": 2, "LATE.TXT": 3, "PHOTO.BMP": 15, "SPLIT.BIN": 10}
SAVED = "SPLIT.BIN"
PHOTO_FAULT_SECTOR = 8204


def small_first(preview, budget):
    """Simulate a whole-file budget cutoff using the existing sweep's size order."""
    plan = preview.plan["plan"]
    pending = [row["name"] for row in preview.report["files"] if row["status"] == "pending"]
    groups = range_groups(plan["sweep"], plan["size"], plan["unit"]).groups
    expect(len(pending) == len(groups), "unexpected non-sweep lab candidate")
    ordered = sorted(zip(pending, groups), key=lambda item: (item[1][0], item[1][1][0][0]))
    names = []
    for name, (cost, _) in ordered:
        if cost > budget:
            break
        names.append(name)
        budget -= cost
    return tuple(sorted(names))


def trial(root, project, donor, truth, names, fault_sector):
    preview = project.preview(names)
    scope = preview.plan["plan"]
    wanted = range_groups(scope["sweep"], scope["size"], scope["unit"])
    attempted, successful = [], []
    source_read = ImageReader.read

    def read(reader, pos, size):
        expect(wanted.before(pos + size) - wanted.before(pos) == size, "read outside selection")
        attempted.append((pos, size))
        if fault_sector is not None and pos <= fault_sector * B < pos + size:
            raise OSError(errno.EIO, "simulated permanent sector fault")
        data = source_read(reader, pos, size)
        successful.append((pos, pos + len(data)))
        return data

    root.mkdir()
    with patch.object(ImageReader, "read", read):
        updated, _, result = recover(project, preview, str(donor), str(root / "patch"),
                                     30, True, Event(), Meter())
    output = root / "export"
    updated.export(output, updated.preview(tuple(truth)))
    rows = json.loads((output / "report.json").read_text(encoding="utf-8"))["files"]
    recovered = []
    for row in rows:
        if "output" not in row:
            continue
        name = row["name"]
        expect(name in names and row["status"] == "image_verified", "unexpected export")
        expect((output / row["output"]).read_bytes() == truth[name], f"wrong fixture bytes: {name}")
        recovered.append(name)
    gained = Spans(successful).prefix[-1]
    planned = wanted.prefix[-1]
    requested = sum(size for _, size in attempted)
    expect(requested == planned <= BUDGET, "unexpected sweep budget")
    expect(result["source_requests"] == len(attempted), "wrong request count")
    expect(result["new_source_bytes"] == gained, "wrong successful byte count")
    return dict(selected=list(names), planned_bytes=planned, source_requests=len(attempted),
                actual_requested_bytes=requested, unique_successful_bytes=gained,
                recovered=recovered, recovered_files=len(recovered),
                recovered_payload_bytes=sum(len(truth[name]) for name in recovered),
                importance_gained=sum(WEIGHTS[name] for name in recovered), read_errors=result["errors"])


def main():
    from budget import advise

    with tempfile.TemporaryDirectory(prefix="budget-lab-") as directory:
        root = Path(directory)
        values, donor, truth = fixture(root)
        copies = root / "copies"
        copies.mkdir()
        (copies / SAVED).write_bytes(truth[SAVED])
        project = Project(dict(values, copies=str(copies)))
        all_files = project.preview(tuple(truth))
        saved = next(row for row in all_files.report["files"] if row["name"] == SAVED)
        expect(saved["status"] == "saved_verified" and "bytes" not in saved, "saved copy charged work")
        without_copy = Project(values).preview((SAVED,))
        saved_bytes = without_copy.report["summary"]["sweep_bytes"]
        expect(saved_bytes == 4 * B, "unexpected saved-copy comparison cost")

        baseline = small_first(all_files, BUDGET)
        advice = advise(all_files, BUDGET, WEIGHTS)
        recommended = advice["names"]
        expect(baseline == ("LATE.TXT", "NOTES.TXT"), "unexpected small-first selection")
        expect(set(recommended) == {"NOTES.TXT", "PHOTO.BMP"}, "unexpected recommendation")
        expect(advice["exact"] and advice["cost"] == BUDGET and advice["score"] == 17,
               "incorrect recommendation estimate")

        runs = {}
        for scenario, fault in (("clean", None), ("permanent_photo_fault", PHOTO_FAULT_SECTOR)):
            runs[scenario] = {
                policy: trial(root / f"{scenario}-{policy}", project, donor, truth, names, fault)
                for policy, names in (("small_first", baseline), ("importance", recommended))
            }
        expect(runs["clean"]["importance"]["importance_gained"] == 17, "clean importance gain")
        expect(runs["clean"]["small_first"]["importance_gained"] == 5, "clean baseline gain")
        adverse = runs["permanent_photo_fault"]
        expect(adverse["importance"]["importance_gained"] == 2 and adverse["importance"]["read_errors"] == 1
               and adverse["small_first"]["importance_gained"] == 5, "expected fault counterexample")

    print(json.dumps(dict(
        experiment="Synthetic FAT16 flat donor, one actual recovery sweep per policy, no refinement",
        baseline="Whole-file cutoff simulated using existing small-first sweep priority",
        error_model="Any request overlapping photo sector 8204 returns synthetic EIO in the fault case",
        byte_accounting="Requested bytes include failed calls at the donor-reader boundary",
        budget_planned_bytes=BUDGET, fixture_files=len(truth), eligible_files=len(truth) - 1,
        importance_weights=WEIGHTS, trusted_saved_file=SAVED, trusted_saved_importance=WEIGHTS[SAVED],
        trusted_copy_avoided_planned_bytes=saved_bytes,
        runs=runs,
    ), indent=2))


if __name__ == "__main__":
    main()
