# Media Recovery

[![Offline triage tests](https://github.com/undcore/media-recovery-skill/actions/workflows/test.yml/badge.svg)](https://github.com/undcore/media-recovery-skill/actions/workflows/test.yml)

An AI agent skill for recovering data from hard drives and USB flash drives with bad sectors or intermittent read errors. The goal is to preserve readable data and verify the files that matter most.

## When to use this project

[Five reasons to skip it](NEED.md) · [Windows test data](VALIDATION.md) · [Hardware symptoms](HARDWARE.md)

For a straightforward clone, GNU ddrescue remains a good baseline. This project's strongest candidate use is deciding which files still lack data across an image, a map and earlier copies. The GUI and command line work without an AI model.

## Guided recovery · Windows app and agent workflow

Choose the entry point that matches your evidence. The GUI never enumerates physical disks.

| What you have | Action |
|---|---|
| A stable, identified, already offline and read-only SATA or USB disk | Read [hardware stop conditions](HARDWARE.md) first. **HDD · USB 원본 복제** opens an experimental Windows x64 whole-disk imager. No prior image needed. |
| Only an old recovery folder | Choose **기존 복구 폴더 검사** on the start screen. Use a stable local copy and a new private output folder outside it. Read summary.json and private.jsonl. A structure or decoding check cannot establish original identity. |
| A raw image and its map | Open the project. Choose **사진과 문서**, **사진**, **문서** or **영상** and **유형 추가**. This adds extension matches in the current search to your selection. Review it with **선택 대조**. Extract eligible files immediately with **파일 추출**. |
| Missing sectors and a second complete flat image | Choose **선택 복구**. Supply an IMG, RAW or DD donor from the same source and snapshot. Never use a partial or zero-filled donor. Confirm the pair and specify a new private patch location. |
| A read-only Windows VHD | Use the same dialog with the attached VHD. No mounting or physical disk selection is performed. |

### First image on Windows x64 (experimental)

Stop for mechanical noise, impact or liquid damage, abnormal heat, incorrect capacity or repeated disconnects. Seek professional recovery for irreplaceable data. Windows permissions must allow raw reads. The app cannot configure write protection or take a disk offline. Many USB sticks cannot meet these conditions. Never bypass a refusal.

1. In **HDD · USB 원본 복제**, enter a known Windows disk number and a new private folder on a separate healthy local NTFS disk. Reserve full capacity plus 64 MiB. Confirm absence of warning signs before **안전 점검**. No automatic elevation.
2. Compare model, capacity, source and destination numbers independently. Approve only the current pass and enter its confirmation code. The code confirms review, not device identity. A bridge can report ambiguous identifiers.
3. **복제 시작** runs a sequential sweep. **일시정지** and the time budget apply between requests. A stalled driver can block longer. Connection and resume verification are outside the budget. Keep recovered.img and progress.map together. After reassessment use **중단 지점 재개** for pending blocks or **보류 구간 정밀 읽기** for an optional split pass. Never retry a deteriorating source.
4. **저장한 이미지에서 파일 찾기** transfers both paths to the offline explorer. Check volume offset before extraction. Coverage alone cannot prove file integrity. No physical drive was used for acceptance testing.

### Selected files

A priority category goes first, followed by other selected files. Short requests come first within each category. Previously successful regions are skipped. Slow groups may be delayed. The lower strip shows maximum elapsed request time per tile in the current pass. This includes software overhead and is independent of coverage. Reverse order and category priority are mutually exclusive. Check the final status and file hashes after every pass.

### Agent operation

Use [mission.py](.agents/skills/media-recovery/scripts/mission.py) with absolute paths. The example is for a synthetic Linux workspace using GNU ddrescue. For the default flat reader omit the engine flag. Review inspects local project data and donor metadata. Run requires the same arguments plus the private token returned by review.

~~~sh
python -B .agents/skills/media-recovery/scripts/mission.py review /lab/base.img /lab/source.map --donor /lab/complete.img --job /lab/new-patch --engine gnu --category photos-documents --defer-held --hashes /lab/hashes.json --export /lab/export
~~~

Replace review with run and append the confirmation argument only after checking the pair and budget. Press Ctrl+C to request a checkpoint between reads. To resume, replace the job option with the patch option, repeat review and obtain a fresh token. For an offline export use the export action with the image, table, optional patch and a new export path. A nonzero run or export status can indicate unverified files. Check the summary. Keep every token and report private.

Linux can use /usr/bin/ddrescue for bounded regular-file requests. The adapter uses an inherited read-only descriptor, a fresh private staging directory, a sector-sized GNU cluster and independent coverage checks. A range with any missing bytes stays pending for subdivision. The application owns checkpoints and patch integration. Spawning a process for each request costs time. Windows uses the native readers. The EXE does not include GNU ddrescue.

### Build a standalone Windows app

Build from the repository root in a disposable Windows Python environment. The CI job builds and tests the same launcher. The self-test uses only a synthetic temporary FAT16 project and generated JPEG and PDF documents. Keep optional decoders isolated from untrusted documents.

~~~powershell
python -m pip install --only-binary=:all: pyinstaller==6.22.3 Pillow pypdf olefile
python -B -m PyInstaller --onefile --windowed --noupx --name MediaRecovery --paths .agents/skills/media-recovery/scripts --paths tools --paths tests tools/windows_bundle.py
~~~

The new executable is under dist. Its --self-test option returns exit code zero when verification succeeds. [Validation and limits](VALIDATION.md) include the QEMU USB and copy-loop trials.

## P4.2.1 · Resume checks and GNU ddrescue domains

- A paused refinement keeps its split boundaries. New GUI patches bind to the base file metadata, geometry and map digest. Reopening a changed base stops the project. Old patches remain available for offline review, with no GUI extension of unbound checkpoints. The identity check does not hash the entire base image. Keep stable copies and use trusted file hashes when possible.
- Files covered by a map without a trusted hash remain unverified. The share report requests review for these files. Silent changes can still be exported. A completed read pass alone says nothing about file integrity.
- **보류 구간 있는 파일 전체 미루기** or `history.py --complete-only` defers a whole file when any gap is held. Use it to prioritize potentially completable files. Leave it off when partial data matters. Neither mode guarantees a complete file.
- Saving a reviewed project with pending work produces a private `domain-sweep.map` or `domain-refine.map` for the next phase. In [GNU ddrescue](https://manpages.debian.org/trixie/gddrescue/ddrescue.1.en.html) use it only as the `-m` domain with matching geometry and independent new output and progress paths. Plus signs mark requested bytes. Never substitute this file for a progress map. GNU output is separate from the Windows patch format. Our small synthetic test used one-sector requests (`-c1`), zero input and output offsets and a blank destination sized to the source. Defaults gave a different result on that fixture. This test setting is not a recommendation for physical drives.
- The [failure log](LESSONS.md) records counterexamples and regression checks. Run the independent reference on a disposable Linux runner with GNU ddrescue and mtools installed using `python3 -B tools/recovery_lab.py --gnu`. The lab creates only synthetic files.

**P4.2 runs selected recovery from a read-only Windows virtual disk.** Review missing ranges, watch each pass, pause, reopen the project and extract eligible files. Device readers remain experimental. All device tests use synthetic media.

## When a drive starts failing

- If an HDD makes new grinding or scraping sounds, stop using it. For irreplaceable data, consider professional recovery before further attempts. See [Seagate’s guidance on drive noises](https://www.seagate.com/support/kb/identifying-hard-drive-sounds-and-determining-what-they-mean/).
- If a USB drive repeatedly disconnects or reports changing capacity, pause further reads. Preserve any existing image and its matching map. Do not format the drive or run a filesystem repair on the source.
- If you already have a recovery map or a copy of the recovered files, work from those offline copies. The examples below require no access to the original device.

## P4.2 · Run a reviewed selection

Open [explorer.cmd](explorer.cmd) with Python 3.10+ and Tk. Browsing and extracting available files work offline. For the VHD option, the GUI requires 64-bit Windows, an already attached **read-only VHD or VHDX** corresponding to the offline image, permission to read it, and a separate writable NTFS destination. Only fixed VHDs were tested. The selected-file dialog cannot attach images or use a physical source.

1. Open the [raw image and map](#p40--open-a-recovery-project). Check files in the explorer or choose **이 파일 선택** on the map. Run **선택 대조** and review the proposed and held ranges. If no new read is proposed, you can still use **파일 추출** for eligible files.
2. Choose **선택 복구** in the explorer or the map. Verify that the virtual disk belongs to the same source and point in time. Matching geometry cannot establish this on the first pass. Choose a new private patch folder outside the inputs. Confirm the pair and start. The default favors small groups. **뒤쪽부터 읽기** starts at high addresses instead.
3. The bar measures bytes processed in this pass, including failed requests that were set aside. The strip compresses only selected ranges in address order. Green means written, orange deferred and red failed. Check the saved byte count separately. Rate and ETA use this pass and may vary sharply on errors.
4. **일시정지** requests a checkpoint after the current request returns. The default 60-second copy budget also applies between requests. Setup, validation and final synchronization can take longer. Wait for confirmation. Save a new project snapshot after pausing if you want to reopen the selection later.
5. To continue, verify the patch pair again when reopening the project, review the selection, reselect the source and confirm **재개**. The program checks the source identity, patch file, saved checksums and current plan. A separate **정밀 읽기** pass can subdivide first-pass errors. It never retries held ranges or reconnects automatically.
6. **파일 추출** writes numbered files and a private `report.json` to a new directory. Check conflicts and hashes there. Saved copies that already match are not duplicated. Keep the patch, base image and map together for future review.

See the [feature comparison](FEATURES.md), [Windows GUI and timing test](tools/windows_live.py), [results](VALIDATION.md) and [Korean instructions](.agents/skills/media-recovery/references/analysis.md#p42).

## P4.1 · Find files affected by read failures

Start [explorer.cmd](explorer.cmd) with Python 3.10+ and Tk available. Open the image and map as described below. No new device scan is needed.

| Action | What to look for |
|---|---|
| Double-click a file or use **디스크 지도** | Dark outlines mark the file's physical runs. The right pane lists image-relative sector numbers, physical lengths and logical offsets. Double-click a run to inspect it. |
| Click a tile or enter a decimal LBA | The left pane lists paths overlapping the selected range. The byte counts apply only to that range. Select **실패 포함** for recorded failures or **미확보 포함** for all missing data. |
| Use **다음 실패** or zoom | Red marks at least one recorded failure. Orange marks unfinished work, gray unknown coverage, blue new patch data and green existing coverage. Check the exact byte counts below the grid when a tile contains mixed states. |
| Use **탐색기에서 보기** | Return to the focused path in the explorer. Check it and use **선택 대조** to calculate the plan. Reopen the map to see the proposed ranges in purple. |

LBA zero refers to the beginning of the image. End sectors on screen are inclusive. Unlinked areas may contain metadata or data the parser could not locate. The map covers active unnamed file streams the reader can resolve. A compressed fragment identifies a compression unit, and a sparse hole has no payload location. The map is built in memory and is never appended to a share report. A recorded failure alone does not establish permanent physical damage.

See the [Windows validation](VALIDATION.md), [independent sector comparison](tools/windows_sector_map.py) and [Korean map guide](.agents/skills/media-recovery/references/analysis.md#p41).


## P4.0 · Open a recovery project

Use Python 3.10+ with Tk. On Windows, extract the whole repository and open [explorer.cmd](explorer.cmd). The Korean interface also starts from the repository root with the following command.

```sh
python -X utf8 -B .agents/skills/media-recovery/scripts/explorer.py
```

| Step | Control | What happens |
|---|---|---|
| Open offline inputs | 파일 목록 열기 | Choose the raw image and corresponding map. Add optional saved copies, a numbered P2 output folder, an exclusion list, hashes, session logs or a Windows patch. Confirm the patch belongs to this source. |
| Find files | 검색 · 검색 결과 선택 | Browse a folder and its descendants. Filter by path, gaps or status. Check individual rows or use Space. Selecting the results adds all matching pages to the current selection. |
| Reconcile | 선택 대조 · 대조 상세 | Compare selected copies and inspect warnings. Logical missing bytes, sector-aligned proposed reads and held ranges are separate figures. Overlapping requests count once. |
| Save privately | 프로젝트 저장 | Enter a new folder name on healthy storage outside the repository and input folders. The app rechecks a reviewed selection before saving. An empty selection saves settings only. |
| Return later | 프로젝트 열기 | Choose the saved `project.json`, review its paths, and reopen the catalog. Recheck selected paths to refresh the results. A comparable selection on the same base can show a change in proposed bytes after adding a patch. |

The project stores **absolute local paths and filenames**. Keep `project.json`, `wanted.json`, `report.json` and any `resume.json` private. `share.json` contains only four flags. The name toggle hides the displayed list and folder labels. It does not anonymize the saved project or the input form. Exporting a plan never authorizes access to a device.

Opening a project only loads the input form. Use stable local copies on healthy storage. Extraction and virtual disk acquisition require separate actions. The [P2 file workflow](#p2--recover-selected-files-from-an-image) can also use the saved selection.

See the [Windows GUI trial](tools/windows_explorer.py), [measured results](VALIDATION.md), and [Korean operator guide](.agents/skills/media-recovery/references/analysis.md#p40).


## P3.5 · Review previous copies without source hashes

**Using an agent** — Ask the skill to compare your offline image, map and saved files. Request separate counts for conflicts, suspected padding and unresolved files. Review the proposed ranges before authorizing any device access.

**Using Windows directly** — With Python 3.10+ available as `python`, double-click [review.cmd](review.cmd) in the extracted repository. The Korean console also runs with `python -B .agents/skills/media-recovery/scripts/review.py`. It never attaches a disk, reads a raw device or executes a recovery plan.

| Menu | Action |
|---|---|
| 1 | Analyze a local image, map and saved copies. Supply a JSON selection or enter one volume-relative path per line. Choose a new private output directory. |
| 2 | Review conflicts and unresolved files. Names stay hidden unless you opt in. |
| 3 | Check the proposed first pass, refinement and held byte counts. |
| 4 | Open another private report directory. |

Use the command below for session logs, patch reconciliation and export. P3.5 applies automatically when a trusted digest is missing for a selected path.

- **Default** — Compare size and covered bytes. Check PNG chunk CRCs and supported ZIP members in memory. Internal consistency cannot establish original identity. If the image and copy share the same detectable corruption, review `image_conflict` before trusting either.
- **Optional** — A sector-aligned gap filled with zero or 0xFF between varied bytes can also be genuine padding. Review `fill_suspect` privately and narrow the selection to approved files. Add `--retry-fill` to the analysis with a new output directory to include such gaps in the proposed plan. Existing exclusions still apply. This option never starts a device read.
- **Limits** — Internal checks cover files up to 32 MiB. ZIP checks support stored and deflated members with limits on entry count and expanded size. Encrypted or unsupported archives remain unresolved. No external decoder or archive extraction is needed.

In the [paired Windows trial](VALIDATION.md), P3 recovered 145 of 220 selections per filesystem. P3.5 recovered 173 by default and 187 with optional fill retries. The optional setting also selected four intact copies. These are byte comparisons on a fixed synthetic workload. See the [comparison code](tools/compare_history.py) for the test conditions.


## P3 · Continue an interrupted recovery

Start with stable **offline copies** from one source and one point in time. Keep private inputs and outputs outside this repository. The [history tool](.agents/skills/media-recovery/scripts/history.py) does not open devices, attach volumes, or transmit records. Use a new output directory for each analysis.

```sh
python -B .agents/skills/media-recovery/scripts/history.py prior.img audit --map progress.map --select wanted.json --copies saved --extraction-log extraction.log --export
```

Only the image, output directory, map and selection are required. Use a JSON list of exact volume-relative paths, such as `["alpha/notes.txt", "beta/notes.txt"]`. If the paths are unknown, start with the P2 catalog. A previous output folder with numbered files and an index belongs under `--prior`. A folder that mirrors the original directory tree belongs under `--copies`. You can supply both.

| Evidence | Decision |
|---|---|
| Trusted file hashes supplied through `--hashes` | Verify each selected file independently. A full match can recover bytes from a newer image that an older map still marks unknown. |
| A copy matches known bytes but other bytes are missing | Keep it as `unverified_copy` unless internal checks expose a conflict or you opt into a reviewed fill retry. Some damage can remain invisible. |
| Current payload disagrees with a trusted hash despite full coverage | Report `hash_conflict`. Keep both inputs unchanged. |
| Old counters, missing snapshots, interrupted sessions | Keep per-session snapshots, report discrepancies and never sum cumulative progress. Counts do not authorize reads or establish file integrity. |
| Prior bad ranges or skipped NTFS records | Hold these ranges out of the new plan. Already covered patch bytes remain available. |

The private `report.json` contains names, byte counts, session details and proposed actions. `--export` writes numbered copies of available files that still need extraction. `share.json` contains only four yes/no indicators. Review it before sharing. Keep `resume.json`, the private report and all payloads local.

### Review and resume

For an approved synthetic experiment, use the Windows reader's regular inspection and confirmation steps. Supply `--history audit/resume.json` in place of `--ranges`. The first pass creates a fresh patch. Keep that patch together with its checkpoint. Before any subsequent pass, repeat the analysis with the same inputs and add `--patch patch-job --confirm-pair`, writing to a new directory. Use the new plan with `--resume`. Review the risk before adding `--refine` for deferred reads. The reader rejects a stale checkpoint, wrong geometry or altered plan. Matching capacity cannot prove source identity. Checksums detect accidental modification and do not authenticate the operator or input files.

When no further reads are proposed, no new plan is written. Held files, missing metadata and unverified copies may still need attention. See [record formats and limits](.agents/skills/media-recovery/references/analysis.md#p3), [Windows test code](tools/windows_history.py) and [measured accuracy](VALIDATION.md).

## P2.5 · Recover under a time limit

Start with the [offline file workflow](#p2--recover-selected-files-from-an-image). The reader can use an NTFS backup boot sector at the known volume end and the mirrored first MFT record to locate the main file table. The summary lists each fallback. Neither operation modifies the input. Damage to individual file records can still prevent discovery.

The NTFS reader supports ordinary sparse streams, standard 16-cluster LZNT1 compression units and selected attribute lists attached to live files. Unallocated sparse ranges are logical zeros. Unreadable physical sectors remain unknown. A missing compressed sector can affect an entire unit. The read plan asks for missing physical bytes while the private index reports unavailable logical bytes. Malformed compression data raises an `invalid_compression` warning for that file. Encrypted streams, reparse points, named streams and an MFT that itself needs an attribute list remain outside scope.

For an approved **synthetic Windows experiment**, add `--adaptive` to `windows.py copy` with `--ranges first/missing.json`. Keep it on subsequent resume and refinement commands to use the same strategy. Each group represents the missing pieces of one file.

- Shorter groups go first. A slow or failed request moves the rest of its group behind other pending work. Request size adjusts to latency and errors. A separate, explicit `--resume --refine` pass narrows failed ranges.
- Use this mode when the number of complete files matters most. Short files can displace a more valuable large file. Put critical files in their own selection. Extra seeks or additional requests can cost time on other media.
- The default remains address order. Both modes honor exclusions, saved coverage and error limits. The time budget is checked between reads. It excludes setup and can overrun by an outstanding request.

The [Windows comparison](tools/compare_windows.py) loads the released P2 code from a pinned checkout. It compares three paired trials per workload on the same read-only NTFS VHD. See [file counts, elapsed time and test limitations](VALIDATION.md).

## P2 · Recover selected files from an image

Start with a stable raw image and the corresponding map. Keep results in a private directory outside the repository. Each command creates a **new** output directory. The [file tool](.agents/skills/media-recovery/scripts/files.py) never opens a device or mounts a volume.

```sh
python -B .agents/skills/media-recovery/scripts/files.py prior.img catalog --map progress.map --catalog
python -B .agents/skills/media-recovery/scripts/files.py prior.img first --map progress.map --select wanted.json
```

Read `catalog/index.json` locally. Put exact paths in `wanted.json`, for example `["alpha/shared.bin", "alpha/한글 파일.txt"]`. Paths are relative to the volume root, with forward slashes. Selecting one folder's file leaves a namesake in another folder alone.

| Output | Interpretation |
|---|---|
| `index.json` | Private path-to-output mapping, coverage, missing bytes and checks. Keep this with the files. |
| Numbered `.bin` | All logical bytes available according to the input map. The original name is recorded separately. |
| Numbered `.partial` | Available pieces concatenated in logical order. Each `logical_pieces` pair gives the original file offset and length. Fully missing files have no payload. |
| `missing.json` | Only uncovered ranges belonging to selected live files. Created only when needed. Windows imaging rounds them to logical sectors. |

**Apply a separate patch.** For an authorized virtual experiment, pass `first/missing.json` as the P1.5 `--ranges` input for a fresh job without legacy import. After confirming both images are from the same source, the same point in time and the same address space, combine them offline.

```sh
python -B .agents/skills/media-recovery/scripts/files.py prior.img final --map progress.map --select wanted.json --patch patch-job --confirm-pair --verify
```

The reader verifies the patch checkpoint and recorded chunks, uses prior covered bytes first and leaves both inputs untouched. Checksums cannot prove that two images belong together. A stale map can omit good bytes. Inspect other available copies first.

- Supply a supported legacy JSON interval map, a whole-image GNU text map or a matching P0/P1/P1.5 checkpoint. Use `--complete` only for an independently known complete image. Sparse image size is insufficient evidence.
- Single MBR partitions and recognized volume images are detected. Use a verified absolute byte `--offset` for GPT or multiple partitions and `--unit 4096` for 4 KiB logical sectors. Do not guess offsets. Unsupported or missing metadata can hide files. Review `metadata_skipped`.
- `--hashes` accepts a private JSON object mapping paths to trusted SHA-256 values. With optional packages in [file-checks.txt](tools/file-checks.txt), `--verify` checks JPEG decoding, PDF and HWP stream structure, and the first MP4 video track. Run optional decoders in isolation. A structural check cannot guarantee that a document renders or that audio plays.
- `--deleted` includes retained NTFS candidates. Matching recycle metadata supplies a name hint. `--carve START LENGTH` scans up to 64 MiB of covered bytes for contiguous JPEG and PDF candidates. Deleted or carved bytes may have been reused. These candidates never generate device read plans.

The [Windows file lab](tools/windows_files.py) compares results with known bytes on Windows-formatted VHDs, including fragmented files, Unicode names, temporary and persistent read failures. See [measurements and limitations](VALIDATION.md).

## P1.5 · Finish the most important files first

If an earlier recovery stalled, keep the old image and map together. A later tool may have filled gaps without updating that map. A byte marked unknown might already be present. Check existing copies of important files before scheduling additional reads.

### Estimate missing coverage offline

Use stable local copies. This command reads the JSON and file metadata, without opening a disk device or scanning the image contents. It works on Windows and Linux with Python 3.10 or later.

```sh
python -B .agents/skills/media-recovery/scripts/windows.py plan --base previous.img --legacy-map previous.json --unit 512 --ranges targets.json
```

For a synthetic 4 KiB example, use the following map with a matching 4 KiB image.

```json
{
  "disk_size": 4096,
  "stats": {"rescued_bytes": 1024, "skipped_bytes": 512, "untested_bytes": 2560, "bad_bytes": 0},
  "intervals": [[0, 1024, "+"], [1024, 1536, "*"], [1536, 4096, "?"]]
}
```

Map intervals use **start, exclusive end, state** in bytes. They must align to the logical sector size, cover the disk exactly once and agree with the totals. The supported states are `+`, `*`, `?` and `-` in the order of the four counters above.

Targets use **start, length** in bytes from the start of the disk. For example, `[[[0,512],[2048,512]]]` describes one file in two pieces. Here the planner reports 512 provisional bytes and 512 unconfirmed bytes. Use the correct logical sector size. The tool rounds outward, merges overlaps and subtracts any groups supplied through `--avoid`. An image timestamp newer than the map raises a warning. Timestamps alone cannot establish which bytes survived.

### Windows acquisition

The [Windows reader](.agents/skills/media-recovery/scripts/windows.py) uses a read-only handle and creates a separate sparse NTFS image with checksummed checkpoints. Test it with the **windows-devices** workflow on a disposable Windows Server VM. The [lab](tools/windows_lab.py) creates its own VHDs, attaches them read-only without drive letters, verifies the original containers after dismount and removes its temporary directory.

| Decision | Behavior |
|---|---|
| Choose a scope | Require `--ranges` or an explicit `--whole`. Supply known slow regions with `--avoid`. Exclusions apply to this invocation only. |
| Reuse an old image | Require `--base`, `--legacy-map` and `--accept-legacy` together. Only selected `+` ranges are copied from the base. Their contents remain provisional. Preserve the original pair. |
| Limit reads | The default 60-second budget is checked between requests. A blocked OS read can exceed it. Metadata checks and output verification take additional time. |
| Continue | Reinspect after reconnecting. Use `--resume` to verify all completed output and add ranges. Use `--resume --refine` only after reviewing the risk of additional reads on deferred regions. |
| Interpret results | `selected_pending` excludes avoided ranges. `new_source_bytes` counts only fresh device bytes this run. `provisional_bytes` counts inherited bytes across the job. A full-size sparse image can still contain large gaps. |

The physical path requires an already offline, read-only USB or SATA source with stable identifiers and a separate local NTFS destination. It does not change disk settings. Device identity behind a USB bridge can be ambiguous. See [operator checks](.agents/skills/media-recovery/references/analysis.md#windows) and [measured results](VALIDATION.md).

## P1 · Guarded block-device imaging

The [Linux reader](.agents/skills/media-recovery/scripts/device.py) requires x86-64 Linux with disk sequence support, a whole SCSI-style disk, and a local ext4 or XFS destination on a separate, identifiable disk. The source must already be **unmounted and read-only**. The reader refuses partitions, mounted volumes, holders, unidentified media, writable sources and unsupported storage layouts. It never attempts to change these settings.

For an isolated experiment, use the **virtual-devices** job in [GitHub Actions](.github/workflows/test.yml). It builds a disposable Debian guest with no network or host drive passthrough. The VM gets synthetic SATA and USB media plus a separate virtual output disk. The scripts under `tools/vm` are guest and CI fixtures. Do not run the guest initialization scripts on a host.

| Stage | Behavior |
|---|---|
| Inspect | Check topology and source metadata. Show geometry, free space and a local review token. No image is created. |
| Copy | Require the review token and an explicit condition check. Open the source exclusively for direct reads and copy in 1 MiB blocks. Defer read errors. |
| Stop | Pause on disconnection, changed geometry, short reads, slow requests or error limits. Never reconnect automatically. |
| Resume | Recheck identity, geometry and the matching output image. Verify completed output ranges before continuing. |
| Refine | After the sweep, explicitly request subdivision of deferred regions down to the logical sector size. |

See [operator constraints and stop conditions](.agents/skills/media-recovery/references/analysis.md#p1). A read-only handle prevents writes through that handle. Reads can still stress failing hardware. The software cannot hear damage or forcibly cancel a blocked kernel read. Never use a sole copy of critical data as a test case.

In the [QEMU run](https://github.com/undcore/media-recovery-skill/actions/runs/51182938364/job/158081875799), the SATA image matched all 16 MiB of the source. The USB drive disconnected after 2 MiB and resumed on explicit request. A simulated permanent error at sector 8192 left exactly 512 bytes missing after refinement. All other bytes matched. Both virtual source devices reported zero sectors written. This measures behavior under one defined fault pattern.

## P0 · Run a file-backed recovery experiment

Run from the repository root with Python 3.10+ and about 150 MiB of free space. The default lab needs no external packages and removes its synthetic files on exit.

```sh
python -B tools/recovery_lab.py
```

The lab builds a 16 MiB FAT16 volume with 32,768 sectors and four known files, including a fragmented file. It injects read errors before the engine can access the affected bytes. A separate check compares every sector marked complete against the original and compares each file's known payload byte for byte.

| Scenario | Correct sectors | Missing | Intact payloads |
|---|---:|---:|---:|
| Clean control | 32,768 | 0 | 4/4 |
| Unreadable boot sector | 32,767 | 1 | 4/4 |
| 64 consecutive bad sectors | 32,704 | 64 | 3/4 |
| Temporary failures only | 32,768 | 0 | 4/4 |
| Mixed faults, no extra retry passes | 32,568 | 200 | 0/4 |
| Mixed faults, two retry passes | 32,571 | 197 | 3/4 |
| Same faults, disconnect and resume | 32,571 | 197 | 3/4 |

**Three sectors made the difference for three files.** The mixed fixture deliberately puts temporary failures inside three separate payloads. With retries, all 32,571 readable sectors matched the source. The other 197 sectors were permanently unavailable. The resumed image matched the uninterrupted one byte for byte. The boot sector was still missing, so intact payloads alone do not imply a mountable volume or successful file extraction.

### Pause, resume and inspect

Use fresh directories. The first command retains the lab inputs and outputs. The second intentionally pauses with exit code 3. The resumed job returns 1 because permanent holes remain. Run each command separately.

```sh
python -B tools/recovery_lab.py --keep lab
python -B .agents/skills/media-recovery/scripts/rescue.py lab/source.img demo --faults lab/mixed.json --pause-after 83
python -B .agents/skills/media-recovery/scripts/rescue.py lab/source.img demo --faults lab/mixed.json --resume
python -B .agents/skills/media-recovery/scripts/triage.py map demo/progress.map
```

- Use stable local regular `.img` or `.raw` files up to 1 GiB in 512-byte multiples. Use fault profiles only on synthetic inputs. Never use a live device or a file on failing media.
- The first sweep reads 64 KiB at a time. On errors the engine defers the failed block and skips ahead by 64–512 KiB. It revisits deferred sectors individually, then runs up to `--retries` additional passes (default 2, range 0–5).
- Keep `recovered.img` and `progress.map` together. Resume checks file identity, source size and modification time, settings, map checksum and a digest of completed output bytes. This assumes a stable, trusted input. It does not reread the whole source to verify identity.
- A checkpoint flushes image data before replacing the map. Checkpoints occur at phase transitions, every 8,192 requests and on orderly stops. After a crash, work since the last durable checkpoint may repeat. Only completed ranges count, including when a gap happens to contain zeros.
- Exit codes are 0 for complete, 1 for partial, 2 for rejected input or an operational failure, and 3 for a pause or unavailable source.

With GNU ddrescue and mtools installed, `python -B tools/recovery_lab.py --gnu` also checks the source files through FAT and compares sector coverage against [GNU ddrescue test mode](https://docs.jade.fyi/gnu/ddrescue.html) for permanent faults. This is a correctness check on synthetic inputs. See the [roadmap](ROADMAP.md) for remaining work.

## Compare recovery maps

**Two images are both 99% complete. Which one covers all the bytes of the three files you care about?**

Run these commands from the repository root with Python 3.10 or later. The CLI uses only the standard library.

```sh
python -B .agents/skills/media-recovery/scripts/triage.py map examples/early.map --ranges examples/targets.json
python -B .agents/skills/media-recovery/scripts/triage.py map examples/late.map --ranges examples/targets.json
```

| Recovery map | Bytes marked complete | Fully covered targets | Targets touching unfinished regions |
|---|---:|---:|---:|
| early.map | 99% | 1 of 3 | 2 |
| late.map | 99% | 3 of 3 | 0 |

Each map has one missing 512-byte region. Its location determines which files are affected. In the second map, every requested byte falls inside a completed region. You still need to check whether the files open correctly.

For real cases, supply each file’s byte ranges relative to the same origin as the map. The CLI cannot infer these ranges from filenames. Add `--details` for local per-target byte counts in input order.

## Use the agent skill

Open this repository in a skill-aware agent or copy [the skill folder](.agents/skills/media-recovery/) to `.agents/skills/media-recovery` in your project. The [skill instructions](.agents/skills/media-recovery/SKILL.md) and detailed guides are currently in Korean.

- `$media-recovery My external HDD disconnects during reads. I have a partial image and its map. What can I check without reconnecting it?`
- `$media-recovery Run the synthetic FAT16 experiment and explain how retrying changes the number of intact files.`
- `$media-recovery Compare examples/early.map with examples/targets.json. Explain what the map proves and what still needs verification.`
- `$media-recovery Review examples/events.txt. Did the final session finish successfully?`

## Use the CLI independently

| Command | Input | Output |
|---|---|---|
| `map` | GNU ddrescue text map or supported JSON summary | Bytes by state and completion percentage within the map |
| `map --ranges` | Text map and groups of absolute byte ranges | Targets covered, unfinished, or outside the map |
| `log` | Supported Korean extraction log | Last counts, session boundaries, read errors and reconnects |
| `inventory` | Local directory of recovered copies | File count, logical size, empty files and access errors |
| `inventory --headers` | Copies you have permission to inspect | Format hints from the first 64 KiB of each file, grouped by extension |

```sh
python -B .agents/skills/media-recovery/scripts/triage.py log examples/events.txt
python -B .agents/skills/media-recovery/scripts/triage.py inventory examples
python -B -m unittest discover -s tests -v
```

See the [input formats](.agents/skills/media-recovery/references/analysis.md), [decision guide](.agents/skills/media-recovery/references/decisions.md), and [validation notes](VALIDATION.md). These tests do not measure recovery rates on failing hardware.

## Privacy

Keep real logs, disk images, and recovered files outside this repository. Console summaries omit paths and raw log lines. The private P2 index contains original names, hashes and recovery details. Exact sizes, shell history and agent conversations may reveal sensitive information. Share only a reviewed summary.

Git ignores new files by default. Replacing a tracked example with private data or forcing a file into the index can still expose it. Review staged changes before publishing.
