# Validation and workstation acceptance

## Local evidence — 2026-10-18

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

## Required Windows 11 / NVIDIA hardware acceptance

Use this checklist to verify the workflow on the intended render workstation:

1. Install the ZIP in the same Blender version on Mac and Windows; confirm the
   English sidebar, preferences and result preview display correctly.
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
   Interrupt a chunked upload and verify that it resumes from confirmed bytes. Check that rendering starts after verification and commit.
8. Restart the Windows node during an active render and with another task queued.
   Confirm the first reports Failed with a restart reason and the second completes.
9. Enable Start at login, restart Windows and sign in. Confirm automatic availability
   and that the data-directory lock prevents duplicate render workers.
10. Exercise realistic scene sizes (including ZIP64 >4 GiB), low disk space, a long
    animation, sleep/wake, firewall timeouts and Tailscale reconnection. Confirm
    actionable errors and bounded transfer memory.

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

## 0.3.1 checks

Blender 5.3 on macOS submitted a 64.6 MiB test package to a Windows 11 node using
Tailscale. The node verified the package and accepted the job. The submitting
Blender process exited, and the Windows node completed two frames using a
GeForce RTX 4070 Ti SUPER with OptiX. Both PNGs were reported saved on Windows
and downloaded and checked on macOS.
