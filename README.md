# Media Recovery

[![Offline triage tests](https://github.com/undcore/media-recovery-skill/actions/workflows/test.yml/badge.svg)](https://github.com/undcore/media-recovery-skill/actions/workflows/test.yml)

An AI agent skill for recovering data from hard drives and USB flash drives with bad sectors or intermittent read errors. The goal is to preserve readable data and verify the files that matter most.

**Current release: read-only analysis.** The skill helps you decide when to stop, inspect an existing recovery map, and check copies of recovered files. It does not yet image a device, retry failed reads, resume a copy, or extract files from an image. It cannot repair physically damaged media.

## When a drive starts failing

- If an HDD makes new grinding or scraping sounds, stop using it. For irreplaceable data, consider professional recovery before further attempts. See [Seagate’s guidance on drive noises](https://www.seagate.com/support/kb/identifying-hard-drive-sounds-and-determining-what-they-mean/).
- If a USB drive repeatedly disconnects or reports changing capacity, pause further reads. Preserve any existing image and its matching map. Do not format the drive or run a filesystem repair on the source.
- If you already have a recovery map or a copy of the recovered files, work from those offline copies. The examples below require no access to the original device.

## What comes next

The first [development milestone](ROADMAP.md) is resumable imaging. We plan to test [GNU ddrescue](https://docs.jade.fyi/gnu/ddrescue.html) integration with simulated read errors, copy readable regions first, and verify that interrupted jobs resume without losing previously copied data. Device checks, file extraction from NTFS and FAT-family images, and content validation follow.

## Try it with synthetic data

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

See the [input formats](.agents/skills/media-recovery/references/analysis.md), [decision guide](.agents/skills/media-recovery/references/decisions.md), and [validation notes](VALIDATION.md). The tests cover offline analysis with synthetic inputs. They do not measure recovery rates on failing hardware.

## Privacy

Keep real logs, disk images, and recovered files outside this repository. The CLI reads local copies without sending data over the network. It omits filenames, paths and raw log lines from its reports. Exact sizes, shell history and agent conversations may still reveal sensitive information. For sensitive cases, run the CLI locally and share only a reviewed summary.

Git ignores new files by default. Replacing a tracked example with private data or forcing a file into the index can still expose it. Review staged changes before publishing.
