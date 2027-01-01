# Media Integrity Checker v0.1.13

A read-only filesystem integrity checker for Stash (designed for Stash v0.32.0 and Linux/Docker). It works with Python 3 and local FFmpeg/FFprobe, without pip packages, a Docker socket, or a separate service.

## Install

In Stash, navigate to Settings → Plugins → Available Plugins → Add Source.

- Name: Stash Plugins
- Source URL: https://kochtard-png.github.io/stash-plugins/main/index.yml
- Local path: kochtard-plugins

Refresh available plugins and install **Media Integrity Checker**. If necessary, reload plugins.

In Settings → Plugins, configure **Scan roots** if the entire mounted directories should be checked rather than only configured Stash library paths. For two Docker mounts `/data` and `/pics`, enter `/data;/pics`. Leave decoder threads at 2 initially. Tasks are listed on Settings → Tasks under plugin tasks.

## Tasks

| Task | Behaviour |
| --- | --- |
| Full integrity check (resume / new files) | Read every byte, then decode supported media to a null output; reuse unchanged previous results. |
| Quick readability check (resume / new files) | Test disk readability without decoding, separate history and reports. |
| Retry flagged files | Retry previous full-scan flags and inspect new/changed files. |
| Fresh full integrity check | Force all files to be re-read and decoded, even if unchanged. |
| Apply integrity review tags | Explicitly apply tags from a complete full scan to current indexed scenes and images. |
| Export latest reports | Recreate reports from checkpointed full and quick results, including partial runs. |

For a new installation, use Full integrity check. The database cross-check queries only indexed scenes and images matching the configured directory roots (v0.1.1 onward). The log separately reports matching indexed object counts and the physical file inventory. A large library may take days. The native Stash task buttons default to software decoding with two CPU decoding threads per file. Use the Integrity page to select GPUs per submission. Cache identity uses file device, inode, length, mtime, ctime and validation rules version. This is not a hash baseline: use Fresh full integrity check for periodic disk revalidation even if timestamps are unchanged.

Stop the task from Stash to interrupt it. Each finished file is committed to SQLite. Stash may kill the plugin abruptly, so a report may not be refreshed until Export latest reports or a resumed scan. The current in-progress file is not cached as completed. Do not run multiple copies at once; a lock protects the checkpoint.

## Fast resume and independent discovery refresh

From v0.1.5, each scan mode keeps separate filesystem and Stash index snapshots.
Six new tasks (three for full, three for quick) let you choose:

- Fast resume (reuse both snapshots): skip both discovery stages.
- Reuse inventory, refresh Stash index: skip filesystem enumeration; refresh
  links and indexed paths, which may include newly indexed files.
- Refresh inventory, reuse Stash index: discover new physical files, using the
  existing Stash associations and previously indexed missing paths.

A reused phase must have completed successfully and belong to the exact same
normalised roots and scan mode. A missing or incomplete snapshot produces an
explicit error before replacing the current results. Use the normal scan to
rebuild both. The most recent v0.1.4 merged inventory can be imported for
fast resume if both discovery phases completed, the roots and mode match,
and the inventory size matches the saved progress checkpoint. A normal
v0.1.5 scan is required before independently refreshing either legacy phase.

Fast resume still stats every known path, reuses unchanged results, validates
changed or unfinished files, and reports missing paths. It does not discover
new unindexed files or confirm current Stash associations when those phases
are skipped. Snapshot times and coverage warnings appear in progress, results
and summary reports. Scan completion means completion of the selected snapshot,
not necessarily coverage of all current library files. Automatic review tagging
is not run by any of the new resume tasks; explicit tagging still uses fresh
Stash metadata. All prior results and review acknowledgements are preserved
subject to the existing check-identity rules. Use the normal scan periodically
to discover new files and refresh the index.

## Parallel Stash cross-check

From v0.1.6, physical filesystem enumeration finishes first. A separate
local index worker then queries Stash while the existing single media worker
checks the physical inventory. The two workers checkpoint independently in
SQLite WAL mode; index writes are batched and no database write transaction
is held during network requests or decoding. The index query omits unused
tags. Software-only scans continue to use one decoder at a time with child termination protection; v0.1.7 can also use separate GPU workers. After both passes, the scanner checks any additional
indexed-only paths (including missing files), without rechecking the physical
paths. The results table suppresses unindexed findings until the index
cross-check completes.

The interface has separate media and index progress, elapsed time, and
approximate ETA. The physical-file total can increase at reconciliation when
indexed-only paths are added. The index bar is for the current Stash object
type (scene or image); both counts are displayed. The current-type ETA is
only shown once enough entries and time are available. Neither estimate is
a precise whole-job completion time.

Enable **Sequential index cross-check** to use the earlier order if parallel
work competes for server resources. Fast resume still skips cached phases as
requested. If a scan is interrupted before the index completes, completed
physical checks and the completed filesystem inventory remain reusable; the
unfinished index phase must restart to avoid omissions from stale pagination.
If the index completes independently, its snapshot is reusable even if media
checking is interrupted. A failed index does not discard physical results,
but indexed associations are treated as incomplete. The index worker and
decoder are stopped when their parent task terminates on Linux.

## Starting checks (v0.1.10)

Open **Integrity** in the navigation and configure the check there, then
click **Queue check** once. Quick reads bytes without decoding; Full also
decodes supported media. Full can reuse compatible saved findings (default),
recheck every file (fresh), or retry flagged/new/changed files. Discovery is
refreshed by default. Advanced discovery options allow reusing the filesystem
inventory, the Stash index, or both when a compatible snapshot exists.
The decoder and cross-check choices are independent. The submission summary
shows the exact settings before queueing; progress shows the recorded settings
for the run itself. The launcher hides the new-check form and retains the status lines while it detects an
active integrity scan. Stash Settings task shortcuts remain CPU-only.

## Decoder tuning and throughput (v0.1.13)

Intel VAAPI now requests the exact native download format for known
pixel formats, as NVDEC already does. Unknown formats use software fallback.
The Intel worker can optionally use Quick Sync (QSV) instead of VAAPI, on
the same device. Neither selection starts a second Intel worker. Select
**Experimental GPU-resident frames** to attempt decode without frame downloads.
This forces the hardware pixel format on the null output (no silent software
pass). Failed attempts retry using explicit download, then software.
GPU-resident decoding is opt-in; verify it on the actual installed driver
before relying on it. An ordinary full check reuses compatible results;
choose fresh to compare workers and exercise a new decoding pipeline.

Each worker shows its current file average, rolling 30-second logical
throughput and scan average. Combined figures sum worker credit over the
same media-check interval, including individual worker idle time; index
wait, enumeration and export are not media-check elapsed time. Idle workers
retain their completed totals. Logical throughput is **estimated work**, not
disk I/O: full media/ZIP checks credit half the logical file size to reading
and half to decode/CRC progress (timestamps or expanded archive bytes).
Quick and non-media reads credit all. Unknown-length stages credit their
remaining size on completion. Retries retain a high-water mark rather than
double-counting; completed flagged checks count as work, not proven-good
bytes. Reused findings are excluded. The stage speed remains separately
reported in media-time multiples or bytes read per second. The recent rate
uses up to 30 seconds of timestamped samples, with bounded history across
file boundaries. Overall estimates account for slower active workers; once
all remaining files are assigned, ETA uses the slowest final stage, or is
unavailable if progress cannot yet be estimated. No extra disk reads or
inventory walk are required.

For a local hardware smoke test (temporary synthetic clips, no library
access or file modifications), run `python3 hardware-smoke.py` from the
installed plugin directory when other media workloads are idle. This checks
known-good, damaged-packet and truncated clips against software and both
hardware paths on each available GPU. It is a limited smoke test, not a proof
that hardware decoders detect every corruption. Leave experimental mode off
until the result has been reviewed.

## Independent video workers (v0.1.12)

Select CPU, Intel and NVIDIA independently in the Integrity launch form.
When CPU and at least one available GPU are selected, one dedicated CPU
video worker joins the selected GPU workers (up to three video files in
parallel). CPU-only retains its original sequential software media pass unless the ZIP-priority worker is enabled.
The main media pass handles images, audio and archives as inventory order
allows. The Stash index worker is unchanged. The available video workers,
CPU video progress and CPU video success count are reported separately from
the main CPU media pass. The configured decoder threads apply to each
software decoding attempt. GPU fallback may add software decode load in
addition to the dedicated CPU worker; no unselected GPU is used. The
original four task argument values remain compatible, with additional
gpu_mode values cpu_intel, cpu_nvidia and all. Reusing saved results may
skip compatible files; a fresh full check exercises each selected worker.

The optional ZIP-priority adaptive worker is off by default. It uses bounded
file-type lanes from the existing inventory, prioritises ZIP/CBZ validation
and then assists the available type with the lowest processed/found ratio
(including reused results). Ties favour video, then images, audio and other
files. It re-evaluates after every completed or reused file without preempting
active work. Dedicated video and CPU media workers retain their own roles. The same priority applies to newly
discovered indexed-only paths in reconciliation. The flexible worker has
its own progress panel, current assignment, archive-pass and per-type assist counters. With this
option enabled, the main media pass can launch longer non-video jobs
independently; small files remain inline to avoid a process per image.
CPU-only plus ZIP-priority starts a dedicated CPU video worker. The option
does not apply to quick readability checks. There is no extra filesystem
enumeration or persisted work queue; lane selection can incur extra SQLite
inventory reads. GPU fallback can temporarily increase CPU demand; avoid
enabling more workers than your host can comfortably support.

## Live worker progress (v0.1.11)

Each active Intel, NVIDIA and CPU worker reports its current path, file size,
file elapsed time and processing stage. Byte reads use physical file size;
ZIP/CBZ CRC validation uses uncompressed member bytes, with the original
archive size also shown. FFmpeg decoding uses output timestamps relative to
reported media duration, not a literal byte count. The progress bar resets
at each stage and on CPU fallback. Unknown durations show indeterminate
progress. Speed and stage ETA are approximate and do not include subsequent
stages. Hardware fallback reasons are shown when available; GPU assignment
is not a GPU utilisation measurement. Workers publish bounded, atomic,
run/assignment-specific sidecar snapshots without writing to SQLite or
blocking the decoder. Very fast files may finish between UI polls.

NVIDIA downloads now request the single native NVDEC pixel format matching
the probed stream (e.g. NV12 for ordinary 8-bit 4:2:0). Unknown formats and
failed hardware checks still use software fallback. Saved results are
preserved; use a fresh full check to exercise the corrected hardware path.

## Per-run hardware decoding and empty markers (v0.1.7)

Use **Integrity → Start a check** to queue any scan or resume mode with
CPU only, Intel VAAPI, NVIDIA CUDA/NVDEC, or both. The selection is captured
in the submitted task, not a global preference. Quick readability scans do
not use GPUs. Existing Stash Settings → Tasks buttons still use software.
The default devices are `/dev/dri/renderD128` for Intel and CUDA device
index `0` for NVIDIA (not the DRM render node); override them in plugin
settings if needed. The selected devices must actually be accessible to
the Stash process with FFmpeg hardware acceleration support and drivers.
An unavailable device is logged and the scan uses the other selected
device or software. There is no automatic switch to an unselected GPU.

Both mode allows up to one video worker per selected GPU, with the parent
also handling non-video files and the separate Stash index worker. The
parent alone commits media results. Hardware decoder failures, unsupported
profiles or timeouts fall back to software; each attempt has the configured
timeout. All bytes are still read, audio uses software, and video files
with multiple video streams or attached pictures use software. By default hardware
frame download is required for an accelerated result and may itself limit
throughput; v0.1.13 adds an experimental resident mode. An assigned device in progress is not a live utilization meter;
software fallback may be running on that worker. Hardware-only passes
(DECODE_OK_VAAPI / DECODE_OK_CUDA / DECODE_OK_QSV) are distinct from strict software passes,
do not apply Passed tags or clear existing tags, and can be reused on later
accelerated scans. CPU-only scans recheck hardware-only passes. Unchanged
software passes are reusable in any mode. Fresh full scans ignore cached
results. Hardware decoding may conceal corruption differently from software;
use CPU-only verification for stricter review. No GPU is required.

Empty files matching the **Ignored empty marker filenames** patterns
(default `.nogallery;.nomedia;.DS_Store;Thumbs.db`) are classified as IGNORED_MARKER only if they are non-media regular
files. Empty recognized media, missing and unreadable files remain flagged.
Patterns are semicolon-separated basename globs, case-sensitive; do not
use a broad pattern such as `*` unless intentional. A nonmatching pattern
disables exceptions. Run **Reclassify markers and torrent placeholders** (or the equivalent
in Submit a check) to update existing empty-file findings and reports
without enumerating or reading media. This job uses the normal Stash task
queue and scan lock, so run it after any active integrity scan. It does
not delete, change or acknowledge files. Existing inventories remain intact.

### qBittorrent placeholders (v0.1.19)

Files ending in `.!qB` (case-insensitive) are classified as
**Empty torrent placeholder** (zero bytes) or **Incomplete torrent download**
(nonempty and readable). These are filename-based classifications, not
confirmation of download activity or the state of the underlying media.
They are excluded from Needs review and Priority review, and remain visible
in All checked files and the clickable Torrent placeholders / downloads
filter. Unreadable, missing and changed paths still need review. Nonempty
placeholders receive the usual full-file readability check on new scans.

Run **Reclassify markers and torrent placeholders** after the active scan
ends to reinterpret existing empty and previously byte-readable results
in both scan modes without reading media or rebuilding the inventory.
Existing accessibility errors are preserved. This uses stored metadata,
so it does not establish whether an old placeholder still exists.
No files are deleted, renamed, repaired, or marked manually reviewed.

## Select cross-check coverage per run (v0.1.8)

The **Integrity → Start a check** panel defaults to **Archive-aware — physical
Stash files**. This uses Stash v0.32's `findFiles` API with
`FileFilterType.zip_file: {modifier: IS_NULL}` at the database level, scoped
to the configured scan roots. Only physical file records are fetched, including
ZIP/CBZ files, loose media and other records; individual archive member entries
are never paged through. A file record is not proof of a scene/image association.
The results show indexed file IDs, not direct scene/image links. Missing indexed
physical paths are still reconciled, and unindexed results refer to file
records, not scene/image objects. Full checks still read the archive and
validate its members' CRC without extracting; they do not decode the individual
images. Quick checks only read bytes, as before.

Other selectable modes:

- **Full** — original scene and image object index (including ZIP members),
  direct object links and optional tagging.
- **Scenes only** — only scene entries, no image queries. Unmatched paths are
  shown as unknown, not unindexed.
- **Filesystem only** — no Stash index calls other than obtaining plugin
  configuration. No missing indexed-only paths or unindexed determinations.
  Physical files are still checked and existing results can be reused.

The native Stash task buttons continue to default to full object coverage for
backward compatibility. To switch cross-check mode without rebuilding the
filesystem inventory, choose **reuse inventory, refresh Stash index**, then
select the desired scope. If selecting filesystem only, **fast resume** also
works using the completed filesystem inventory alone. A fast resume that
reuses an index requires a completed snapshot of the same scope and roots.
Refreshing/changing the scope replaces the prior index snapshot for that scan
mode; it does not delete independent media verification results. A full object
cross-check is required for both automatic and explicit Stash tagging.
The progress panel differentiates file records and object counts, shows overall
object progress when both totals are available, and records unique indexed
paths and indexed-only paths once the cross-check finishes.

The file filter and query fields are supported by the Stash v0.32.0 schema and
SQLite implementation. Server response or filtering failures mark the index
incomplete without falling back to the slow full member query. The archive-aware
query was exercised against a mock API; actual performance depends on the live
Stash database.

## Review results in Stash

From v0.1.2, open **Integrity** in the top navigation, or **Media integrity results**
under Settings → Tools. You can also open the local route `/plugin/media-integrity`.
Select Full or Quick, view the latest checkpoint totals and status breakdown, and
filter for flagged, all, unindexed or individual results. Search by path, page
through results, and open linked Stash scenes or images. A row can display up
to five indexed links; large multi-image archives may have more.

From v0.1.3, results have compact expandable diagnostics, sortable columns
(via the Sort by selector), and a DVD structure filter and folder grouping for
flagged VOBs in VIDEO_TS folders. Timestamp-only diagnostics are identified
conservatively from the saved diagnostic text; mixed or truncated messages
remain decoder diagnostics. Grouping is for review, not DVD-aware decoding,
and does not establish whether a disc is damaged.

Use **Mark reviewed** to acknowledge an individual finding and **Reopen** to
return it to Needs review. All flagged and Reviewed remain independently
filterable. Acknowledgements are stored separately per scan mode and check
identity; unchanged, reused results retain them, while new checks invalidate
them. Changes to files become visible on the next scan, not immediately.
The recorded status, CSV reports and optional tagging rules are unchanged.
Acknowledging or reopening performs only a short SQLite write; no media,
catalogue entries or tags are changed.

### Expandable folder integrity summary (v0.1.17)

Open **Folder integrity summary** on the results page to see each configured
scan root and expand it one directory level at a time. Each row shows the
number and total logical size of recorded files in that subtree, strict
flagged findings, unreviewed findings and the flagged percentage. Sort
siblings by name, number flagged or flagged percentage. Click a folder
name or **Filter** to scope the existing results, status selections and
bulk review to that exact directory and descendants, not a path substring.

The tree is read-only and aggregates the current SQLite checkpoint using its
existing path index. It does not walk the filesystem, rerun validation or
require a database migration. Expanding a large folder may take a moment;
child pages are limited to 100 directories. Counts are not automatically
refreshed: use **Refresh folder counts** to reload the tree (collapsing
expanded branches). During an incomplete scan the tree reflects only
recorded results, not the integrity of files that have yet to be checked.
Acknowledging a finding changes unreviewed counts, not the flagged rate.

### Clickable results filters (v0.1.16)

The Files recorded, Needs review, Reviewed, All flagged, Ignored markers and
unindexed-media cards act as scope filters. Click an active scope again to
return to All checked files. The Files recorded card also clears result-type
selections. Unindexed filtering is disabled until applicable index coverage is
complete. Bytes recorded, Newly checked and Reused remain informational
totals; older saved checkpoints do not record exact per-file reuse membership.

Result-type badges are independently toggleable: selecting multiple statuses
matches any of them, intersected with the Show scope, path search and DVD
folder. Clicking an active badge removes it; **Clear result types** removes
all status restrictions. Counts on the cards and badges are the whole scan,
not the current filtered page. The independent **Hide reviewed** checkbox
also works with All checked files, All flagged or other scopes; Needs review
and Priority review always hide acknowledged findings.

Changing filters resets pagination and selected rows. Bulk all-matching
review/reopen actions in the Needs review/Reviewed scopes use the same
selected statuses and still require confirmation of the matching count.

### Open media for manual review (v0.1.15)

Click **Open media** beside a flagged video or image. The dialog stays on the
results page. It looks up the current exact path in Stash and uses the native
original-media endpoint only if the matching scene/image has exactly one
file. Multi-file objects are not assumed to have the selected file as their
primary file. Video playback depends on browser codec support; **Open in
Stash** opens the native player in another tab when available.

Unindexed raster images up to 8 MiB can be read via the authenticated plugin
operation, with format detection from the header (JPEG, PNG, WebP, GIF, BMP).
The operation checks the current finding token, saved roots, file signature,
regular-file type and rejects symlink descendants. It does not expose a new
file-server route. Unsupported/large images or unindexed videos use the
desktop fallback. A browser cannot reliably launch arbitrary desktop players;
copy the path into your preferred application. Configure **Desktop path
mappings** with semicolon-separated container=desktop prefixes, e.g.
`/data=Z:/data;/pics=P:/pictures`. Longest matching prefix wins. Without
mappings, the container path is shown instead.

Opening media does not acknowledge a finding, modify media or add catalog
records. **Mark reviewed** is an explicit separate action.

### Tolerant second pass (v0.1.14)

After a complete full check, use **Queue second pass** in the results panel
(or the corresponding Stash task). This checks videos with strict
decode/probe findings, timeouts or unsupported-media findings, plus flagged
ZIP/CBZ archives (v0.1.18). It does not
enumerate or cross-check the library again. It uses a single software
decoder, checks each primary video and audio stream separately with FFmpeg's
normal error recovery, and measures decoded duration and available frame
counts. The configured per-stream decode timeout applies.

- **Tolerant decode completed:** output reached the expected end; errors may
  still have been concealed or frames lost. This is not a clean strict pass.
- **Second pass failed:** decoding failed or output stopped substantially
  early. Prioritise manual review.
- **Inconclusive:** validation could not establish completion, e.g. unknown
  duration, unsupported decoder, timeout, changed file or standalone DVD VOB.
- **Pending:** no second-pass result matching the current strict finding.

**Priority review** excludes only unacknowledged findings with a completed
tolerant decode or completed archive CRC validation. **Needs review** and **All flagged** still show original
findings. No files, strict results, tags or manual acknowledgements are
modified. Results are saved separately; rerunning the task skips findings
already checked against the same strict result. New strict findings invalidate
old second-pass results. The separate `full-second-pass.csv` report contains
second-pass diagnostics. Refresh results for the latest classifications.

### Archive second pass (v0.1.18)

The first pass is unchanged: archives over 100,000 members or 10 GiB of
declared expanded data are flagged, and validation stops on the first
member error. The second pass checks flagged ZIP/CBZ archives with **no
member-count or expanded-size limit**. It reads each member in bounded
chunks, verifies CRC and length, and continues past individual failures.
Nothing is extracted or repaired. Very large archives can require
substantial CPU time, I/O and central-directory memory.

- **Archive CRC verified:** every listed member passed (including directory
  entries). This is not image-content validation.
- **Second pass failed:** one or more members failed, or the ZIP directory
  could not be read as ZIP.
- **Inconclusive:** encrypted/unsupported entries or other read problems
  prevented full validation.

Expand a row's second-pass detail for counts and paginated failed/unverified
member diagnostics. The separate `full-second-pass-archive-members.csv`
contains member-level exceptions. Original archive flags and manual review
status stay intact; only complete second-pass results leave Priority review.
If interrupted, completed archive results are reused and the unfinished
archive starts again on the next second pass.

### Bulk review and direct pagination (v0.1.8)

Select reviewable rows with the checkboxes or **Select page**. Selections
remain active when changing page, and are cleared when changing scan mode,
filter, path search or DVD group. Mark selected reviewed or reopen selected;
a confirmation is required. Selected operations are sent in batches of
250 and check the saved result token for every finding. Changed results
are skipped, and the UI reports the number updated.

With **Needs review** or **Reviewed** selected, the optional **all matching**
action applies to the current search (up to 10,000 findings). Confirmation
captures the current run and matching count; the backend rejects stale counts
or changed runs. This intentionally acknowledges all matching findings, not
only the visible page. For larger sets, narrow the path search. These actions
modify only the local review acknowledgement table, never the files, scanner
results or Stash tags.

Choose 25, 50, 100, 250 or 500 rows per page; use First, Previous, direct page
number, Next or Last at either end of the table.

### Live scan progress

From v0.1.4, the Integrity page automatically polls a compact checkpoint every
10 seconds. It displays discovery and Stash index phases before the total is
known, then processed, newly checked, reused and remaining file counts,
flagged results, current file and elapsed time. The byte counts represent the
logical sizes of completed files, not actual disk I/O or verified byte counts.
The file-count ETA starts after 10 completed files and 30 seconds of checking;
mixed file sizes and reused results can make it inaccurate. The selected scan
mode has its own progress; the page offers a shortcut if the other mode is
running. A scan-specific OS lock distinguishes active and interrupted runs.
Older scans have no detailed progress; their existing results remain intact.
If upgrading while a scan is running, wait until that scan stops or finishes,
then resume with the new version to populate the panel.

From v0.1.9, current media paths and assigned GPU workers appear directly under media progress, above the separate Stash index section.

Progress refresh does not reload the results table or discard expanded details.
Refresh results manually when you want to see additional findings. The view reads only committed SQLite
checkpoints in a short read-only transaction; it does not acquire the scan's
exclusive lock, queue another Stash job, read media bytes, modify tags or delete
anything. The UI labels incomplete scans (running or interrupted) and avoids
reporting unindexed media until the index cross-check is complete. This is a
latest-run view per scan mode, not a historical archive of all scan runs.
The existing CSV reports remain available. Upgrade the plugin after any current
scan finishes and reload Stash's web page to pick up the new UI assets. Existing
checkpoints do not need to be rebuilt.

## Reporting

Reports and the private SQLite checkpoint are stored under `<Stash config directory>/media-integrity/`, outside the plugin package so plugin updates do not delete them. In a typical container with `/config` mounted, this is `/config/media-integrity/`.

- `full-summary.txt`, `quick-summary.txt`
- `full-all-files.csv`, `quick-all-files.csv`
- `full-needs-review.csv`, `quick-needs-review.csv`
- `full-unindexed-media.csv`, `quick-unindexed-media.csv`
- `full-walk-errors.csv`, `quick-walk-errors.csv` (written after enumeration)
- `integrity.sqlite3` (do not delete if you want to resume)

Reports identify indexed scene/image files, missing indexed files, unsupported formats, zero-byte files, and filesystem or decode errors. A video/image not linked to a scene/image is not necessarily corrupt; it may be deliberately excluded from the Stash index. ZIP/CBZ galleries get CRC checks without extraction (individual gallery images are not fully decoded). Other file types are byte-read only. Symlinks and special files are skipped.

## Tags (opt-in)

By default, validation only writes local reports and does **not** modify the catalog. Use Apply integrity review tags to apply findings after inspecting the reports. Enable Apply review tags after full scan if desired. Passed tags are separately opt-in.

The plugin uses only the following exact tag names:

- Media Integrity: Suspected Corrupt
- Media Integrity: Unreadable
- Media Integrity: Missing File
- Media Integrity: Empty File
- Media Integrity: Review Required
- Media Integrity: Passed (optional)

For objects with several files, the worst current verified result wins. Objects whose files are outside the scan, changed after scanning, or have only CRC/byte-readable results are left unchanged unless a real review flag applies. Only the plugin's reserved tags are added or removed, via Stash's bulk additive/removal API; unrelated tags are preserved. If a previously flagged file is repaired and fully passes, stale integrity tags are removed. No files, scenes, images, or user tags are destroyed.

## Limitations and privacy

Strict FFmpeg errors or inconsistent durations prompt manual review and are not proof of corruption. Special image formats may not be supported by the installed decoder. Subtitles, attachments, image metadata, multipage/RAW content and all gallery members are not fully validated. No decoder can guarantee detection of all silent corruption without a trusted checksum baseline. A quick scan can miss damage inside otherwise readable files. Review flagged files manually before deleting or replacing anything.

The plugin uses the local Stash API for configuration, index cross-check and optional tags. Its FFmpeg invocations restrict input protocols to local file/pipe. Nothing is uploaded; do not commit reports, database files, or private configuration into a public repository.

## Testing

The repository's tests use generated test media and a mock Stash API, not a live library. Test against a small isolated folder before a large production scan.


### Resilient index checks (v0.1.20)

Temporary read-only Stash index request failures (HTTP 408, 425, 429, 500,
502, 503, 504, transport or invalid JSON) retry up to five times, with
2, 4, 8, 16 and 32 second delays. Authentication and GraphQL application
errors are not retried blindly. HTTP status, retry activity and final
failure reason appear in the index progress panel.

Starting in v0.1.23, index tasks discover Stash's configured API key using
the authenticated local GraphQL configuration endpoint, verify the key
without a cookie, and use it for the index cross-check. This avoids session
expiry on long checks. If no usable key is available, the plugin retains
the original session authentication. Credentials are kept in process
memory or the private index-worker stdin pipe only; never in plugin
settings, reports, checkpoints or logs. No new API key setting is needed.
Existing checkpoints remain compatible.

Index pages of 500 entries are committed atomically with their page
number, count and boundary digest. After an interrupted scan, choose
**Full/Quick — resume index only** to reuse the compatible checkpoint
for the saved run, scope and roots. A changed count or boundary requires
an explicit restart. Stash's offset-based API has no transactional
snapshot; changes elsewhere in the catalog with the same count can
still evade boundary verification. Avoid concurrent catalog changes
where possible; restart the index for the freshest coverage.

Pre-v0.1.20 saved index checkpoints lack the page digest and require a
one-time **Full/Quick — restart index only**. This rebuilds index links
without walking folders or reading media, keeping existing integrity
results and manual review acknowledgements. Index-only tasks use the
saved scan scope and roots; they cannot change scope. Newly discovered
indexed paths without media records remain pending. Use the appropriate
fast resume to check those paths, including missing files, and any
unfinished or changed physical files. Index completion alone does not
imply all media files have been validated. Run index-only maintenance
after the active media scan stops or completes.


### File-type progress (v0.1.21)

The media progress panel displays found, processed, newly checked, reused
and to-do counts with a progress indicator for videos, ZIP/CBZ archives,
images, audio, other files and the total. Each physical path is counted
once; archive members are not counted individually. Processed includes
flagged files and reused results. Counts are provisional until discovery
finishes, and additional indexed-only paths are added at reconciliation.

New scans maintain the breakdown in their ordinary checkpoints, so
auto-refresh does not scan the inventory or media again. Older scans
can use **Calculate file-type totals** (and Refresh file-type totals)
to count their saved inventory and results on demand, without opening
media or enumerating folders. Their per-type new-versus-reused split is
not recoverable and is displayed as unknown. The calculation can take
time for a very large inventory. Index-only refresh also updates found
counts from the merged path set without modifying media results.

### Compact progress layout (v0.1.25)

The main scan totals and running settings use responsive grids. On wide
screens, the five worker cards fit side by side; narrower screens reflow.
Worker headings and status badges stay on one line. Folder paths and
filenames each occupy a single line with independent ellipses, and hovering
or focusing the path shows the complete path without resizing the card.
The adaptive worker has a shorter card heading, with assignment details
in its status tooltip. Idle cards remain compact. These are display-only
changes: scan scheduling, stored results and validation behavior are unchanged.

### Development: background integrity checks and exact continuation

The Integrity page defaults to running full/quick checks in a detached process
inside the existing Stash container. Uncheck **Run in background** to use the
original Stash task queue. Maintenance, index-only and second-pass tasks still
use the native queue. Background execution does not require a separate
container; it needs Linux and Python with pidfd support for safe Pause/Stop.
The short plugin operation transfers the exclusive scan lock to the runner.
The configured Stash API key, if available, is passed through stdin, not written
to a file. The runner's private status and latest log live in
`<config>/media-integrity/background.json` and `background.log`.

**Pause check** and **Stop check** both release processing resources and keep
committed file results; the current unfinished assignments restart from the
beginning of those files. Pause labels the checkpoint as paused; Stop labels
it interrupted. Neither generates CSVs on interruption. Use the existing export
task if a partial CSV is needed. The review table is loaded explicitly via
**Load results**; progress and continuation do not require review calculations.

**Continue check** keeps the original scan ID and inventory; SQL selects only
paths without committed results for that run. It preserves acknowledgements,
counts and timestamps of finished files rather than stat'ing each saved path.
Only the latest unfinished scan with a fully prepared separate physical
inventory and consistent checkpoint can use this mode. It also works with
compatible stopped 0.1.25 checkpoints. If interrupted during enumeration,
use regular resume. New checkpoints reject changes to validation configuration.
Old checkpoints did not store every configuration setting, so use ordinary
resume if these settings changed. Continue is not a rescan: new, removed or
changed previously completed files are not detected until regular discovery and
signature checking. A normal scan remains recommended periodically.

A compatible unfinished Stash index checkpoint resumes in parallel; a changed
count or boundary fails the index safely, without stopping physical checks.
Concurrent Stash catalog changes can invalidate pagination and same-count
changes cannot be fully detected. Index associations are a snapshot, not a
transactionally consistent live view. Refresh the index after catalog changes;
automatic tagging is disabled for background and exact continuation runs.
Container stops interrupt the runner; no automatic restart is scheduled.

### Development: scan and results workspaces

The Scan tab manages check settings, progress and workers. The Results tab is
loaded only when opened, with its mode, filters, sort and page kept when switching
tabs. A running check remains visible in the Results header without repeating
the per-worker progress. Incremental, retry and fresh checks are selected in one
check-type control; advanced discovery remains separate.

Results support clickable path, size, result, Stash ID and last-checked headings.
The Stash index filter distinguishes found, confirmed not indexed, unknown
(incomplete or skipped index), and indexed missing paths. File type is a
separate combinable filter. More filters accepts exact Stash ID and an inclusive
UTC last-checked date range; ID searches match the displayed association type
(file, scene or image). Filtering and sorting happen before SQLite pagination.
Whole-filter bulk acknowledgements are deliberately unavailable when these
additional filters are selected; selected individual findings can still be
acknowledged safely.

This UI stage does not change the existing result membership or delete records.
Full and quick results currently still have independent latest-run views.
A subsequent catalogue migration should preserve previous results across runs
and cross-check types, keep newer file signatures separate from prior decode
outcomes, and confirm disappearance only after successful discovery/index
coverage for the relevant roots. No deletion retention policy is implemented
in this stage.
