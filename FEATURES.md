# Recovery workflow comparison

This checklist uses published feature descriptions. We ran the [Windows lab](tools/windows_live.py) on synthetic disks. We did not benchmark the other products or test their proprietary formats.

| Operator goal | Reference behavior | Media Recovery P4.2 | Remaining difference |
|---|---|---|---|
| Read data needed by selected files | [R-Studio runtime imaging](https://www.r-studio.com/Unformat_Help/runtime-imaging.html) saves data as it is accessed. | Review files on an offline image, then launch one approved pass for their missing sectors. | No background imaging during browsing. The GUI supports stable flat donor images and pre-attached read-only Windows virtual disks. |
| Get easy data first | [R-Studio multi-pass imaging](https://www.r-studio.com/Unformat_Help/multipass-imaging.html) revisits difficult areas in stages. | Start with small file groups, defer slow groups, then optionally narrow failed reads to a sector. | No automatic sweep of a physical disk. Existing failure and exclusion records remain held. |
| Resume after interruption | [DMDE Copy Sectors](https://dmde.com/manual/copysectors.html) describes continuing from a log in Professional Edition. | Verify the saved patch and source identity, skip successful sectors and recalculate the remaining selection. | The patch uses this project's checkpoint format. No import of proprietary job logs. |
| Change direction | [DMDE reverse copy](https://dmde.com/manual/copysectors.html) starts from the end. | Start with the highest address in the reviewed selection. Change direction between passes. Slow groups can still be deferred. | No manual jump beyond the reviewed selection or write to another raw device. |
| See which files an error affects | [DMDE sector log export](https://dmde.com/manual/copysectors.html) links failed and skipped ranges to damage assessment. | A two-way sector map, private held ranges and per-file reports show known overlaps. | Lost directory metadata can leave sectors unassigned. Review exported ddrescue progress maps with explicit source and image offsets. Synthetic fixtures only. Native DMDE logs are unsupported. |

## What this project combines

- Compare previous extraction reports, saved files, images, sector maps, exclusions and optional trusted hashes before proposing additional reads.
- Keep the original image unchanged. Write new data to a separate sparse patch. Review the combined result offline and extract eligible files to a new folder.
- Distinguish read progress, bytes saved in a checkpoint, map coverage and a verified file. A matching copy can still share a defect.
- Keep detailed evidence local. Only a small set of flags goes into the share summary. No remote service is needed.

## Gaps to track

Physical HDD and USB behavior, controller timeouts, power loss and hardware recovery rates remain unverified. The GUI can summarize saved smartctl JSON. It supplies no live SMART collection, physical bad-sector repair, hardware reset or direct disk overwrite. Signed distribution, more file systems and controller-specific behavior need separate work. [Validation](VALIDATION.md) records what the tests actually exercised.
