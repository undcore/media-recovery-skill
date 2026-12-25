"""Read-only checks of explicitly selected local copies. No device or network discovery."""
from collections import Counter
import json
import os
from pathlib import Path
import stat

import copy_checks
from device import guard
from files import new_output
import formats
from project import local
from rescue import identity
from triage import check


def one(path):
    info = check(path)
    if not info.st_size:
        return "empty"
    with path.open("rb") as stream:
        before = identity(stream,source=True)
        verdict = copy_checks.embedded(stream,info.st_size)
    if verdict=="unchecked":
        verdict = formats.validate(path,path.name)["check"]
    check(path)
    with path.open("rb") as stream:
        guard(before==identity(stream,source=True),"changed_file")
    if verdict in copy_checks.STRONG or verdict=="failed":
        return "suspect"
    if verdict in {"decoded","structure","video_decoded","png_crc_ok","zip_crc_ok"}:
        return "passed"
    return "unknown"


def audit(folder,destination):
    root,out = local(str(folder)),local(str(destination))
    device_id = check(root,directory=True).st_dev
    guard(out!=root and root not in out.parents,"inside_input")
    guard(not out.exists(),"existing_output")
    new_output(out)
    counts = Counter()
    stack = [root]
    with (out/"private.jsonl").open("x",encoding="utf-8") as report:
        def record(path,status):
            counts[status]+=1
            report.write(json.dumps(dict(path=str(path.relative_to(root)),status=status))+"\n")
        while stack:
            directory = stack.pop()
            try:
                check(directory,directory=True)
                with os.scandir(directory) as entries:
                    for entry in entries:
                        path = Path(entry.path)
                        try:
                            info = path.lstat()
                            if (stat.S_ISLNK(info.st_mode) or getattr(info,"st_file_attributes",0)
                                    & stat.FILE_ATTRIBUTE_REPARSE_POINT or info.st_dev!=device_id):
                                status = "skipped"
                            elif stat.S_ISDIR(info.st_mode):
                                stack.append(path)
                                continue
                            elif stat.S_ISREG(info.st_mode):
                                status = one(path)
                            else:
                                status = "skipped"
                        except Exception:
                            status = "unavailable"
                        record(path,status)
            except (OSError,ValueError):
                record(directory,"unavailable")
    with (out/"summary.json").open("x",encoding="ascii") as f:
        json.dump(counts,f)
    return counts
