"""Review and run one selected pass on explicitly supplied, stable flat copies."""
import argparse
import json
from pathlib import Path
import signal
from threading import Event
import sys

from device import Stop, guard
from guided import matches
from live import recover
from meter import Meter
from project import Project, local
from rescue import digest, encode, identity
from triage import check

CATEGORIES = {"photos":"사진","documents":"문서","photos-documents":"사진과 문서","video":"영상"}


def action(args):
    paths = dict(image=args.image,table=args.table)
    for k in ("copies","hashes","exclude","patch","prior"):
        if getattr(args,k):
            paths[k] = getattr(args,k)
    p = Project(paths,args.unit,args.offset,paired=bool(args.patch))
    names = matches(p.rows,CATEGORIES[args.category])
    names = [n for n in names if p.rows[n]["status"]!="ambiguous"]
    guard(names,"invalid_selection")
    preview = p.preview(names,args.defer_held)
    targets = dict(selected=len(names),**preview.report["summary"])
    if args.donor:
        source = local(args.donor)
        guard(source.suffix.lower() in (".img",".raw",".dd"),"flat_source_required")
        check(source)
        with source.open("rb") as f:
            fingerprint = identity(f,source=True)
        guard(args.patch or args.job,"new_job_required")
        job = str(local(args.patch or args.job))
        guard(not (args.patch and args.job),"wrong_patch")
        binding = [p.original,p.base_id,preview.names,preview.plan,preview.report,
                   fingerprint,job,args.category,args.engine,args.seconds,args.export,args.defer_held]
        token = digest(encode(binding))[:20]
        targets["confirm"] = token
    if args.action=="review":
        return targets
    if args.action=="export":
        guard(args.export and not args.donor,"offline_export_required")
        return p.export(args.export,preview)
    guard(args.donor and args.confirm==token,"review_required")
    stop = Event()
    signal.signal(signal.SIGINT,lambda *_:stop.set())
    p,preview,result = recover(p,preview,args.donor,job,args.seconds,True,stop,Meter(),
                               profile=CATEGORIES[args.category],engine=args.engine)
    result["review"] = preview.report["summary"]
    if args.export and result["status"] in {"finished","partial"}:
        result["export"] = p.export(args.export,preview)
    return result


def main():
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("action",choices=["review","run","export"])
    a.add_argument("image")
    a.add_argument("table")
    for k in ("donor","job","patch","copies","prior","hashes","exclude","confirm","export"):
        a.add_argument("--"+k)
    a.add_argument("--category",choices=CATEGORIES,default="photos-documents")
    a.add_argument("--seconds",type=int,default=60)
    a.add_argument("--unit",type=int,choices=(512,4096),default=512)
    a.add_argument("--offset",type=int)
    a.add_argument("--engine",choices=("auto","gnu"),default="auto")
    a.add_argument("--defer-held",action="store_true")
    args = a.parse_args()
    try:
        result = action(args)
        print(json.dumps(result))
        if args.action=="review":
            return 0
        summary = result.get("export",result.get("review",result))
        statuses = set(summary["statuses"])
        return 0 if statuses<= {"image_verified","unrecorded_verified","saved_verified"} else 1
    except Exception as exc:
        print(json.dumps({"stopped":str(exc) if isinstance(exc,Stop) else "invalid_or_unavailable"}))
        return 2


if __name__=="__main__":
    sys.exit(main())
