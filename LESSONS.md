# Failure log

Record each verified error here using the same four columns. Keep examples synthetic.

| Misleading assumption | Reproduction and impact | Change or remaining limit | Check |
|---|---|---|---|
| Saving successful regions is sufficient for progress | A 1,024-byte failure took 1.05 seconds. Each one-second pass lost the split and repeated the same request. | Preserve adjacent refinement boundaries. Still wait for the current request to return. | test_live.test_resume_after_budget_expires and test_pause_after_first_failed_subdivision |
| Source and patch checks identify the base image | Replace the offline base between sessions. A 2,001-byte output contained 512 wrong bytes. | Reject changed base identity, metadata, geometry or map digest in saved projects and new GUI patches. Metadata cannot detect every in-place edit. | test_live.test_changed_base_cannot_reuse_patch and test_saved_project_rejects_modified_base |
| Coverage implies correctness | One silently changed byte with no trusted hash was exported without a review flag. | Mark unverified coverage for review. Arbitrary corruption can still pass through. | test_live.test_hashless_silent_error_requires_review |
| A high fixture score proves a superior algorithm | Two simple passes can produce the same 69 of 72 files. Sixteen sectors belonged to files with another held gap. | Offer optional whole-file deferral. Compare against an independent reader. No superiority claim. | tools/windows_live.py and tools/recovery_lab.py --gnu |
| Time in a read callback means device wait | A CPU-only callback accounted for over 99 percent of wall time with zero native reads. | Report read callback CPU, thread CPU, native API time and injected delays separately. These overlap. Rust speedup is unknown. | Meter.finish and tools/windows_live.py |
| A domain is a progress map | Both use plus marks with different meanings. | Reject generated domain headers as coverage. Use domains only with ddrescue -m. | test_live.test_domain_is_not_progress |
| A virtual trial proves recovery on failed hardware | The lab retains a healthy source and simulates faults. Existing failed ranges are held. | GUI requires a base image, map and pre-attached read-only virtual disk for new reads. No hardware or last-sector recovery guarantee. | FEATURES.md and Windows acceptance tests |
