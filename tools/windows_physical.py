"""Hosted Windows only. VHD GUI acceptance and separate regular-file timing."""
from contextlib import contextmanager
from pathlib import Path
import os
import random
import statistics
import subprocess
import sys
import tempfile
import time
import tkinter as tk
from unittest.mock import patch

from windows_explorer import wait, Explorer, mounted, expect, formatted, SIZE, sha
from win_disk import WindowsDisk, win_error
from windows import execute, Spans
from meter import Meter
import physical


def fixture(folder):
    vhd = folder/"lab.vhd"
    rng = random.Random(201)
    items = {f"sample{i}.bin":rng.randbytes(65536) for i in range(24)}
    with formatted(vhd,"NTFS") as drive:
        for name,data in items.items():
            (drive/name).write_bytes(data)
    truth = vhd.read_bytes()[:SIZE]
    starts = [truth.index(data) for data in items.values()]
    expect(all(p%512==0 for p in starts),"alignment")
    return vhd,truth,starts,items


def gui(folder,vhd,truth,starts,items):
    before = sha(vhd.read_bytes())
    job = folder/"capture"
    bad = starts[3]+4096
    root = tk.Tk()
    app = Explorer(root)
    app.direct()
    w = app.imaging
    w.stable.set(True)
    w.job.set(str(job))
    seen = set()
    slow = True
    with mounted(vhd):
        num = WindowsDisk(job,vhd=vhd).meta["number"]
        w.number.set(str(num))

        def factory(dest,number):
            expect(number==num and dest==job,"review")
            disk = WindowsDisk(dest,vhd=vhd)
            read = disk.read

            def fault(p,n):
                if slow:
                    time.sleep(.12)
                if p<=bad<p+n:
                    raise win_error(23)
                sectors = range(p//512,(p+n)//512)
                expect(seen.isdisjoint(sectors),"repeat successful read")
                seen.update(sectors)
                return read(p,n)
            disk.read = fault
            return disk

        def stage(i,pause=False):
            w.mode.set(physical.MODES[i])
            w.inspect_button.invoke()
            wait(app)
            expect(w.review is not None,"review failed "+w.note["text"])
            w.go.invoke()
            expect(not app.busy,"missing approval")
            w.code.set(w.review.challenge)
            w.approved.set(True)
            w.result = None
            w.go.invoke()
            if pause:
                end = time.monotonic()+65
                while app.busy and not (w.meter.latest or {}).get("good"):
                    root.update()
                    expect(time.monotonic()<end,"pause timeout")
                    time.sleep(.01)
                w.pause.invoke()
            wait(app)
            expect(w.result is not None,"capture failed "+w.note["text"])
            return w.result["status"]

        with patch.object(physical,"WindowsDisk",factory):
            expect(stage(0,True)=="paused","pause")
            slow = False
            expect(stage(1)=="partial","resume")
            expect(stage(2)=="partial" and w.result["selected_pending"]==512,"refine")
    expect(before==sha(vhd.read_bytes()),"changed source")
    expect(len(seen)==SIZE//512-1,"coverage")
    w.open.invoke()
    app.open_button.invoke()
    wait(app)
    expect(set(items)<=app.rows.keys(),"catalog")
    from budget import advise
    first = advise(app.current.preview(set(items)), SIZE, {"sample3.bin":100})
    expect(not first["names"] and first["ready"]==23 and first["held"]==1
           and first["reason"]=="review_only","bad sector is not a retry permission")
    print("BUDGET NTFS 23 extractable, 1 held, zero requests recommended")
    root.destroy()
    import files
    out = folder/"extract"
    files.recover(job/"recovered.img",out,table=job/"progress.map",targets=["sample0.bin","sample3.bin"])
    expect(any(f.is_file() and f.read_bytes()==items["sample0.bin"] for f in out.rglob("*")),"file")
    expect(not any(f.is_file() and f.stat().st_size==65536 and f.read_bytes()!=items["sample0.bin"]
                   for f in out.rglob("*")),"incomplete export")
    print("PHYSICAL GUI read-only VHD paused, resumed, refined, detached unchanged, 24 listed, sample exact")


class Flat:
    key = token = "synthetic"
    size,unit = SIZE,512

    def __init__(self,job,bad):
        self.job,self.bad = job,bad

    @contextmanager
    def connect(self):
        with (self.job.parent/"source.img").open("rb",buffering=0) as self.f:
            yield

    def read(self,p,n):
        if any(p<=b<p+n for b in self.bad):
            raise win_error(23)
        self.f.seek(p)
        return self.f.read(n)


def score(image,table,truth,bad,starts):
    data = image.read_bytes()
    good = bytearray(SIZE//512)
    for line in table.read_text().splitlines():
        fields = line.partition("#")[0].split()
        if len(fields)==3 and fields[2]=="+":
            p,n = [int(x,0) for x in fields[:2]]
            expect(p%512==n%512==0 and p+n<=SIZE and data[p:p+n]==truth[p:p+n],"false success")
            good[p//512:(p+n)//512] = bytes([1])*(n//512)
    expect(not any(good[b//512] for b in bad),"fault claimed")
    return sum(good),sum(all(good[p//512:p//512+128]) for p in starts)


def bench(folder,vhd,truth,starts,items):
    exe = Path(os.environ["RUNNER_TEMP"])/"cygwin64/bin/ddrescue.exe"
    (folder/"source.img").write_bytes(truth)
    for case,bad in [("clean",[]),("isolated",[p+4096 for p in starts[::6]]),
                     ("cluster",[starts[9]+4096+i*512 for i in range(4)])]:
        mask = ["0 + 1"]
        last = 0
        for b in sorted(bad):
            if b>last:
                mask.append(f"{last} {b-last} +")
            mask.append(f"{b} 512 -")
            last = b+512
        mask.append(f"{last} {SIZE-last} +")
        (folder/"mask.map").write_bytes(("\n".join(mask)+"\n").encode())
        times = {"native":[],"gnu":[]}
        scores = {}
        for i in range(3):
            for name in list(times)[::1 if i%2==0 else -1]:
                job = folder/(case+name+str(i))
                image,table = job/"recovered.img",job/"progress.map"
                start = time.perf_counter()
                if name=="gnu":
                    job.mkdir()
                    subprocess.run([str(exe),"-q","--test-mode=mask.map","--extend-outfile="+str(SIZE),
                                    "source.img",job.name+"/recovered.img",job.name+"/progress.map"],
                                   check=True,cwd=folder,timeout=90)
                    for path in (image,table):
                        with path.open("r+b") as f:
                            os.fsync(f.fileno())
                else:
                    disk = Flat(job,bad)
                    for refine in ([False,True] if bad else [False]):
                        result = execute(disk,disk.token,True,wanted=Spans([(0,SIZE)]),
                                         meter=Meter(),resume=refine,refine=refine)
                        expect(result["status"] in ("finished","partial"),"stopped")
                times[name].append(round(time.perf_counter()-start,4))
                value = score(image,table,truth,bad,starts)
                expect(scores.setdefault(name,value)==value,"inconsistent")
                print("TRIAL",case,name,value,times[name][-1])
                image.unlink()
        print("BENCH",case,scores,{n:statistics.median(t) for n,t in times.items()})
    expect((folder/"source.img").read_bytes()==truth,"input changed")


if __name__=="__main__":
    expect(os.environ.get("GITHUB_ACTIONS")=="true" and
           os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted" and
           os.environ.get("RUNNER_OS")=="Windows","hosted Windows only")
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()
        {"gui":gui,"bench":bench}[sys.argv[1]](folder,*fixture(folder))
    expect(not folder.exists(),"cleanup")
    print("PHYSICAL cleaned")
