# Rendash HTTP API v1

Send `Authorization: Bearer <token>`. When **Trust this LAN** is enabled,
`Authorization: Bearer Rendash-LAN-v1` is accepted only on the LAN listener
from its configured private subnet. That marker is public and does not grant
access on the Tailscale listener. Request/response JSON is UTF-8.
Control bodies are limited to 16 KiB. Uploads require one Content-Length and no
Transfer-Encoding. Errors are `{"error":"human-readable explanation"}` with
400/401/403/404/409/411/413/500/503/507 as appropriate. No CORS. IPv4 transport.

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

On restart, Queued work is resumed. Committed Preparing/Rendering work becomes
Failed; uncommitted uploaded jobs can be committed again. `upload.part` is removed.
Uploads cannot replace an already committed job. Incomplete uncommitted jobs should
be cancelled by ID; v0.1 does not expire or delete them automatically.


Nodes from 0.3.1 advertise `upload_chunk_bytes` in health. Send successive
`PUT /v1/jobs/{id}/upload-chunk` requests with Content-Length, X-Upload-Size,
X-Upload-Offset, X-Content-SHA256 (whole package) and X-Chunk-SHA256. Each reply
contains the confirmed byte offset. Replaying an acknowledged chunk of the same
package leaves the offset unchanged. Then POST {} to `verify-upload` on that job
before commit. A successful verification can be confirmed with GET on the job.
The original single PUT route remains available.
