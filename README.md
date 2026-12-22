# Media Recovery

[![Offline triage tests](https://github.com/undcore/media-recovery-skill/actions/workflows/test.yml/badge.svg)](https://github.com/undcore/media-recovery-skill/actions/workflows/test.yml)

An AI agent skill for recovering data from hard drives and USB flash drives with bad sectors or intermittent read errors. The goal is to preserve readable data and verify the files that matter most.

**P1 adds an experimental Linux block-device reader.** It can copy a supported read-only disk to a regular image on a separate filesystem. Testing uses synthetic disks in QEMU. We have no hardware recovery-rate or safety measurements. The portable P0 file lab and read-only analysis tools remain available on Windows and Linux.

## When a drive starts failing

- If an HDD makes new grinding or scraping sounds, stop using it. For irreplaceable data, consider professional recovery before further attempts. See [Seagate’s guidance on drive noises](https://www.seagate.com/support/kb/identifying-hard-drive-sounds-and-determining-what-they-mean/).
- If a USB drive repeatedly disconnects or reports changing capacity, pause further reads. Preserve any existing image and its matching map. Do not format the drive or run a filesystem repair on the source.
- If you already have a recovery map or a copy of the recovered files, work from those offline copies. The examples below require no access to the original device.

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

Keep real logs, disk images, and recovered files outside this repository. The CLI reads local copies without sending data over the network. It omits filenames, paths and raw log lines from its reports. Exact sizes, shell history and agent conversations may still reveal sensitive information. For sensitive cases, run the CLI locally and share only a reviewed summary.

Git ignores new files by default. Replacing a tracked example with private data or forcing a file into the index can still expose it. Review staged changes before publishing.
