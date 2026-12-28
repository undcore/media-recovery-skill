"""Hosted Windows fixture for byte-exact fusion of partial P2 extractions."""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import random
import tempfile

from windows_files import SIZE, expect, formatted
from files import recover
from fusion import combine


SECTOR = 512
FILE_SECTORS = 6
# Each tuple lists the missing logical sectors in three detached image copies.
GAPS = {
    "always.bin": ((), (), ()),
    "complete-a.bin": ((), (1,), (1,)),
    "complete-b.bin": ((2,), (), (2,)),
    "complete-c.bin": ((3,), (3,), ()),
    "two-first.bin": ((1,), (2,), (1, 2)),
    "two-second.bin": ((3,), (4,), (3, 4)),
    "three-needed.bin": ((2, 3), (1, 3), (1, 2)),
    "common-gap.bin": ((2,), (2, 3), (1, 2)),
    "version.bin": ((1,), (2,), (1, 2)),
    "silent.bin": ((1,), (2,), (1, 2)),
    "no-hash.bin": ((1,), (2,), (1, 2)),
    "wrong-hash.bin": ((1,), (2,), (1, 2)),
    "alpha/shared.bin": ((1,), (1,), (1,)),
    "beta/shared.bin": ((2,), (2,), (2,)),
}
# Copy B disagrees with another partial version and with a verified full copy.
# Copy A contains a silent error where neither other copy supplies bytes.
CHANGES = ({"silent.bin": 2}, {"version.bin": 4, "complete-a.bin": 4}, {})


def sector_locations(raw, truth):
    locations = {}
    for name, data in truth.items():
        for i in range(FILE_SECTORS):
            sector = data[i*SECTOR:(i+1)*SECTOR]
            start = raw.find(sector)
            expect(start >= 0 and start % SECTOR == 0 and raw.find(sector, start+1) < 0,
                   "ambiguous or unaligned fixture sector")
            locations[name, i] = start
    expect(len(set(locations.values())) == len(locations), "duplicate fixture sector")
    return locations


def extract(folder, fs, raw, truth, locations, replica):
    image = folder / f"copy-{replica}.img"
    table = folder / f"copy-{replica}.map"
    out = folder / f"extracted-{replica}"
    holes = sorted(locations[name, sector]
                   for name, replicas in GAPS.items() for sector in replicas[replica])
    lines, cursor = ["0 ? 1"], 0
    with image.open("xb") as dest:
        dest.write(raw)
        for start in holes:
            if cursor < start:
                lines.append(f"{cursor} {start-cursor} +")
            lines.append(f"{start} {SECTOR} ?")
            dest.seek(start)
            dest.write(bytes(SECTOR))
            cursor = start + SECTOR
        if cursor < SIZE:
            lines.append(f"{cursor} {SIZE-cursor} +")
        for name, sector in CHANGES[replica].items():
            start = locations[name, sector]
            expect(start not in holes, "silent change must be marked covered")
            dest.seek(start)
            dest.write(bytes([raw[start] ^ 0x01]))
    table.write_text("\n".join(lines) + "\n", encoding="ascii")
    summary = recover(image, out, table=table, targets=list(truth))
    expect(summary["filesystem"] == fs, "unexpected filesystem")
    rows = json.loads((out / "index.json").read_text(encoding="utf-8"))["files"]
    expect([row["name"] for row in rows] == list(truth), "unexpected extraction rows")
    exact = set()
    for row in rows:
        name = row["name"]
        missing = GAPS[name][replica]
        expected = bytearray(truth[name])
        if name in CHANGES[replica]:
            expected[CHANGES[replica][name]*SECTOR] ^= 0x01
        expected = b"".join(expected[i*SECTOR:(i+1)*SECTOR]
                            for i in range(FILE_SECTORS) if i not in missing)
        content = (out / row["output"]).read_bytes()
        expect(row["status"] == ("incomplete" if missing else "covered") and
               row["missing_bytes"] == len(missing)*SECTOR and content == expected,
               "unexpected extraction coverage or payload")
        if row["status"] == "covered" and content == truth[name]:
            exact.add(name)
    image.unlink()
    return out, exact


def evaluate(folder, fs, truth, extracts, hashes):
    count = len(extracts)
    inputs = [out for out, _ in extracts]
    exact_by_input = [names for _, names in extracts]
    already_complete = set.union(*exact_by_input)
    expected = {name: "incomplete" for name in truth}
    expected.update(dict.fromkeys(already_complete, "verified_copy"))
    expected.update({
        "two-first.bin": "merged",
        "two-second.bin": "merged",
        "version.bin": "conflict",
        "silent.bin": "hash_mismatch",
        "no-hash.bin": "unverified",
        "wrong-hash.bin": "hash_mismatch",
    })
    if count == 3:
        expected["three-needed.bin"] = "merged"
    preview = combine(inputs, hashes=hashes)
    out = folder / f"merged-{count}"
    expect(not out.exists(), "preview created an export folder")
    export = combine(inputs, hashes=hashes, out=out, expected=preview["token"])
    expected_counts = dict(Counter(expected.values()))
    for report in (preview, export):
        rows = report["files"]
        expect(len(rows) == len(expected) and report["summary"] == expected_counts and
               {row["name"]: row["status"] for row in rows} == expected,
               "unexpected fusion decisions")
    exact, published = set(), set()
    for row in export["files"]:
        output = row.get("output")
        if row["status"] in ("merged", "verified_copy"):
            expect(isinstance(output, str) and Path(output).name == output and
                   Path(output).suffix == ".bin" and output not in published,
                   "invalid publication")
            published.add(output)
            if (out / output).read_bytes() == truth[row["name"]]:
                exact.add(row["name"])
        else:
            expect(output is None, "unverified output published")
    expect({path.name for path in out.iterdir() if path.suffix == ".bin"} == published and
           len(exact) == len(published), "unreported or incorrect publication")
    best = max(map(len, exact_by_input))
    baseline, fused = len(already_complete), len(exact)
    expect((best, baseline, fused) == ((2, 3, 5) if count == 2 else (2, 4, 7)),
           "unexpected byte-exact totals")
    total = len(truth)
    print(fs, f"copies={count}", f"best_individual={best}/{total}",
          f"union_complete={baseline}/{total}", f"fusion={fused}/{total}",
          f"false_publications={len(published)-fused}",
          "decisions=" + json.dumps(expected_counts, sort_keys=True))


def run(folder, fs):
    rng = random.Random(13771)
    truth = {name: rng.randbytes(FILE_SECTORS*SECTOR) for name in GAPS}
    vhd = folder / "fusion.vhd"
    with formatted(vhd, fs) as root:
        for name, payload in truth.items():
            target = root / name
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(payload)
    with vhd.open("rb") as source:
        raw = source.read(SIZE)
    expect(len(raw) == SIZE, "short fixture image")
    locations = sector_locations(raw, truth)
    extracts = [extract(folder, fs, raw, truth, locations, copy) for copy in range(3)]
    hashes = folder / "trusted-hashes.json"
    catalog = {name: hashlib.sha256(payload).hexdigest() for name, payload in truth.items()
               if name != "no-hash.bin"}
    catalog["wrong-hash.bin"] = catalog["always.bin"]
    hashes.write_text(json.dumps(catalog), encoding="utf-8")
    for count in (2, 3):
        evaluate(folder, fs, truth, extracts[:count], hashes)


if __name__ == "__main__":
    expect(os.environ.get("GITHUB_ACTIONS") == "true" and
           os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and
           os.environ.get("RUNNER_OS") == "Windows" and os.name == "nt",
           "hosted Windows only")
    for fs in ("NTFS", "exFAT", "FAT32"):
        with tempfile.TemporaryDirectory() as tmp:
            run(Path(tmp).resolve(), fs)
        expect(not Path(tmp).exists(), "fixture cleanup failed")
