# Rendash

Send a Blender scene from your Mac to a Windows workstation and save the rendered images directly into a folder on the render PC. Preview or download a result from Blender whenever you need it.

[Download Rendash 0.3.1](https://github.com/yilun-x/rendash/releases/tag/v0.3.1) · [Installation](#quick-start) · [Troubleshooting](#if-something-needs-attention)

![A coral Suzanne and a metallic ring in a Rendash test scene rendered on a Windows RTX workstation](docs/images/remote-render-demo.jpg)

*Example scene submitted from macOS and rendered on a Windows RTX GPU.*

## Quick start

**You need** Blender on both computers, a shared LAN or Tailscale connection,
and Python 3.10 or newer with Tcl/Tk on Windows. Use matching Blender versions.
Mac-to-Windows rendering was verified with Blender 5.3 and a GeForce RTX 4070 Ti SUPER
using OptiX.

Install both 0.3.1 packages for the remote output folder controls and automatic retry of interrupted upload chunks. You can also build the ZIP files with `python3 tools/build.py`.

1. **Windows** · Extract `rendash-node-0.3.1.zip` to a permanent folder and open
   **Rendash Setup.cmd**. Setup looks for Blender, proposes a Tailscale or LAN address,
   and selects a supported Cycles GPU. For your own private LAN, enable **Trust this
   LAN** and click **Start node**. For Tailscale or token-protected access, leave it
   off, click **Start node**, and then **Copy pairing code** when ready.
2. **Mac** · In Blender, open **Edit → Preferences → Add-ons → Install from Disk**.
   Select `rendash-addon-0.3.1.zip`, enable **Rendash**, then open **N → Rendash**
   in the 3D Viewport. With **Trust this LAN** enabled, the sidebar discovers the
   node on the same subnet. A single discovered node connects automatically. If several appear,
   click the one you want. For code-based access, transfer the code via your private
   remote clipboard and click **Pair from Clipboard**. Rendash remembers the node.
3. **Render** · Save the project, choose **Still Image** or **Animation**, then
   click **Submit Render**. Use the scene's frame range for animation. When Rendash
   shows **Accepted · You can close Blender**, the Windows node owns the job. You can quit Blender or shut down the submitting Mac, even while the job is queued. Keep the Windows node awake and running. Reopen Blender and reconnect to see progress or saved images. Select the job and
   choose **View Results** to preview or download files.

Only the submitting computer needs the Blender add-on. After setup displays
**Ready to pair**, the window can be closed. Check **Start Rendash when I sign in**
on Windows to start it after that user signs in. Keep the extracted folder in place.

## Save on the render PC

1. In **N → Rendash**, find **Save on render PC** above **Submit Render**.
   The default location is the **Renders** folder inside the node's task storage.
   To use another drive, open Windows **Rendash Setup**, stop the idle node, then
   choose **Advanced settings → Render output folders → Add folder…**. Select an
   existing folder such as `D:\Client Work`, start the node and refresh jobs on the Mac.
2. Select the location and optionally enter a **Project subfolder**, such as
   `Film A/Shot 010`. Save your .blend file to remember the choice for this scene.
   Each submission gets its own folder such as `Film A/Shot 010/Render 001`.
3. Submit and select the job. The panel shows render progress and the number of
   images saved on the render PC. A saved frame has finished writing under its
   final filename. Use **Copy Windows Path** to copy the exact folder. **Preview**,
   **Download** and **Download All** transfer files only when you ask for them.

Output files from these jobs survive removal of their job history. Keep the
render folder and its small `.rendash-job` marker together for access from the
panel. Jobs submitted with older clients keep their original task-local outputs.

Version 0.3.1 adds verified 4 MiB upload chunks when both ends are updated. Keep Blender open during upload. After a temporary disconnect, Rendash automatically retries the current chunk and shows confirmed bytes. Rendering begins after the entire package passes its checksum check. Older nodes accept a single upload and may need the whole file again after a disconnect.

## If something needs attention

| What you see | What to do |
| --- | --- |
| Setup cannot find Blender | Install Blender or choose `blender.exe` under **Advanced settings → Browse**. |
| Node did not start | Open **Open logs** in Setup and check `launcher.log`. Check Blender's path and whether another Rendash node is using the port. |
| Mac cannot reach the node | Check for **Ready to pair** on Windows, verify both computers use the same LAN or Tailscale network, then click **Reconnect**. If the node's address changed, update **Listen on IP** and pair again. |
| LAN search finds no nodes | Enable **Trust this LAN** and start the node. Both devices must be on the same subnet. Your Windows firewall or router may block multicast. Check UDP 9486 on the LAN, or use a pairing code over Tailscale. Direct LAN rendering and Tailscale were verified on the test setup even though multicast discovery did not return a node there. |
| Pairing code is invalid or rejected | Copy a fresh code from the Windows Setup window. Keep it private because it grants job access. |
| Windows Blender is older | Select the matching Windows Blender executable under **Advanced settings** while the node is stopped, start it again, then click **Reconnect** or **Test Connection** on the Mac. |
| Output folder unavailable | Reconnect the drive and check write access on Windows, or choose another location under **Save on render PC** and submit again. |
| A project check fails | Follow the step in Blender's Rendash panel. For missing textures, use **File → External Data → Find Missing Files** and point Blender at the source folder. |
| Submission status is unknown | Click **Check Submission** before retrying to avoid creating a duplicate render. |
| The job failed or a download stopped | Open **View Log** for render errors. For downloads, check the connection, available disk space, and **Connection settings → Download Folder**, then retry. |

## Updating an existing setup

Use **Stop node** in Setup before replacing its program files. For a console node,
press Ctrl+C in its window. For a background node, use Task Manager and identify
the Python process whose command line includes `rendash_node serve`.
Extract the new Windows package and open **Rendash Setup.cmd**. Settings and jobs
are stored separately under `%LOCALAPPDATA%\Rendash` unless you chose another task
folder. Setup keeps an existing Blender selection until you select a different
executable. Install the new add-on ZIP in the Blender version you use to submit.

Keep **Advanced settings** closed for the standard workflow. Open it to choose a
specific Blender version, interface, port, GPU backend, or storage drive. Manual
connection fields remain available under **Connection settings** in Blender.

## Resource support and boundaries

- Packs Blender-packable images (including UDIM), fonts, sounds and other packable
  resources in a separate process. Missing or remaining unpacked resources block
  submission instead of relying on matching Mac/Windows paths.
- Collects the active scene's referenced numbered image sequences and movie
  textures into `assets/`, preserving frame offsets, duration and cyclic playback.
  The complete matching sequence is transferred, with fixed-width numbered
  filenames (for example `sticker_0001.png`). Unused images are removed only from
  the temporary snapshot; the open project is unchanged. Matching sequence gaps
  and missing frames required by the chosen render range block submission with
  the texture name and missing filename. Unreadable files fail during packaging.
  Preparation shows the current filename, file count, size and package progress.
  The node verifies every asset's size and SHA-256 before rendering.
- Appended local assets (including Blender's Smooth by Angle geometry node)
  are already stored in the project. Their import-source weak references are
  excluded from render dependencies, so an old Mac/Windows install path does not
  block submission. Real linked libraries and missing external files still fail.
- Linked libraries, VSE scenes, volumes, geometry caches,
  particle caches, cloth/fluid/soft-body modifiers, rigid-body worlds and detected
  Geometry Nodes bakes are rejected with an actionable message. Convert/bake them
  into supported self-contained scene data before submitting. Procedural Geometry
  Nodes without external/simulation dependencies can work; arbitrary add-on nodes
  and custom simulation dependencies cannot be guaranteed.
- Uses the scene's active scene, engine, resolution and image format; the node
  writes frames directly to the selected render folder. Compositor File Output nodes, multiview
  and direct movie output are rejected. Animation produces an image sequence.
- One worker per node, one Blender process at a time. Cancellation terminates the
  process tree, then marks the task Cancelled. Partial frames may be downloaded.
- Queued jobs resume after node restart. Interrupted active jobs become Failed with
  a restart explanation; no automatic rerender or frame-level resume.
- No multi-node splitting, shared-resource root mapping, auto installer, executable
  Windows distribution, TLS server, cloud, accounts, billing or pre-login service.
- Default upload limit: **10 GiB**; unpacked project limit: **20 GiB**. The client
  and server stream data in bounded chunks. Downloads of multiple files are zipped
  to a temporary file on the node, so allow additional disk space.
- Tasks are retained until manually removed. To reclaim space, stop the node and
  remove terminal job folders under `data/jobs`. Keep enough disk space for results.

## Security

Token-protected connections use a generated bearer token on every route. **Trust
this LAN** adds access from the detected private subnet on the Windows LAN
interface, including access to job history, downloads and job cancellation. Disable
that option and restart the node to revoke LAN access. Discovery multicasts on UDP
9486 and advertises only the hostname and endpoint. Tailscale retains token
authentication. The node binds to selected private IPv4 addresses, rejects
browser-origin requests, caps uploads/connections and validates package members.
Only fixed server-owned scripts execute; clients cannot supply command lines or
request arbitrary server paths. Output downloads reject traversal and symlinks.
Project Python autoexecution is disabled. No remote administrative stop endpoint.

**A Blender process is not a sandbox for hostile `.blend` files.** Tokens authorize
all jobs/results on the node. Only render trusted projects, keep Blender updated,
and run the node as a dedicated non-administrator user with limited file access.
Packed files and Blender's native decoders can still contain unsafe input. Driver
expressions that require Python, custom add-ons and scripts are not supported.
Do not expose this HTTP service to the public internet. HTTP bearer tokens are not
encrypted on a plain LAN; use Tailscale for encrypted device-to-device transport.
The token is stored in the user's node config and Blender preferences. Protect both;
to rotate the token, stop the node, edit its local configuration, and restart.

## Development and verification

From the repository root:

```sh
python3 -m unittest discover -s tests -v
python3 tools/build.py
```

Optional real Blender integration (background rendering and add-on registration):

```sh
RENDASH_BLENDER=/Applications/Blender.app/Contents/MacOS/Blender python3 -m unittest discover -s tests -v
```

Manual CLI setup for development:

```sh
python3 -m rendash_node init --blender /path/to/blender --config /path/to/config.json
python3 -m rendash_node setup --config /path/to/config.json
python3 -m rendash_node serve --config /path/to/config.json
```

For a GitHub release, attach the two ZIPs and `SHA256SUMS.txt` generated in
`dist/`. Keep workstation logs, test projects, and connection settings local. See `docs/API.md` for the versioned API and
`docs/VALIDATION.md` for the hardware acceptance checklist and recorded checks.

## License

GPL-3.0-or-later. See `LICENSE`.
