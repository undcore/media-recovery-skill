"""Reconcile synthetic legacy records against a known Windows VHD, then resume."""
import hashlib
import json
import os
from pathlib import Path
import random
import tempfile

from windows_files import formatted, SIZE
from windows_lab import mounted, storage, expect
from win_disk import WindowsDisk, win_error
from windows import execute
from history import analyze, reviewed_ranges
from device import Stop
from files import recover

CANARY = "PRIVATE_FIXTURE_" + "X"*15


def sha(data):
    return hashlib.sha256(data).hexdigest()


def put(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def logs(folder, rescued, offsets):
    text = [
        "[*] 실제 파일 직접 추출 및 포렌식 복구 시작",
        "[추출 진행] 정상파일: 7개 | 휴지통복구: 1개 | 영구삭제포렌식: 0개",
        "[+] 추출 세션 완료! 정상파일: 16개 | 휴지통복구: 2개 | 영구삭제포렌식: 1개",
        "[*] 실제 파일 직접 추출 및 포렌식 복구 시작",
        "[추출 진행] 정상파일: 27개 | 휴지통복구: 2개 | 영구삭제포렌식: 1개",
        "[!] 파일 클러스터 읽기 오류 "+CANARY,
        "[+] 외장 하드 핸들 재연결 성공",
        "[추출 진행] 정상파일: 30개 | 휴지통복구: 2개 | 영구삭제포렌식: 1개",
        "[!] 파일 클러스터 읽기 오류",
    ]
    extraction = folder/"extraction.log"
    extraction.write_text("\n".join(text),encoding="utf-8-sig")
    events = [dict(event="start",disk_size=SIZE), dict(event="checkpoint",rescued_bytes=4096),
              dict(event="disconnect"), dict(event="start",disk_size=SIZE), dict(event="reconnect"),
              dict(event="read_error",offset=offsets[86],length=4096, detail=CANARY),
              dict(event="checkpoint",rescued_bytes=rescued+4096)]
    copy = folder/"copy.jsonl"
    copy.write_text("\n".join(json.dumps(row) for row in events))
    return extraction, copy


def run(folder, fs):
    rng = random.Random(300)
    names = [f"group{i//50}/item{i%50:02}.bin" for i in range(110)]
    truth = {name:rng.randbytes(32768+i) for i,name in enumerate(names)}
    selected = names[:100]
    hashes = {n:sha(truth[n]) for n in selected}
    vhd = folder/"source.vhd"
    with formatted(vhd,fs) as root:
        for i in range(3):
            (root/f"group{i}").mkdir()
        for name,data in truth.items():
            (root/name).write_bytes(data)
        record_id = (root/names[99]).stat().st_ino & ((1 << 48)-1)
    original = sha(vhd.read_bytes())
    raw = vhd.read_bytes()[:SIZE]
    offsets = [raw.index(truth[n])+4096 for n in names]
    expect(all(p%512 == 0 for p in offsets), "fixture alignment")
    # A real P2 output directory, including paths that share a basename.
    prior = folder/"prior"
    base = folder/"source.img"
    base.write_bytes(raw)
    recover(base,prior,complete=True,targets=names[20:30])
    saved = folder/"saved"
    for i in [*range(20), *range(60,70)]:
        dest = saved/names[i]
        dest.parent.mkdir(exist_ok=True,parents=True)
        data = truth[names[i]]
        if i >= 65:
            data = data[:4096]+bytes(4096)+data[8192:]
        elif i >= 60:
            data = bytes(len(data))
        dest.write_bytes(data)
    image = bytearray(raw)
    intervals, cursor, events = [], 0, []
    for p,i in sorted((p,i) for i,p in enumerate(offsets) if not 30 <= i < 50):
        state = "-" if 90 <= i < 95 else "*" if 80 <= i < 90 else "?"
        intervals.extend([[cursor,p,"+"],[p,p+4096,state]])
        cursor = p+4096
        if not 50 <= i < 60:
            image[p:cursor] = bytes(4096)
    intervals.append([cursor,SIZE,"+"])
    stats = dict(rescued_bytes=SIZE-90*4096,skipped_bytes=10*4096,
                 untested_bytes=75*4096,bad_bytes=5*4096)
    for i in [30,31,80,90]:
        events.append(dict(offset=offsets[i],length=4096))
    table = put(folder/"old.json",dict(disk_size=SIZE,stats=stats,intervals=intervals,
                                       error_events=events, label=CANARY))
    base.write_bytes(image)
    t = table.stat().st_mtime
    os.utime(base,(t+30,t+30))
    extraction, copy = logs(folder,stats["rescued_bytes"],offsets)
    excluded = [[p,p+4096] for p in offsets[95:(99 if fs=="NTFS" else 100)]]
    skip = put(folder/"skip.json",dict(unit="bytes",bad_intervals=excluded,
                                       bad_rnums=[record_id] if fs=="NTFS" else []))
    inputs = [table, extraction, copy, skip, base, *saved.glob("*/*.bin"), *prior.glob("*")]
    fingerprints = [sha(p.read_bytes()) for p in inputs]
    job = folder/"patch"
    def review(tag, resume=False, trusted=True):
        out = folder/tag
        summary = analyze(base, table, out, selected, hashes=hashes if trusted else None,
                          copies=saved, prior=prior,
                          extraction_log=extraction, copy_log=copy, exclude=skip,
                          patch=job if resume else None, paired=resume, export=True)
        report = json.loads((out/"report.json").read_text())
        expect(report["inventory"]["files"] == 30 and report["extraction"]["latest_counts"] == [30,2,1],
               "inventory mismatch or cumulative count summed")
        expect([s["last_counts"] for s in report["extraction"]["sessions"]] ==
               [[16,2,1],[30,2,1]] and report["extraction"]["interrupted"], "extraction sessions")
        expect(report["map"]["event_coverage"] == {"now_covered":2,"uncovered":2},
               "event coverage")
        expect(len(report["copy"]["sessions"]) == 2 and report["copy"]["latest_vs_map"] == "ahead",
               "copy restart and stale map")
        expect(set(["image_newer_than_map","extraction_interrupted","copy_interrupted",
                    "inventory_differs","copy_snapshot_differs"]) <= set(summary["warnings"]),
               "missing discrepancy")
        for item in report["files"]:
            if "output" in item:
                expect((out/item["output"]).read_bytes() == truth[item["name"]], "wrong export")
        share = json.loads((out/"share.json").read_text())
        expect(all(type(v) is bool for v in share.values()) and
               CANARY not in json.dumps([share,summary,report]), "raw text echoed")
        return out/"resume.json", report

    plan, result = review("first")
    expected = (["saved_verified"]*30+["image_verified"]*20+["unrecorded_verified"]*10+
                ["pending"]*30+["held"]*10)
    expect([r["status"] for r in result["files"]] == expected, "initial classification")
    requested = set(offsets[60:90])
    allowed = set(requested)
    groups = json.loads(plan.read_text())["plan"]["sweep"]
    expect(len(groups) == 30 and {tuple(g[0]) for g in groups} == {(p,4096) for p in requested},
           "plan precision or recall")
    print(fs, "initial 100/100, requested gaps 30/30, held 10, stale verified 10, same-size wrong 10")
    success, failed_once = [], set()

    def phase(disk, ticket, resume, refine=False, interrupt=False):
        native = disk.read
        def injected(p,n):
            expect(any(a <= p and p+n <= a+4096 for a in allowed), "outside approved selection")
            expect(all(p+n <= a or a+k <= p for a,k in success), "successful range requested twice")
            if interrupt and len(success) == 7:
                storage(vhd,"Dismount-DiskImage -ImagePath $env:TEST_VHD | Out-Null")
                return native(p,n)
            if p in offsets[80:86] and p not in failed_once:
                failed_once.add(p)
                raise win_error(1117)
            if any(p <= a+512 < p+n for a in offsets[86:90]):
                raise win_error(23)
            body = native(p,n)
            success.append((p,n))
            return body
        disk.read = injected
        try:
            wanted = reviewed_ranges(ticket,disk,resume,refine)
            return execute(disk,disk.token,True,wanted=wanted,resume=resume,
                           refine=refine,adaptive=True)
        finally:
            disk.read = native

    with mounted(vhd):
        disk = WindowsDisk(job,vhd=vhd)
        r = phase(disk,plan,False,interrupt=True)
        expect(len(success)==7 and r["status"] not in ("finished","partial"), "physical VHD detach")
    after, report = review("detached",True)
    expect(report["summary"]["sweep_bytes"] == 23*4096, "interrupted coverage")
    with mounted(vhd):
        disk = WindowsDisk(job,vhd=vhd)
        r = phase(disk,after,True)
        expect(r["errors"] == 10, "expected first failures")
        try:
            reviewed_ranges(after,disk,True,False)
        except Stop as err:
            expect(str(err) == "stale_patch","wrong rejection")
        else:
            raise AssertionError("stale resume ticket accepted")
        refine, report = review("swept",True)
        expect(report["summary"]["refine_bytes"] == 40960, "deferred coverage")
        r = phase(disk,refine,True,True)
        expect(r["selected_pending"] == 2048, "sector isolation")
    done, final = review("final",True)
    expect(not done.exists(), "unexpected automatic retry")
    expect(final["summary"]["held_bytes"] == 10*4096+2048, "held totals")
    expect(sum(n for p,n in success) == 120832, "new bytes")
    expect([row["status"] for row in final["files"]] ==
           expected[:60]+["image_verified"]*26+["held"]*14, "final classification")
    print(fs,"trusted reference: resumed after 7, final exact 86/100, held 14, repeat reads 0")
    # Independent run with the same fixture and no trusted source hashes.
    # Only the test oracle can tell which of the indistinguishable copies are wrong.
    job = folder/"no-hash-patch"
    success, failed_once = [], set()
    untrusted, audit = review("no-hash",trusted=False)
    expect(audit["summary"]["statuses"] ==
           dict(unverified_copy=35,map_covered=20,pending=35,held=10),"untrusted classification")
    groups = json.loads(untrusted.read_text())["plan"]["sweep"]
    allowed = {p for group in groups for p,n in group}
    expect(len(requested & allowed)==25 and len(allowed-requested)==10 and
           len(requested-allowed)==5,"untrusted precision and recall")
    with mounted(vhd):
        disk = WindowsDisk(job,vhd=vhd)
        phase(disk,untrusted,False)
        ticket, _ = review("no-hash-swept",True,False)
        phase(disk,ticket,True,True)
    ticket, audit = review("no-hash-final",True,False)
    expect(not ticket.exists() and audit["summary"]["statuses"] ==
           dict(unverified_copy=35,map_covered=51,held=14),"untrusted post check")
    valid = sum((saved/r["name"]).is_file() and (saved/r["name"]).read_bytes() == truth[r["name"]]
                for r in audit["files"] if r["status"] == "unverified_copy")
    valid += sum((prior/f"{i:08d}.bin").read_bytes() == truth[names[20+i]] for i in range(10))
    expect(valid == 30 and sum("output" in r for r in audit["files"]) == 51,"oracle count")
    print(fs,"no trusted hashes: TP 25 FP 10 FN 5; exact exports 51, existing exact 30,",
          "unverified 35, held 14, oracle total 81/100")
    expect(sha(vhd.read_bytes()) == original and
           [sha(p.read_bytes()) for p in inputs] == fingerprints,"input changed")
    print(fs,"stale plan rejected, source and prior copies unchanged")


if __name__ == "__main__":
    expect(os.environ.get("GITHUB_ACTIONS") == "true" and
           os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and
           os.environ.get("RUNNER_OS") == "Windows","hosted Windows only")
    for fs in ("NTFS","FAT32","exFAT"):
        with tempfile.TemporaryDirectory() as tmp:
            run(Path(tmp).resolve(),fs)
        expect(not Path(tmp).exists(),"cleanup")
        print(fs,"detached, temporary directory removed")
