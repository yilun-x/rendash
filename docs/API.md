# Rendash HTTP API v1

Send `Authorization: Bearer <token>`. When **Trust this LAN** is enabled,
`Authorization: Bearer Rendash-LAN-v1` is accepted only on the LAN listener
from its configured private subnet. That marker is public and does not grant
access on the Tailscale listener. Request/response JSON is UTF-8.
Control bodies are limited to 16 KiB. Uploads require one Content-Length and no
Transfer-Encoding. Errors are `{"error":"human-readable explanation"}` with
400/401/403/404/409/411/413/416/422/500/503/507 as appropriate. No CORS. IPv4 transport.

| Method | Route | Purpose |
| --- | --- | --- |
| GET | `/v1/health` | Authenticated status, API version, Blender version, detected GPUs, upload limit |
| POST | `/v1/outputs/check` | Validate a location ID and relative project subfolder, probe write access and return the parent path |
| GET | `/v1/jobs` | Persisted jobs, newest first |
| POST | `/v1/jobs` | Create an uncommitted Preparing job |
| GET | `/v1/jobs/{id}` | One job's status, progress, errors, selected devices |
| PUT | `/v1/jobs/{id}/upload` | Stream a ZIP; requires `X-Content-SHA256` |
| POST | `/v1/jobs/{id}/commit` | JSON `{}`; idempotently enter Queued after upload |
| POST | `/v1/jobs/{id}/cancel` | JSON `{}`; stop queued/preparing/active work |
| GET | `/v1/jobs/{id}/logs` | JSON `text`, last 256 KiB of Blender stdout/stderr |
| GET | `/v1/jobs/{id}/files` | JSON `files`: name/size, available only after render stops |
| GET | `/v1/jobs/{id}/files/{name}` | Download one result; path-encode filename |
| GET | `/v1/jobs/{id}/archive` | Stream all results as ZIP; terminal jobs only |

Create body example:

```json
{
  "name": "Product shot",
  "kind": "STILL",
  "device": "GPU",
  "frame": 1,
  "frame_start": 1,
  "frame_end": 250,
  "frame_step": 1
}
```

Kinds: STILL/ANIMATION. Devices: PROJECT/GPU/CPU. All frame values are integers;
step is positive; inclusive end must be at or after start. At most 100,000 frames.
GPU backend is a node setting, not a client command. IDs are 32 lowercase hex chars.

From 0.3.0, health includes `output_locations` with an ID, display label and
absolute node path for each locally configured root. Send `output_location`
(default ID `default`) and optional `output_subfolder` to the check route and
then to job creation. The node reserves a numbered directory exclusively at
creation and returns its absolute `output_path`. Omitting both fields from
job creation retains the original task-local workflow. Existing jobs retain
their original paths. New jobs report `saved_frames`, `total_frames` and,
during rendering, `current_frame`. File transfers remain explicit.

Health advertises `package_schemas: [1,2]`. Schema 1 ZIP members must be exactly
`project.blend` (uncompressed Blender file header) and `manifest.json`.
Schema 2 adds `assets: [{"path": "assets/image000000/frame0001.png", "size": 123,
"sha256": "64 lowercase hex characters"}, ...]` to the manifest. Only these exact
declared assets are accepted. Asset names must match
`assets/image[0-9]{6}/(frame[0-9]+|movie)\.[a-z0-9]{1,10}`. At most 100,000 assets
and a 32 MiB manifest are allowed, within the node's total expanded size limit.
Asset sizes and SHA-256 are checked during streamed extraction into a temporary
directory before publishing the project. Duplicate names, undeclared members,
unsafe paths, symlinks, encrypted members, oversized expansion and corrupt CRCs
fail. Render-time external references must resolve to declared job-local assets.
Old nodes continue to accept static packed schema 1 projects; an external media
submission detects an old node and asks for an update before creating a task.
The project is fully received and SHA-256 verified before the upload is accepted;
validation/unpacking happens at Preparing after commit. A submitted malformed
package becomes Failed with its validation error.

State path: Preparing (upload) → Queued → Preparing (validation) → Rendering →
Completed/Failed. Cancelling a running render first requests termination, then
becomes Cancelled after process exit. Progress is completed frames / total frames;
Cycles sample lines appear in detail. Device entries report the selected Cycles
compute devices; these are not hardware utilization telemetry.

On restart, Queued work resumes. See recovery below for committed Preparing/Rendering work. Uncommitted uploaded jobs can be committed again. A legacy single-stream `upload.part` is removed.
Uploads cannot replace an already committed job. Incomplete uncommitted jobs should
be cancelled by ID; v0.1 does not expire or delete them automatically.


Nodes from 0.3.1 advertise `upload_chunk_bytes` in health. Send successive
`PUT /v1/jobs/{id}/upload-chunk` requests with Content-Length, X-Upload-Size,
X-Upload-Offset, X-Content-SHA256 (whole package) and X-Chunk-SHA256. Each reply
contains the confirmed byte offset. Replaying an acknowledged chunk of the same
package leaves the offset unchanged. Then POST {} to `verify-upload` on that job
before commit. A successful verification can be confirmed with GET on the job.
The original single PUT route remains available.

## 0.4 recovery extensions

All routes below inherit the existing token and trusted-LAN checks. Node authorization grants access to all jobs and snapshots on that node. There are no per-project accounts. No endpoint accepts a local filesystem path as a snapshot reference.

- Health includes the stable data-directory identifier `node_id`, `cache_limit` in bytes and `capabilities` containing `request_id`, `snapshots`, `frame_recovery`, `range_download`. The client checks the original address, port and identity before recovery. A node ID supplements authentication.
- POST `/v1/jobs` optionally accepts `request_id` (32 lowercase hex digits), `package_size` and `package_sha256`. Resend identical JSON values with the same ID to retrieve the same job and folder, including after a node restart. A changed request returns 409. Keep job history throughout retries. POST `/v1/requests/{request_id}/cancel` with `{}` cancels ambiguous creates and blocks late arrival of a cancelled request.
- GET `/v1/jobs/{id}` returns `request_id`, package identity when supplied, `upload_total`, `upload_sha256` and `upload_offset` once chunks start. Offset is the confirmed byte count, initially zero. Check identity, size and digest before seeking. A full offset still requires verify-upload unless `uploaded` is true. If `committed` is true, track the job. Extra bytes after the last durable checkpoint are truncated at restart. Corrupt checkpoints require attention.
- After extraction, `snapshot_id` is an opaque node-issued reference. `content_sha256` covers the blend hash and sorted asset names, sizes and hashes. POST a new job with `snapshot_id`, range options and a new request ID. It is already uploaded and needs only commit. The node verifies the unpacked content and media requirements before rendering. A missing snapshot requires a fresh upload. Ordinary submissions always upload and never infer snapshot identity from a path or filename.
- GET `/v1/snapshots` returns `snapshots` with `id`, `sha256`, `name`, `size` and `in_use`. POST `/v1/snapshots/{id}/remove` with `{}` removes an idle snapshot and disables reuse and repair for dependents. A busy snapshot returns 409. The optional node setting `max_cache_bytes` limits published unpacked snapshots. Staging, uncommitted ZIPs, job history and output images require additional space.
- POST `/v1/jobs/{id}/verify-frames` or `/v1/jobs/{id}/repair` with `{}` on a stopped 0.4 job returns job metadata and `missing_frames`. Repair can queue the same job if the snapshot or validated archive is available. Cancelled jobs cannot be restarted. `saved_frames` describes published images during rendering. `verified_frames` is the count from the last scan. `current_frame` is relevant only during rendering. An interrupted 0.4 job is requeued, rescanned and given only missing frame numbers. Legacy interrupted jobs without verifiable state fail closed. `cancel_requested` survives restart.
- GET `/v1/jobs/{id}/files` returns `name`, `size`, `sha256` after rendering stops. An active job's empty list has no progress meaning. GET `/v1/jobs/{id}/files/{name}` provides `Accept-Ranges: bytes`, a quoted SHA-256 ETag and a length. Single `Range: bytes=N-` or `bytes=N-M` requests may include `If-Range`. Validate 206, starting offset, end, total, length and ETag before appending. A stale validator returns a full 200. An invalid range returns 416. Never append either response to an existing partial. Verify SHA-256 before publishing. The on-demand archive is a whole 200 response without resumption.
- Legacy clients can still upload, commit, list and download through v1. On older servers with no capabilities, the add-on retains the original routes and hides the recovery controls. Lost create responses on those servers require manual inspection.
