"""GUI acceptance test on hosted Windows. Never accepts a drive or an input path."""
from collections import Counter
from contextlib import ExitStack
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import time
import tkinter as tk
from unittest.mock import patch

from windows_files import formatted, SIZE
from windows_lab import mounted, expect
from windows_history import logs, sha, put
from windows import execute, range_groups
from win_disk import WindowsDisk
import history
import files
from explorer import Explorer, PAGE

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT/".agents/skills/media-recovery/scripts"


def create(folder, fs):
    rng = random.Random(400)
    vhd = folder/"fixture.vhd"
    names = [f"작업 {i//100}/자료/item{i%100:03}.bin" for i in range(320)]
    truth = {n:rng.randbytes(16384+i) for i,n in enumerate(names)}
    with formatted(vhd,fs) as drive:
        for name,data in truth.items():
            file = drive/name
            file.parent.mkdir(exist_ok=True,parents=True)
            file.write_bytes(data)
    original = sha(vhd.read_bytes())
    image = bytearray(vhd.read_bytes()[:SIZE])
    base = folder/"original.img"
    base.write_bytes(image)
    prior = folder/"numbered"
    files.recover(base,prior,complete=True,targets=names[:10])
    offsets = [image.index(truth[n])+4096 for n in names[:100]]
    expect(all(p%512==0 for p in offsets),"layout")
    saved = folder/"previous copies"
    for i in range(10,30):
        file = saved/names[i]
        file.parent.mkdir(exist_ok=True,parents=True)
        file.write_bytes(truth[names[i]] if i<20 else bytes(len(truth[names[i]])))
    cursor, intervals = 0,[]
    for p,i in sorted((p,i) for i,p in enumerate(offsets) if not 30<=i<50):
        intervals.extend([[cursor,p,"+"],[p,p+4096,"-" if 55<=i<60 else "?"]])
        image[p:p+4096] = bytes(4096)
        cursor = p+4096
    intervals.append([cursor,SIZE,"+"])
    base.write_bytes(image)
    stats = dict(rescued_bytes=SIZE-80*4096,untested_bytes=75*4096,bad_bytes=5*4096,skipped_bytes=0)
    table = put(folder/"old.json",dict(disk_size=SIZE,stats=stats,intervals=intervals))
    hashes = put(folder/"hashes.json",{n:sha(truth[n]) for n in names[:10]})
    exclude = put(folder/"skip.json",dict(unit="bytes",bad_intervals=[[a,a+4096] for a in offsets[50:55]]))
    extractlog,copylog = logs(folder,stats["rescued_bytes"],offsets)
    paths = dict(image=base,table=table,copies=saved,prior=prior,exclude=exclude,hashes=hashes,
                 extraction_log=extractlog,copy_log=copylog)
    # Produce a genuine Windows patch outside the explorer. The GUI sees detached copies only.
    job = folder/"additional"
    with mounted(vhd):
        disk = WindowsDisk(job,vhd=vhd)
        wanted = range_groups([[[a,4096]] for a in offsets[60:72]],SIZE,512)
        result = execute(disk,disk.token,True,wanted=wanted,adaptive=True)
        expect(result["new_source_bytes"]==12*4096,"patch")
    expect(sha(vhd.read_bytes())==original,"VHD changed")
    return names,paths,job


def wait(app):
    end = time.monotonic()+100
    while app.busy:
        app.root.update()
        expect(time.monotonic()<end,"window timeout")
        time.sleep(.01)
    app.root.update()


def exercise(root, folder, fs, names, paths, job):
    failures = []
    root.report_callback_exception = lambda *args:failures.append(args[0].__name__)
    app = Explorer(root)
    for k,path in paths.items():
        app.paths[k].set(str(path))
    root.update()
    app.open_button.invoke()
    wait(app)
    expect(app.current and app.current.summary["filesystem"].lower()==fs.lower(),"catalog")
    expect(set(names)<=app.rows.keys() and len(app.display)==PAGE,"pagination")
    app.turn(1)
    expect(app.page==1 and app.display,"next page")
    app.query.set("ITEM000")
    app.refresh()
    expect(len(app.matches)==4,"duplicate leaf names")
    node = next(i for i,v in app.nodes.items() if v=="작업 0")
    app.folders.selection_set(node)
    root.update()
    expect(app.matches==[names[0]],"folder filter")
    iid = next(iter(app.display))
    x,y,w,h = app.table.bbox(iid,"pick")
    for event in ("<ButtonPress-1>","<ButtonRelease-1>"):
        app.table.event_generate(event,x=x+w//2,y=y+h//2)
    root.update()
    expect(app.selected=={names[0]},"checkbox")
    app.query.set("")
    app.add_button.invoke()
    expect(app.selected==set(names[:100]),"selected folder")
    app.mask.set(True)
    app.redact()
    expect(all("item" not in str(app.table.item(i,"values")) for i in app.display),"privacy")
    app.inspect_button.invoke()
    wait(app)
    expect(app.preview is not None,"preview")
    s = app.preview.report["summary"]
    expect(s["statuses"]==dict(saved_verified=10,unverified_copy=10,pending=50,
                                held=10,map_covered=20),"classification")
    expect(s["sweep_bytes"]==204800 and s["held_bytes"]==40960,"preview totals")
    app.mode.set("보류")
    expect(len(app.matches)==10,"hold filter")
    app.mode.set("확인 필요")
    expect(len(app.matches)==20,"copy conflicts and unresolved copies")
    app.mode.set("추가 읽기")
    expect(len(app.matches)==50,"read filter")
    out = folder/"saved project"
    app.save(out)
    wait(app)
    expect((out/"project.json").exists(),"snapshot")
    share = json.loads((out/"share.json").read_text())
    expect(len(share)==4 and all(type(v) is bool for v in share.values()),"share privacy")
    # Compare the independent GUI session to the public CLI for the same selection.
    command = [sys.executable,"-B",str(SCRIPTS/"history.py"),str(paths["image"]),str(folder/"cli"),
               "--map",str(paths["table"]),"--select",str(out/"wanted.json")]
    for k,v in paths.items():
        if k not in ("table","image"):
            command.extend(["--"+k.replace("_","-"),str(v)])
    result = subprocess.run(command,capture_output=True,timeout=100)
    expect(result.returncode==1 and json.loads(result.stdout)==s,"CLI totals")
    for name in ("report.json","share.json","resume.json"):
        expect(json.loads((folder/"cli"/name).read_text())==json.loads((out/name).read_text()),
               "CLI comparison")
    app.change(set())
    expect(app.preview is None,"stale selection")
    app.back()
    app.read_project(str(out/"project.json"))
    wait(app)
    app.paths["patch"].set(str(job))
    app.open_button.invoke()
    wait(app)
    expect(app.open_button.winfo_exists(),"pair confirmation bypassed")
    app.paired.set(True)
    app.open_button.invoke()
    wait(app)
    expect(app.selected==set(names[:100]),"selection lost")
    app.inspect_button.invoke()
    wait(app)
    after = app.preview.report["summary"]
    expect(after["sweep_bytes"]==38*4096 and after["statuses"]["map_covered"]==32
           and after["held_bytes"]==40960,"patch not applied")
    expect(app.current.change_since(app.baseline,app.preview)==-49152,"wrong project delta")
    with patch("explorer.messagebox.showinfo") as detail:
        app.details_button.invoke()
        expect("복제 로그" in detail.call_args.args[1],"missing warning")
    expect(not failures,"Tk event failure")
    print(fs,"320 names, 100 selected, 50 reads, 10 held, GUI = CLI, patch 204800 -> 155648 bytes")


def run(folder,fs):
    names,paths,job = create(folder,fs)
    originals = {p:sha(p.read_bytes()) for p in folder.rglob("*") if p.is_file()}
    with ExitStack() as stack:
        root = tk.Tk()
        stack.callback(root.destroy)
        # Any attempt to enter the acquisition engine from the GUI fails this test.
        blocked = stack.enter_context(patch.object(WindowsDisk,"__init__",side_effect=AssertionError))
        exercise(root,folder,fs,names,paths,job)
        blocked.assert_not_called()
    expect(all(sha(p.read_bytes())==h for p,h in originals.items()),"input changed")


if __name__=="__main__":
    expect(os.environ.get("GITHUB_ACTIONS")=="true" and
           os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted" and
           os.environ.get("RUNNER_OS")=="Windows","hosted Windows only")
    for fs in ("NTFS","FAT32","exFAT"):
        with tempfile.TemporaryDirectory() as tmp:
            run(Path(tmp).resolve(),fs)
        expect(not Path(tmp).exists(),"cleanup")
        print(fs,"inputs unchanged, VHD detached, trial directory removed")
