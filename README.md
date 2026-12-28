# Media Recovery

Browse a disk image and its recovery map, extract available files, or check an existing recovery folder.

On Windows, open [explorer.cmd](explorer.cmd) with Python 3.10+ and Tk installed. Load the image and its matching map, or choose **기존 복구 폴더 검사** to check an existing folder.

Work from copies on healthy storage. The experimental Windows x64 imager requires an offline, read-only source and a separate NTFS drive. Check the [hardware stop conditions](HARDWARE.md) before reading a failing drive.

[Agent skill](.agents/skills/media-recovery/SKILL.md) · [Guide (Korean)](.agents/skills/media-recovery/references/analysis.md) · [Validation](VALIDATION.md)

Use **저장 자료 검토** for saved smartctl JSON and exported ddrescue progress maps. See the [research questions](RESEARCH_GAPS.md).

After **선택 대조**, open **읽기 예산 제안** to prioritize complete files under a planned byte budget. Applying the suggestion only changes the selection. Review it again before recovery. Retries can exceed this estimate. [Results and limits](VALIDATION.md#p50)

For two to eight incomplete extractions, use **통합용 추출** on each reviewed image, then **저장 자료 검토 → 사본 통합**. Only files matching an independently trusted original SHA-256 are exported. [Guide](.agents/skills/media-recovery/references/analysis.md#p51) · [Tests](VALIDATION.md#p51)
