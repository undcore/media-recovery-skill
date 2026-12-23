"""Paired P3 / P3.5 trials on the same synthetic, read-only Windows VHD."""
import hashlib
import io
import json
import os
from pathlib import Path
import random
import struct
import subprocess
import sys
import tempfile
import zipfile
import zlib

ROOT = Path(__file__).resolve().parents[1]
REF = ROOT/"p3-reference"
PIN = "2711cca03b7a2704920e607858e08f124cab8c01"
GAP = 4096
MODES = ("P3", "P3.5", "P3.5-fill")


def expect(ok, why):
    if not ok:
        raise AssertionError(why)


def picture(rng):
    def chunk(kind, payload):
        return (struct.pack(">I",len(payload))+kind+payload+
                struct.pack(">I",zlib.crc32(kind+payload)))
    pixels = b"".join(b"\0"+rng.randbytes(768) for _ in range(64))
    return (b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">2I5B",256,64,8,2,0,0,0))+
            chunk(b"IDAT",zlib.compress(pixels))+chunk(b"IEND",b""))


def archive(rng, method):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for filename, data in [("notes.txt",b"test"),("media.bin",rng.randbytes(40000))]:
            z.writestr(zipfile.ZipInfo(filename), data, compress_type=method)
    return buf.getvalue()


def fill(data, value):
    return data[:GAP]+bytes([value])*GAP+data[2*GAP:]


def corpus():
    # The first 100 selections reproduce the earlier history trial, including duplicate basenames.
    rng = random.Random(300)
    truth = {f"group{i//50}/item{i%50:02}.bin":rng.randbytes(32768+i) for i in range(100)}
    rng = random.Random(350)
    for j in range(120):
        if j < 8 or 50 <= j < 60:
            ext, data = "png", picture(rng)
        elif j < 24 or 60 <= j < 80:
            ext, data = "zip", archive(rng, 0 if j < 16 or 60 <= j < 70 else 8)
        else:
            ext, data = "bin", rng.randbytes(20000+j*71)
            if 36 <= j < 40:
                data = fill(data,255*(j%2))  # legitimate uniform data, a false alarm control
        truth[f"mixed/part{j:03}.{ext}"] = data
    return truth


def setup(folder, truth, raw):
    from files import recover
    from windows_history import logs
    names = list(truth)
    offsets = [raw.index(data)+GAP for data in truth.values()]
    expect(len(set(offsets)) == len(names) and all(p%512 == 0 for p in offsets), "layout")
    base = folder/"base.img"
    base.write_bytes(raw)
    prior = folder/"prior"
    recover(base,prior,complete=True,targets=names[20:30])
    index = prior/"index.json"
    rows = json.loads(index.read_text())["files"]
    index.write_text(json.dumps(dict(files=[dict(name=r["name"],output=r["output"],status="covered")
                                            for r in rows])))
    saved = folder/"saved"
    for i in [*range(20),*range(60,70),*range(100,200)]:
        name = names[i]
        dest = saved/name
        dest.parent.mkdir(parents=True,exist_ok=True)
        data = truth[name]
        if 60 <= i < 65:
            data = bytes(len(data))
        elif 65 <= i < 70 or 180 <= i < 190:
            data = fill(data,0 if i < 70 else 255*(i%2))
        elif 140 <= i < 144:
            data = data[:-512]
        elif 144 <= i < 180 or 190 <= i < 200:
            k = 512 if i < 150 else GAP+101+i
            data = data[:k]+bytes([data[k]^16])+data[k+1:]
        dest.write_bytes(data)
    image, cursor, rows = bytearray(raw), 0, []
    for p,i in sorted((p,i) for i,p in enumerate(offsets) if not 30 <= i < 50):
        code = "-" if 90 <= i < 95 else "*" if 80 <= i < 90 else "?"
        expect(p >= cursor, "overlap")
        if cursor < p:
            rows.append([cursor,p,"+"])
        rows.append([p,p+GAP,code])
        cursor = p+GAP
        if not (50 <= i < 60 or 210 <= i < 215):
            image[p:cursor] = bytes(GAP)
    rows.append([cursor,len(image),"+"])
    base.write_bytes(image)
    counts = [sum(b-a for a,b,s in rows if s == code) for code in "+*?-"]
    stats = dict(zip(("rescued_bytes","skipped_bytes","untested_bytes","bad_bytes"),counts))
    (folder/"old.json").write_text(json.dumps(dict(disk_size=len(image),intervals=rows,stats=stats)))
    logs(folder,counts[0],offsets)
    held = [[offsets[i],offsets[i]+GAP] for i in [*range(95,100),*range(215,220)]]
    (folder/"skip.json").write_text(json.dumps(dict(unit="bytes",bad_intervals=held)))
    (folder/"offsets.json").write_text(json.dumps(offsets))


def worker(mode):
    # Import the released P3 code in a separate process. Neither analyzer receives reference hashes.
    repository = REF if mode == "P3" else ROOT
    sys.path.insert(0,str(repository/".agents/skills/media-recovery/scripts"))
    import history
    from windows import execute
    from win_disk import WindowsDisk, win_error
    expect(Path(history.__file__).resolve().is_relative_to(repository), "wrong reader")
    truth = corpus()
    names = list(truth)
    positions = json.loads(Path("offsets.json").read_text())
    opts = {"retry_fill":True} if mode == "P3.5-fill" else {}
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as tmp:
        job = Path(tmp)/"patch"
        def analyze(tag):
            out = Path(tmp)/tag
            history.analyze(Path("base.img"),Path("old.json"),out,names,
                            prior=Path("prior"),copies=Path("saved"),extraction_log=Path("extraction.log"),
                            copy_log=Path("copy.jsonl"),exclude=Path("skip.json"),export=True,
                            patch=job if job.exists() else None, paired=job.exists(),**opts)
            report = json.loads((out/"report.json").read_text())
            expect(not json.loads((out/"share.json").read_text())["trusted_matches"], "reference leak")
            for row in report["files"]:
                if "output" in row:
                    expect((out/row["output"]).read_bytes() == truth[row["name"]],"bad export")
            return out/"resume.json",report["files"]

        ticket, rows = analyze("start")
        groups = json.loads(ticket.read_text())["plan"]["sweep"]
        wanted = set()
        for group in groups:
            for p,n in group:
                expect(p in positions and n == GAP,"unexpected plan")
                wanted.add(positions.index(p))
        expect(wanted.isdisjoint([*range(90,100),*range(215,220)]),"excluded file")
        transient = {positions[i] for i in (80,81,82,83,84,85,150,180,200)}
        bad = {positions[i]+512 for i in (86,87,88,89,152,163,187,202)}
        success = []
        def phase(resume, refine=False):
            disk = WindowsDisk(job,vhd=Path.cwd()/"trial.vhd")
            native = disk.read
            def read(p,n):
                expect(any(positions[i]<=p and p+n<=positions[i]+GAP for i in wanted), "off plan")
                expect(all(p+n<=a or a+k<=p for a,k in success), "repeat success")
                if not resume and len(success)==7:
                    raise win_error(1167)
                if p in transient:
                    transient.remove(p)
                    raise win_error(1117)
                if any(p<=a<p+n for a in bad):
                    raise win_error(23)
                data = native(p,n)
                success.append((p,n))
                return data
            disk.read = read
            return execute(disk,disk.token,True,wanted=history.reviewed_ranges(ticket,disk,resume,refine),
                           adaptive=True,resume=resume,refine=refine)
        result = phase(False)
        expect(len(success)==7 and result["status"]=="disconnected","disconnect")
        ticket, _ = analyze("restart")
        phase(True)
        ticket, _ = analyze("retry")
        phase(True,True)
        ticket, final = analyze("final")
        expect(not ticket.exists(),"remaining automatic work")
        exact = set()
        damaged = set()
        existing = set()
        for i,row in enumerate(final):
            name = names[i]
            f = Path("prior")/f"{i-20:08}.bin" if 20<=i<30 else Path("saved")/name
            if f.exists():
                existing.add(i)
                if f.read_bytes() == truth[name]:
                    exact.add(i)
                else:
                    damaged.add(i)
            if "output" in row:
                exact.add(i)
        for label,subset in [("legacy",set(range(100))),("mixed",set(range(100,220)))]:
            marked = wanted & existing & subset
            broken = damaged & subset
            tp,fp,fn = len(marked & broken),len(marked-broken),len(broken-marked)
            tn = len(existing & subset)-tp-fp-fn
            values = [tp,fp,fn,tn,len(exact & subset),len(wanted & subset)]
            print(mode,label,"TP FP FN TN exact planned",*values,flush=True)
            if label == "legacy":
                expect(values == ([10,0,0,30,86,40] if mode=="P3.5-fill" else [5,0,5,30,81,35]),
                       "legacy result")
            else:
                expected = {"P3":[10,0,50,40,64,25],"P3.5":[40,0,20,40,92,55],
                            "P3.5-fill":[50,4,10,36,101,69]}
                expect(values == expected[mode],"mixed result")


def main(folder,fs):
    from windows_files import formatted, SIZE
    from windows_lab import mounted
    vhd = folder/"trial.vhd"
    truth = corpus()
    with formatted(vhd,fs) as root:
        for name,data in truth.items():
            (root/name).parent.mkdir(exist_ok=True)
            (root/name).write_bytes(data)
        (root/"unselected.bin").write_bytes(random.Random(5).randbytes(65536))
    setup(folder,truth,vhd.read_bytes()[:SIZE])
    def snapshot():
        return {f:hashlib.sha256(f.read_bytes()).digest() for f in folder.rglob("*") if f.is_file()}
    original = snapshot()
    with mounted(vhd):
        for mode in MODES:
            subprocess.run([sys.executable,"-B","-u",str(Path(__file__).resolve()),mode],
                           check=True,cwd=folder,timeout=240)
    expect(snapshot()==original, "source or history changed")


if __name__ == "__main__":
    expect(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")
           =="github-hosted" and os.environ.get("RUNNER_OS")=="Windows","hosted Windows only")
    if len(sys.argv)==2:
        worker(sys.argv[1])
    else:
        expect(subprocess.check_output(["git","-C",str(REF),"rev-parse","HEAD"],text=True).strip()
               == PIN,"wrong P3 checkout")
        for fs in ("NTFS","FAT32","exFAT"):
            print(fs,flush=True)
            with tempfile.TemporaryDirectory() as tmp:
                main(Path(tmp).resolve(),fs)
            expect(not Path(tmp).exists(),"cleanup")
            print(fs,"VHD unchanged and detached, all trial files removed",flush=True)
