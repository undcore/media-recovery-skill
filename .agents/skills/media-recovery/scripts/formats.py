"""Optional format checks. Keep results separate from byte coverage and identity."""
from contextlib import redirect_stderr
import io
from pathlib import Path

from device import MIB, guard
from triage import signature


def inspect(path, kind):
    if kind == "jpeg":
        from PIL import Image
        with Image.open(path, formats=["JPEG"]) as picture:
            picture.load()
            return "decoded"
    if kind == "pdf":
        from pypdf import PdfReader
        with path.open("rb") as stream:
            doc = PdfReader(stream, strict=True)
            if doc.is_encrypted:
                return "locked"
            guard(len(doc.pages) > 0, "no_pages")
            for page in doc.pages:
                content = page.get_contents()
                if content:
                    content.get_data()
            return "structure"
    if kind == "hwp":
        import olefile
        with olefile.OleFileIO(str(path), raise_defects=olefile.DEFECT_INCORRECT) as doc:
            header = doc.openstream("FileHeader").read(256)
            guard(len(header) == 256 and header.startswith(b"HWP Document File"), "header")
            if header[36] & 2:
                return "locked"
            for name in ("DocInfo", "BodyText/Section0"):
                guard(doc.get_size(name) > 0 and doc.openstream(name).read(1), "stream")
            return "structure"
    if kind == "mp4":
        import av
        with path.open("rb") as source, av.open(source, format="mov", options={
                "enable_drefs": "0", "protocol_whitelist": "file"}) as clip:
            track = clip.streams.video[0]
            track.codec_context.options = {"err_detect": "explode"}
            count = 0
            for frame in clip.decode(track):
                guard(not frame.is_corrupt, "bad_frame")
                count += 1
            guard(count and (not track.frames or count == track.frames), "incomplete_video")
            return "video_decoded"
    return "unchecked"


def validate(path, original):
    with path.open("rb") as source:
        head = source.read(65536)
    ext = Path(original).suffix.lower()
    kind = signature(head)
    if head[4:8] == b"ftyp":
        kind = "mp4"
    if kind in ("ole", "ole_hwp_marker") and (ext == ".hwp" or kind == "ole_hwp_marker"):
        kind = "hwp"
    expected = {"jpeg": (".jpg", ".jpeg"), "hwp": (".hwp",), "pdf": (".pdf",),
                "mp4": (".mp4", ".m4v", ".mov")}
    try:
        with redirect_stderr(io.StringIO()):
            check = inspect(path, kind)
    except ImportError:
        check = "dependency_missing"
    except Exception:
        check = "failed"
    return dict(detected=kind, extension_matches=ext in expected[kind] if kind in expected else None,
                check=check)


def carve(image, out, start, length, verify):
    """Bounded contiguous candidates only. Never join signatures across a gap."""
    guard(0 < length <= 64*MIB, "carve_limit")
    rows = []
    for pos, n, ok in image.split(start, length):
        if not ok:
            continue
        data = image.read(pos, n)
        for begin, end, suffix in ((b"\xff\xd8\xff", b"\xff\xd9", ".jpg"),
                                   (b"%PDF-", b"%%EOF", ".pdf")):
            cursor = 0
            while (left := data.find(begin, cursor)) >= 0:
                right = data.find(end, left+len(begin))
                if right < 0:
                    break
                cursor = right+len(end)
                guard(len(rows) < 256, "candidate_limit")
                dest = out / f"carved-{len(rows):04d}.candidate"
                with dest.open("xb") as stream:
                    stream.write(data[left:cursor])
                row = dict(output=dest.name, offset=pos+left, size=cursor-left, status="candidate")
                if verify:
                    row["format"] = validate(dest, "unknown"+suffix)
                rows.append(row)
    return rows
