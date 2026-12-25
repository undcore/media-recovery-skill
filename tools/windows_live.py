"""Hosted Windows only. Exercise Tk controls and read-only VHD I/O with synthetic data."""
from collections import Counter
import json
import os
from pathlib import Path
from statistics import median
import tempfile
import time
import tkinter as tk
from unittest.mock import patch

from windows_sector_map import B, SIZE, populate, oracle, mounted, expect, put, sha
from windows_explorer import wait
from explorer import Explorer
from meter import Meter
from win_disk import WindowsDisk, win_error
from windows import execute, range_groups


def inputs(folder,raw,data,locations):
    # 64 selected small files, 8 interleaved large files. Two held, one unselected.
    names = list(data)[:64]+[f"large{i}.bin" for i in range(8)]
    other = list(data)[64]
    offsets = [locations[n][4096][0] for n in names+[other]]
    targets = set(offsets[:-3])
    missing = set(offsets)
    for name in names[-8:]:
        for i in range(8):
            p = locations[name][i*131072+8192][0]
            missing.add(p)
            targets.add(p)
    damaged = bytearray(raw)
    rows,cursor = [],0
    for p in sorted(missing):
        if p>cursor:
            rows.append([cursor,p,"+"])
        rows.append([p,p+B,"-" if p==offsets[-3] else "?"])
        damaged[p:p+B] = bytes(B)
        cursor = p+B
    rows.append([cursor,SIZE,"+"])
    base = folder/"old.img"
    base.write_bytes(damaged)
    state = put(folder/"record.json",dict(disk_size=SIZE,intervals=rows,stats=dict(
        rescued_bytes=SIZE-len(missing)*B,untested_bytes=(len(missing)-1)*B,
        skipped_bytes=0,bad_bytes=B)))
    exclude = put(folder/"exclude.json",dict(unit="bytes",bad_intervals=[[offsets[-2],offsets[-2]+B]]))
    hashes = put(folder/"hashes.json",{n:sha(data[n]) for n in names})
    return dict(image=base,table=state,exclude=exclude,hashes=hashes),names,targets,offsets


def exercise(root,folder,vhd,data,paths,names,targets,offsets):
    errors = []
    root.report_callback_exception = lambda *args:errors.append(args[0].__name__)
    job = folder/"patch"
    app = Explorer(root)
    for k,path in paths.items():
        app.paths[k].set(str(path))
    app.open_button.invoke()
    wait(app)
    app.change(set(names))
    app.inspect_button.invoke()
    wait(app)
    expect(app.preview.report["summary"]["sweep_bytes"]==len(targets)*B,"scope")
    eligible = app.current.preview(names,True)
    expect(eligible.report["summary"]["sweep_bytes"]==(len(targets)-16)*B,"held file policy")
    print("Same selection: default",len(targets),"sectors, defer held files",len(targets)-16)
    app.mask.set(True)
    app.redact()
    app.map_button.invoke()
    root.update()
    app.map_window.live_button.invoke()
    window = app.live
    window.source.set(str(vhd))
    window.reverse.set(True)
    window.job.set(str(job))
    window.start_button.invoke()
    expect(not window.running and not job.exists(),"no approval")
    real = WindowsDisk.read
    good = set()
    calls = Counter()
    transient,permanent = offsets[9],offsets[11]
    mode = "slow"
    frames = []
    stopped = []
    def read(d,p,n):
        expect(n==B and p in targets and p not in good,"duplicate or outside selection")
        calls[p] += 1
        if mode=="slow":
            time.sleep(.11)
        if mode=="disconnect" and not stopped:
            stopped.append(p)
            raise win_error(1167)
        if p==permanent or (p==transient and mode!="refine"):
            raise win_error(23 if p==permanent else 1117)
        result = real(d,p,n)
        good.add(p)
        return result

    def run():
        window.approved.set(True)
        window.start_button.invoke()
        expect(window.running,"not started")
        wait(app)
        expect(window.result and not window.approved.get(),"missing result or approval reused")
        print("GUI phase",mode,"setup ms",round(window.result["setup"]*1000,2),
              "copy ms",round(window.result["timing"]["wall"]*1000,2),
              "recheck ms",round(window.result["refresh"]*1000,2))
        expect(window.last["saved"]==window.last["good"],"unsaved progress")
        expect(window.last["saved"]==window.result["new_source_bytes"],"wrong count")
        expect(not errors,"Tk callback")
        return window.result

    with patch.object(WindowsDisk,"read",read):
        window.approved.set(True)
        window.start_button.invoke()
        until = time.monotonic()+90
        while window.running:
            root.update()
            expect(time.monotonic()<until,"worker timeout")
            if window.last and window.last["waiting"]:
                frames.append(window.last["good"])
                if window.last["requests"]>=5:
                    window.pause_button.invoke()
                    break
            time.sleep(.01)
        wait(app)
        expect(next(iter(calls))==max(targets),"reverse order")
        expect(len(set(frames))>=3 and frames==sorted(frames),"live progress")
        expect(window.result and window.result["status"]=="paused","pause")
        expect(0<len(good)<len(targets) and window.last["saved"]==len(good)*B,"checkpoint")
        before = calls.copy()
        for _ in range(15):
            root.update()
            time.sleep(.02)
        expect(calls==before,"pause still reading")
        print("Reverse order confirmed. Tk live frames",window.frames,"distinct progress",len(set(frames)),
              "saved sectors",len(good),"UI update ms",round(window.ui_seconds*1000,2))
        window.close_button.invoke()
        snapshot = folder/"session"
        app.save(snapshot)
        wait(app)
        # Discard the entire view and reopen the saved selection and new patch.
        app.back()
        app.form()
        app.read_project(snapshot/"project.json")
        wait(app)
        app.paired.set(True)
        app.open_button.invoke()
        wait(app)
        expect(app.selected==set(names),"lost selection")
        app.inspect_button.invoke()
        wait(app)
        app.live_button.invoke()
        window = app.live
        expect(not window.source.get(),"source restored automatically")
        window.source.set(str(vhd))
        mode = "disconnect"
        expect(run()["status"]=="disconnected" and sum(calls.values())==sum(before.values())+1,
               "automatic reconnect")
        mode = "resume"
        first = run()
        expect(first["errors"]+before[permanent]+before[transient]==2 and
               targets-good=={permanent,transient},"first pass")
        expect(app.preview.report["summary"]["refine_bytes"]==2*B,"refine plan")
        mode = "refine"
        last = run()
        expect(last["phase"]=="refine" and last["errors"]==1 and targets-good=={permanent},"refine")
        expect(not app.preview.plan and app.preview.report["summary"]["held_bytes"]==3*B,"held")
        expect(app.current.map.stats(permanent,permanent+B)["bad"]==B,"failed map")
        expect(all(app.current.map.stats(p,p+B)["patch"]==B for p in good),"saved map")
        expect(sum(calls.values())==len(targets)+3,"unexpected retry")
        window.close_button.invoke()
    output = folder/"export"
    app.export(output)
    wait(app)
    rows = json.loads((output/"report.json").read_text())["files"]
    saved = {r["name"] for r in rows if "output" in r}
    expect(saved==set(names)-{names[11],names[-2],names[-1]},"exported wrong file")
    for row in rows:
        if "output" in row:
            expect(row["status"]=="image_verified" and
                   (output/row["output"]).read_bytes()==data[row["name"]],"wrong bytes")
    expect(not errors,"Tk errors")
    print("Tk selected",len(names),"eligible sectors",len(targets),"saved",len(good),
          "held sectors 3, files exact",len(saved),"duplicate successful reads 0, outside reads 0")
    print("Paused, reopened, simulated disconnect, manual resume, refinement and export passed")


def profile(folder,vhd,raw):
    mib = 1<<20
    for mode in ("sequential","scattered","delayed","errors"):
        samples = []
        pairs = ([(mib,32*mib)] if mode=="sequential" else
                 [(mib+i*32768,4096) for i in range(256)])
        for trial in range(3):
            job = folder/f"{mode}-{trial}"
            disk = WindowsDisk(job,vhd=vhd)
            original = disk.read
            injected = 0
            def read(p,n):
                nonlocal injected
                i = (p-mib)//32768
                if mode in {"delayed","errors"} and i%32==0:
                    start = time.perf_counter()
                    time.sleep(.105 if mode=="delayed" else .045)
                    injected += time.perf_counter()-start
                    if mode=="errors":
                        raise win_error(23)
                return original(p,n)
            disk.read = read
            wanted = range_groups([[[p,n]] for p,n in pairs],SIZE,B)
            result = execute(disk,disk.token,True,wanted=wanted,adaptive=True,meter=Meter())
            expect(result["errors"]==(8 if mode=="errors" else 0),"profile errors")
            expect(result["source_requests"]==(32 if mode=="sequential" else 256),"profile requests")
            with (job/"recovered.img").open("rb") as stream:
                for i,(p,n) in enumerate(pairs):
                    stream.seek(p)
                    expected = bytes(n) if mode=="errors" and i%32==0 else raw[p:p+n]
                    expect(stream.read(n)==expected,"profile data")
            sample = result["timing"]
            sample["injected"] = injected
            expect(0<sample["native"]<=sample["read"] and sample["other"]>=0,"timing")
            samples.append(sample)
        # Report one complete observation at the median wall time, preserving sums.
        mid = median(s["wall"] for s in samples)
        chosen = next(s for s in samples if s["wall"]==mid)
        print("PROFILE",mode,"ms",json.dumps({k:round(v*1000,3) for k,v in chosen.items()}),
              "wall runs",[round(s["wall"]*1000,2) for s in samples])


def main():
    expect(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")
           =="github-hosted" and os.environ.get("RUNNER_OS")=="Windows","hosted Windows only")
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()
        vhd = folder/"trial.vhd"
        data = populate(vhd,"NTFS")
        raw = vhd.read_bytes()
        fingerprint = sha(raw)
        raw = raw[:SIZE]
        locations,fragments = oracle(raw,data)
        print("Windows NTFS fragmented files",fragments,"of 8")
        paths,names,targets,offsets = inputs(folder,raw,data,locations)
        before = {p:sha(p.read_bytes()) for p in paths.values()}
        with mounted(vhd):
            root = tk.Tk()
            try:
                exercise(root,folder,vhd,data,paths,names,targets,offsets)
            finally:
                root.destroy()
            profile(folder,vhd,raw)
        expect(sha(vhd.read_bytes())==fingerprint,"VHD changed")
        expect(all(sha(p.read_bytes())==h for p,h in before.items()),"inputs changed")
    expect(not Path(tmp).exists(),"cleanup")
    print("Source and inputs unchanged, VHD detached and temporary directory removed")


if __name__=="__main__":
    main()
