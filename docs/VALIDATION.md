# Validation and workstation acceptance

## 0.4.1 Windows tray and sign-in checks

A Windows 11 workstation was upgraded from 0.4.0. Configuration and job history were preserved. Each check started with the node stopped.

| Launch path | Time to online | Tray instances | New visible console windows observed |
|---|---:|---:|---:|
| Desktop shortcut to Rendash.exe | 3.80 s | 1 | 0 |
| Saved Windows sign-in command | 4.05 s | 1 | 0 |

These timings are from one PC. Window sampling may miss very brief flashes. We ran the saved sign-in command in an existing session. A full reboot and fresh sign-in remain untested.

We opened the dashboard with one click, checked the right-click menu and closed the dashboard and test terminal. After disconnecting Remote Desktop, a Mac still reached the node over Tailscale and retrieved the job list. The node reported Blender 5.3 and an NVIDIA RTX GPU with OptiX.

The local regression suite passed 90 checks, including 14 Blender integration tests. The 4K render below was performed on 0.4.0.

## Windows workstation test — 2026-12-18

We updated a Windows render node from 0.3.1 to 0.4.0 and verified that its configuration and existing job history remained intact. The Mac used a separate Blender 5.3.0 profile with the 0.4.0 add-on and its existing Tailscale pairing. The Windows host ran Blender 5.3.0 with Cycles and NVIDIA OptiX.

| Test | Observed result |
|---|---|
| Submit an original animated scene from Blender | 5,879,594 project bytes uploaded for frames 1–2 |
| Queue frame 3 through Render more frames | Same snapshot, second output folder and zero additional project bytes |
| Verify, download and decode | Three 3840 × 2160 PNG images matched the node's SHA-256 digests and opened in Blender |
| Device selection | Blender reported GeForce RTX 4070 Ti SUPER with OptiX for both jobs |

The test used the registered Blender operators. It measured device selection and rendered output. There was no independent utilization measurement. A physical Windows reboot, a forced disruption of the workstation network and a production-length render were outside this run. See the isolated interruption tests below.

## Recovery acceptance — 2026-12-14

Rendash add-on 0.4.0 and node 0.4.0, HTTP v1, macOS, Python 3.14.2 and Blender 5.3.0. The tests use temporary preferences and storage, loopback HTTP and a generated 32 × 32 Cycles CPU scene. Network failures are injected inside the test server. A restricted test process avoided reading unrelated external volumes during Blender startup. This local run used a simulated network. The separate workstation run above covers a real Tailscale connection.

Run `python3 tools/build.py`, then `python3 -m unittest discover -s tests -v`. Set `RENDASH_BLENDER` to the Blender executable to include the integration tests. The compatibility check needs the original archives in the parent workspace's dist folder. The Blender tests invoke the same registered operators used by the sidebar in background mode. They do not test the visual layout or click through the Windows installer.

The full local run passed all 80 tests, including 14 Blender checks, with zero failures or skips. Running without Blender skips those 14 by design. The revised interruption fixture and operator checks also passed separately.

The original upload path started again at zero after a confirmed 331,350,016-byte checkpoint. The node rejected the offset. A second create could allocate another job. The following checks use fresh jobs and no production media or saved credentials.

| Check | Local evidence |
|---|---|
| 01 | A fresh 351,281,902-byte ZIP stopped after 79 × 4 MiB. Five failed attempts in the protocol test and six in the operator test. The recovered job accepted exactly five successful chunk requests totaling 19,931,886 bytes. Same job, original folder, full SHA-256 verified. Counts exclude HTTP headers and failed attempts. |
| 02 | Separate Blender processes submitted and resumed the same saved transfer across a node restart. Test padding was a generated, declared media member. Bad or missing packages and short checkpoints were rejected. Unconfirmed tails were discarded. |
| 03 | Lost responses after create, chunk persistence, verification and commit left one job, one folder and one queue entry. A conflicting request was refused. |
| 04 | Independent synthetic asset test measured 515, 0, 0 and 0 project bytes. A changed texture changed the content digest. In Blender the four ranges 70–105, 384–426, 549–560 and 759–766 produced 36, 43, 12 and 8 verified PNGs in `node/Renders/Render 001` through `Render 004`. The three additional ranges used no upload requests. |
| 05 | In a separate test, a temporary renderer hook stopped after image nine. The fixture terminated its renderer and exited without a clean node shutdown. Restart planned only 558, 559 and 560 in the original `node/Renders/Render 001`. SHA-256 and modification times of the first nine files stayed identical. |
| 06 | In `Render 002`, frames 1–11 with step 2, only missing 5 and truncated 9 were rendered again. Six valid images remained. Unrelated and temporary files were ignored. The damaged image was quarantined. A still at −3 produced `Render 003/frame_-00003.png`. |
| 07 | Offline pause, resume, cancellation before and after an ambiguous create, cancellation after restart and competing uploader locks were exercised. |
| 08 | Synthetic authentication, storage, unavailable output, cache budget, changed snapshot and three repeated interruptions stopped with actionable errors. An unavailable GPU was tested on the CPU host. |
| 09 | Eight files verified before interruption halfway through the ninth. Reopened transfer requested `bytes=1048576-` for file nine. All 12 matched. Stale versions, wrong ranges, full responses to a range request and missing drives were rejected. |
| 10 | Blender operators exercised submit, status, results, path copy, downloads, logs, cache, verify and repair. The 0.3.1 client with the 0.4.0 node and the 0.4.0 client with the 0.3.2 node uploaded, committed and unpacked over HTTP. Tests read old configuration and history. |
| 11 | Concurrent create attempts shared one job. Cache eviction and new references were mutually exclusive. The tests exercised renderer locking, cancellation, queue continuation and client exit. |

Evidence lives in `tests/test_recovery.py`, `tests/test_blender_integration.py`, `tests/test_compat.py` and the Blender operator fixtures. Output paths above are relative to separate disposable test folders. The suite removes these folders after each test. The original render directories are never opened. The add-on ZIP installs in isolated Blender preferences. The node ZIP is extracted, checked and started with `--help` on macOS.

## Historical evidence — 2026-10-18

Environment: macOS, Blender 4.4.0 (Apple Silicon), Python 3.14 for the node.
Tests use temporary data directories and localhost with isolated Blender preferences.

The automated suite exercises:

- Add-on register/unregister/re-enable and installation of the actual distributable ZIP.
- Actual Test Connection, Submit Render, Refresh Jobs, View Results, Download and
  View Log operators, including background resource preparation.
- A scene with a relative external image, snapshot saved to another directory,
  packed upload and real 32 × 32 Cycles CPU rendering. The external texture is
  deleted before node rendering to confirm packed-resource independence.
- Static PNG and two-frame animation; output is redirected from the project path
  into the job folder. Downloaded files have a valid PNG signature.
- Active render cancellation and continuation of the next task in the queue.
- CPU/GPU selection failure: OPTIX request fails on a machine without OPTIX.
- Continued rendering after the submitting client is discarded.
- Missing resource rejection without producing an upload package.
- Appended Smooth by Angle nodes remain intact and render after their original
  library file is deleted. Import-source weak references do not block packaging.
  A real file dependency with the same path remains visible, and actual linked
  node libraries are still rejected.
- Actual three-frame numbered sequence and MP4 texture renders after deleting
  original media. Decoded render pixels change across frames. Orphan/fake-user
  images and images in unused materials do not block submission.
- Sequence gaps and missing required end frames produce actionable preflight
  errors. Old-node media submissions stop before remote task creation.
- Schema 2 exact asset allowlist, per-asset SHA-256/size verification, duplicate
  and undeclared members, paths, symbolic links and atomic extraction failures.
- Authenticated API, rejected missing/wrong tokens, browser origins, unsafe paths,
  symlinks, malformed JSON, invalid frame options, public-IP clients and size limits.
- SHA-256 mismatch, truncated upload retry, ZIP member whitelist, duplicate entries,
  invalid project headers, oversized decompression and corrupted archive errors.
- Explicit/idempotent commit, queued cancellation, output download gating,
  serial queue continuation after a bad package, single-file and ZIP downloads.
- Restart behavior: queued/uploaded work retained; active work fails explicitly;
  incomplete temporary upload removed.

These small-scene checks do not establish Windows compatibility, NVIDIA GPU use,
large production-scene reliability, or real LAN/Tailscale behavior.

## Extended Windows 11 / NVIDIA hardware checklist

Run these checks on the intended render workstation before calling this a public
release or declaring all ten project-plan acceptance criteria met:

1. Use matching Blender versions on both computers. Install the add-on on Mac and the node on Windows. Confirm the English sidebar, preferences and result preview.
2. Install Python with Tcl/Tk. Open setup; detect the correct Blender version and
   RTX 4070 Ti SUPER; select OPTIX, a LAN/Tailscale IPv4 and writable storage.
3. Start the console node, allow the private-network firewall rule, and authenticate
   from the Mac. Test a wrong token and an unauthorized second device.
4. Submit a packed texture scene in GPU mode. Confirm the job's device field and
   render log name the expected OPTIX device. Cross-check GPU utilization in Task
   Manager/NVIDIA tools; device selection logs alone are not utilization telemetry.
5. Verify the rendered scene matches a local reference and download/preview the
   result on Mac. Repeat with EXR and a short animation image sequence.
6. Queue two scenes. Confirm one Blender process renders at a time. Cancel the
   active scene, confirm its process tree exits, and confirm the next job starts.
7. Disconnect/close the Mac after submission; reconnect and retrieve the results.
   Interrupt a test upload through a controlled proxy. Reopen Blender and verify the remaining bytes on the same job over both LAN and Tailscale.
8. Restart the Windows node during an active render and with another task queued.
   Confirm only missing frames resume in the first folder and the next queued job completes. Check digests and timestamps against a 3840 × 2160 PNG reference.
9. Enable Start at login, restart Windows and sign in. Confirm automatic availability
   and that the data-directory lock prevents duplicate render workers.
10. Exercise realistic scene sizes (including ZIP64 >4 GiB), low disk space, a long
    animation, sleep/wake, firewall timeouts and Tailscale reconnection. Confirm
    actionable errors and bounded transfer memory. Verify resume offsets for upload and download, then test rollback with a copy of the data directory.

Retain the job metadata, Blender logs and exact driver/Blender versions for any
failure. Do not include bearer tokens in issue reports.

## 0.2.0 checks — 2026-12-10

The suite ran on macOS Blender 5.3.0 with 43 tests passing. It exercised package
installation, actual add-on operators, still and animation renders, skipped
orphan textures, and explicit file and version errors. A separate multicast
test on the Mac's private interface verified discover → connect without a secret
→ create a job, then disable LAN access → HTTP 401, with token access still working.
The real Blender 5.3 add-on also discovered the local test node, connected without
a secret, submitted a scene, rendered a PNG, and downloaded and decoded it.
Windows LAN multicast across two physical devices requires a separate check.
