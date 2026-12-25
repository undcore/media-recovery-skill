"""Windows launcher. --self-test uses only a temporary synthetic FAT16 project."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if not getattr(sys,"frozen",False):
    sys.path.insert(0,str(ROOT/".agents/skills/media-recovery/scripts"))
    sys.path.insert(0,str(ROOT/"tests"))
import explorer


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
            for k,v in inputs.items():
                app.paths[k].set(v)
            app.open_button.invoke()
            wait()
            app.add_type()
            if app.selected!={"NOTES.TXT","LATE.TXT","PHOTO.BMP"}:
                raise RuntimeError("selection")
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
