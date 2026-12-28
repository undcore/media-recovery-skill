"""Windows launcher. --self-test uses only a temporary synthetic FAT16 project."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if not getattr(sys,"frozen",False):
    sys.path.insert(0,str(ROOT/".agents/skills/media-recovery/scripts"))
    sys.path.insert(0,str(ROOT/"tests"))
import explorer


def offline_smoke(app, wait, folder):
    import json
    import tkinter as tk
    from unittest.mock import patch
    from triage import read_map

    smart = folder/"smart.json"
    smart.write_text(json.dumps({"json_format_version": [1, 0],
        "device": {"protocol": "NVMe", "name": "private-example"},
        "serial_number": "private-serial", "smart_status": {"passed": False},
        "nvme_smart_health_information_log": {"critical_warning": 1, "media_errors": 2}}),
        encoding="utf-8")
    image, external = folder/"bridge.img", folder/"external.map"
    image.write_bytes(bytes(2048))
    external.write_text("# Mapfile. Created by GNU ddrescue\n0 ? 1\n0 512 +\n1024 512 -\n",
                        encoding="ascii")
    app.offline_button.invoke()
    offline = app.offline
    with patch("tkinter.filedialog.askopenfilename", return_value=str(smart)):
        offline.smart_button.invoke()
        wait()
    rendered = offline.smart_result.get("1.0", "end")
    if not offline.smart_report or offline.smart_report["status"] != "critical" or \
            "NVMe" not in rendered or "private-" in rendered:
        raise RuntimeError("offline SMART review")
    with patch("tkinter.filedialog.askopenfilename", side_effect=[str(image), str(external)]):
        offline.choose_input("image", "이미지", tk.StringVar())
        offline.choose_input("source_map", "진행표", tk.StringVar())
    offline.review_button.invoke()
    wait()
    if not offline.review or (offline.review.covered_bytes, offline.review.bad_bytes,
            offline.review.unknown_bytes) != (512, 512, 1024):
        raise RuntimeError("offline progress review")
    imported = folder/"imported.map"
    for approved in (False, True):
        with patch("tkinter.messagebox.askyesno", return_value=approved), \
                patch("tkinter.filedialog.asksaveasfilename", return_value=str(imported)):
            offline.save_button.invoke()
            wait()
        if imported.exists() != approved:
            raise RuntimeError("offline progress save consent")
    mapping = read_map(imported)
    if mapping["mapped_bytes"] != 2048 or mapping["states_bytes"]["finished"] != 512:
        raise RuntimeError("offline progress format")
    offline.source_offset.set("512")
    if offline.review or not offline.save_button.instate(["disabled"]):
        raise RuntimeError("stale offline progress review")
    merge_smoke(offline, wait, folder)
    offline.close()


def merge_smoke(offline, wait, folder):
    import hashlib
    import json
    from unittest.mock import patch

    tab = next(tab for tab in offline.tabs.tabs() if offline.tabs.tab(tab, "text") == "사본 통합")
    offline.tabs.select(tab)
    name = "private-merge-example.txt"
    copies = [folder/"merge-a", folder/"merge-b"]
    hashes = folder/"trusted.json"
    out = folder/"merged"
    payload = b"synthetic copy union"
    midpoint = len(payload)//2
    first_piece = copies[0]/"00000000.partial"
    for copy, offset, piece in zip(copies, (0, midpoint), (payload[:midpoint], payload[midpoint:])):
        copy.mkdir()
        (copy/first_piece.name).write_bytes(piece)
        record = {"name": name, "size": len(payload), "status": "incomplete",
                  "missing_bytes": len(payload)-len(piece), "output": first_piece.name,
                  "logical_pieces": [[offset, len(piece)]], "sha256": hashlib.sha256(piece).hexdigest()}
        (copy/"index.json").write_text(json.dumps({"files": [record]}), encoding="utf-8")
    hashes.write_text(json.dumps({name: hashlib.sha256(payload).hexdigest()}), encoding="utf-8")

    with patch("tkinter.filedialog.askdirectory", side_effect=list(map(str, copies))):
        offline.merge_add_button.invoke()
        offline.merge_add_button.invoke()
    offline.merge_review_button.invoke()
    wait()
    rendered = offline.merge_result.get("1.0", "end")
    if name in rendered or "원본 해시 검증 미완료  1개" not in rendered or \
            not offline.merge_save_button.instate(["disabled"]):
        raise RuntimeError("offline merge hashless review")

    with patch("tkinter.filedialog.askopenfilename", return_value=str(hashes)):
        offline.merge_hash_button.invoke()
    if offline.merge_review is not None or not offline.merge_save_button.instate(["disabled"]):
        raise RuntimeError("offline merge changed inputs")
    offline.merge_review_button.invoke()
    wait()
    rendered = offline.merge_result.get("1.0", "end")
    if name in rendered or "통합 검증 완료  1개" not in rendered or \
            offline.merge_save_button.instate(["disabled"]):
        raise RuntimeError("offline merge review")

    def export(approved):
        with patch("tkinter.messagebox.askyesno", return_value=approved), \
                patch("tkinter.filedialog.asksaveasfilename", return_value=str(out)):
            offline.merge_save_button.invoke()
            wait()

    export(False)
    if out.exists():
        raise RuntimeError("offline merge save consent")
    first_piece.write_bytes(b"x" * midpoint)
    export(True)
    if out.exists() or not offline.merge_save_button.instate(["disabled"]):
        raise RuntimeError("offline merge stale review")

    first_piece.write_bytes(payload[:midpoint])
    offline.merge_review_button.invoke()
    wait()
    export(True)
    files = list(out.glob("*.bin"))
    if len(files) != 1 or not files[0].stem.isdecimal() or files[0].read_bytes() != payload or \
            not (out/"index.json").is_file():
        raise RuntimeError("offline merge verified export")


def smoke():
    import tempfile
    import time
    import json
    import tkinter as tk
    from test_guided import fixture
    from project import Project
    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()
        inputs,src,data = fixture(folder)
        from folder_check import audit
        from PIL import Image
        from pypdf import PdfWriter
        import olefile
        photos = folder/"photos"
        photos.mkdir()
        Image.new("RGB",(16,16),"red").save(photos/"example.jpg")
        pdf = PdfWriter()
        pdf.add_blank_page(width=72,height=72)
        with (photos/"example.pdf").open("wb") as dest:
            pdf.write(dest)
        if dict(audit(photos,folder/"audit"))!={"passed":2}:
            raise RuntimeError("bundled format readers")
        root = tk.Tk()
        root.withdraw()
        root.report_callback_exception = lambda *args:failures.append("tk")
        try:
            app = explorer.Explorer(root)
            app.direct()
            if app.imaging.review or not app.imaging.go.instate(["disabled"]):
                raise RuntimeError("unguarded imaging")
            app.imaging.close()
            def wait():
                end = time.monotonic()+30
                while app.busy and time.monotonic()<end and not failures:
                    root.update()
                    time.sleep(.01)
                if failures or app.busy:
                    raise RuntimeError("GUI timeout")
            offline_smoke(app, wait, folder)
            for k,v in inputs.items():
                app.paths[k].set(v)
            app.open_button.invoke()
            wait()
            app.add_type()
            if app.selected!={"NOTES.TXT","LATE.TXT","PHOTO.BMP"}:
                raise RuntimeError("selection")
            app.inspect_button.invoke()
            wait()
            from unittest.mock import patch
            pack = folder/"pieces"
            with patch("tkinter.filedialog.asksaveasfilename",return_value=str(pack)):
                app.pieces_button.invoke()
                wait()
            rows = json.loads((pack/"index.json").read_bytes())["files"]
            if len(rows)!=3 or any(r["status"]!="incomplete" for r in rows):
                raise RuntimeError("P2 extraction")
            app.budget_button.invoke()
            planner = app.budget_window
            def calculate(kib):
                planner.budget.set(str(kib))
                planner.calculate_button.invoke()
                end = time.monotonic()+20
                while planner.running and not failures and time.monotonic()<end:
                    root.update()
                    time.sleep(.01)
                if not planner.result or failures:
                    raise RuntimeError("budget review")
                return planner.result
            if calculate(0)["reason"]!="no_fit":
                raise RuntimeError("zero budget")
            idx = app.preview.names.index("PHOTO.BMP")
            planner.table.selection_set(str(idx))
            root.update()
            planner.importance.set("20")
            planner.weight_button.invoke()
            if set(calculate(13)["names"])!={"PHOTO.BMP","NOTES.TXT"}:
                raise RuntimeError("budget weight")
            planner.apply_button.invoke()
            if app.preview or not app.live_button.instate(["disabled"]) or len(app.selected)!=2:
                raise RuntimeError("new approval required")
            app.add_type()
            app.inspect_button.invoke()
            wait()
            app.live_button.invoke()
            w = app.live
            w.source.set(str(src))
            w.job.set(str(folder/"patch"))
            w.priority.set("사진")
            w.approved.set(True)
            w.start_button.invoke()
            wait()
            if not w.result or not w.result["pass_complete"]:
                raise RuntimeError("copy")
            w.close()
            out = folder/"export"
            app.export(str(out))
            wait()
            rows = json.loads((out/"report.json").read_bytes())["files"]
            if len(rows)!=3 or not all(r["status"]=="image_verified" and
                      (out/r["output"]).read_bytes()==data[r["name"]] for r in rows):
                raise RuntimeError("export")
        finally:
            root.destroy()
    if folder.exists():
        raise RuntimeError("cleanup")


if __name__=="__main__":
    if sys.argv[1:]==["--self-test"]:
        try:
            smoke()
        except Exception:
            if getattr(sys,"frozen",False):
                sys.exit(2)
            raise
    else:
        explorer.main()
