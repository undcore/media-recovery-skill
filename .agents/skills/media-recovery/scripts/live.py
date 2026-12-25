"""Explicit one-pass selection from a read-only mounted Windows virtual disk."""
from time import perf_counter

from device import guard
from history import validated_ranges
from meter import Meter
from guided import ImageReader, prioritize
from project import Project, local, stamp
from win_disk import WindowsDisk
from windows import execute


def phase(preview):
    guard(preview and preview.plan,"no_matching_work")
    refine = not preview.plan["plan"]["sweep"]
    return refine,preview.report["summary"]["refine_bytes" if refine else "sweep_bytes"]


def recover(project, preview, vhd, destination, seconds, confirmed, pause, meter: Meter, reverse=False,
            profile=None, engine="auto"):
    """No discovery, auto-reconnect, automatic refinement or whole-disk fallback."""
    guard(confirmed,"review_required")
    guard(type(seconds) is int and 1<=seconds<=86400,"invalid_budget")
    refine,total = phase(preview)
    source,job = local(vhd),local(destination)
    virtual = source.suffix.lower() in {".vhd",".vhdx"}
    guard(virtual or source.suffix.lower() in {".img",".raw",".dd"},"vhd_path_required")
    guard(engine in ("auto","gnu") and not (virtual and engine=="gnu"),"gnu_required")
    guard(not (reverse and profile),"conflicting_order")
    resume = "patch" in project.paths
    if resume:
        guard(project.bound,"unbound_patch")
        guard(job==project.paths["patch"],"wrong_patch")
    else:
        guard(not any(p==job or p in job.parents for p in project.paths.values()),"inside_input")
        guard(not job.exists(),"existing_output")
    guard(source!=project.paths["image"],"same_image")
    guard(source!=job and job not in source.parents and source not in project.paths.values(),
          "inside_input")
    started = perf_counter()
    guard(project.preview(preview.names,preview.complete_only)==preview,"stale_review")
    stable = {k:p for k,p in project.paths.items() if k!="patch"}
    original = stamp(stable)
    guard(not pause.is_set(),"cancelled")
    disk = (WindowsDisk(job,vhd=source) if virtual else
            ImageReader(job,source,project,engine=="gnu"))
    wanted = validated_ranges(preview.plan,disk,resume,refine)
    prioritize(wanted,preview,refine,profile)
    guard(wanted.prefix[-1]==total,"stale_review")
    project.fresh()
    guard(not pause.is_set(),"cancelled")
    result = execute(disk,disk.token,confirmed,wanted=wanted,seconds=seconds,resume=resume,
                     refine=refine,adaptive=True,stopped=pause.is_set,meter=meter,
                     base_id=project.base_id,expected_map=preview.plan["plan"]["patch"],reverse=reverse)
    result["engine"] = "vhd" if virtual else "gnu" if engine=="gnu" else "flat"
    result["setup"] = perf_counter()-started-result["timing"]["wall"]
    refresh = perf_counter()
    guard(original==stamp(stable),"changed_project")
    inputs = {k:str(p) for k,p in stable.items()}
    updated = Project(dict(inputs,patch=str(job)),project.unit,project.offset,paired=True)
    review = updated.preview(preview.names,preview.complete_only)
    guard(original==stamp(stable),"changed_project")
    result["refresh"] = perf_counter()-refresh
    result["phase"] = "refine" if refine else "sweep"
    # Whole disk coverage can remain partial after every requested byte was saved.
    result["pass_complete"] = result["selected_pending"]==0
    return updated,review,result
