# Rendash

**Render remotely. Keep creating locally.**

Work on your laptop and let your Windows PC render the scene. Rendash puts remote rendering in Blender’s sidebar, right where you choose a project and a save folder. Once the PC accepts the job, you can close Blender on your laptop.

[Website · 9 languages](https://metalab.cc/rendash/) · [Download Rendash](https://github.com/yilun-x/rendash/releases/latest) · [Quick start](#quick-start) · [Upgrade](docs/UPGRADE.md) · [Troubleshooting](#if-something-needs-attention)

![The Rendash sidebar in Blender showing completed renders, frame verification and download controls](docs/images/orbit-results.jpg)

*Orbit Studio · Rendered on a Windows RTX workstation at 3840 × 2160. The screenshots use example paths and job states.*

## Your first remote render

Rendash is designed for individual artists, including anyone setting up remote rendering for the first time. You can leave **Advanced settings** closed. There’s no render farm to configure, account to create or command to type.

- **Let Setup find your hardware.** It looks for Blender, suggests a network address and checks for a supported Cycles GPU. Each advanced setting explains what it changes.
- **Connect once.** On a trusted home LAN, Blender can find and connect to a single available render PC automatically. For Tailscale, copy a private pairing code once. Rendash remembers the connection.
- **Know when you can close the lid.** The sidebar tells you when the PC has accepted the job. Check the saved frame count later, preview an image or leave the full sequence on the PC.

[Render progress](docs/images/orbit-progress.jpg) · [Upload recovery](docs/images/orbit-recovery.jpg) · [Reuse a project or repair a render](#reuse-a-project-or-repair-a-render)

## What’s new in 0.4.1

**Rendash.exe** starts quietly in the Windows tray after setup, including when you sign in. Click the R icon to see progress and estimated time remaining. Close the dashboard and rendering continues. Right-click the icon for settings or to exit.

![Rendash app and tray icon preview on dark and light taskbars](docs/images/rendash-tray.png)

## Quick start

Install matching versions of Blender on both computers. The Windows PC also needs Python 3.10 or newer with Tcl/Tk. Connect the computers over a private LAN or Tailscale. The [release page](https://github.com/yilun-x/rendash/releases/latest) has both ZIPs. Use the node on the render PC and the add-on on the computer you work on.

**Upgrading from 0.4.0?** You can keep the existing Blender add-on. [Update the Windows node](docs/UPGRADE.md) to get the new launcher.

1. **Windows** · Extract `rendash-node-0.4.1.zip` to a permanent folder and open
   **Rendash.exe**. On first use, Setup looks for Blender, proposes a Tailscale or LAN address,
   and selects a supported Cycles GPU. If you trust every device on your home network, enable **Trust this LAN** and click **Start node**. Devices on the same subnet can then submit jobs, cancel renders and download results without a code. For Tailscale or token-protected access, leave it
   off, click **Start node**, and then **Copy pairing code** when ready.
2. **Mac** · In Blender, open **Edit → Preferences → Add-ons → Install from Disk**.
   Select `rendash-addon-0.4.1.zip`, enable **Rendash**, then open **N → Rendash**
   in the 3D Viewport. With **Trust this LAN** enabled, the sidebar discovers the
   node on the same subnet. A single discovered node connects automatically. If several appear,
   click the one you want. For code-based access, transfer the code via your private
   remote clipboard and click **Pair from Clipboard**. Rendash remembers the node.
3. **Render** · Save the project, choose **Still Image** or **Animation**, then
   click **Submit Render**. Use the scene's frame range for animation. When Rendash
   shows **Accepted · You can close Blender**, the Windows node owns the job. You can quit Blender or shut down the submitting Mac, even while the job is queued. Keep the Windows node awake and running. Reopen Blender and reconnect to see progress or saved images. Select the job and
   choose **View Results** to preview or download files.

### Using the Windows tray

Only the submitting computer needs the Blender add-on. After setup displays
**Ready to pair**, close Setup and use the Rendash icon near the Windows clock.
Click the icon to open the dashboard and see jobs, progress, saved frames and
estimated remaining time when available. Right-click for **Open Dashboard**,
**Settings** or **Exit Rendash**. Look under the taskbar's **Show hidden icons** arrow if the
icon is hidden. **Exit Rendash** stops the node when it is idle. If an upload
or a queued or running render is in progress, wait for it to finish, then try
again. To start the node at sign-in, check **Start Rendash when I sign in** and
keep the extracted folder in place. After setup, opening **Rendash.exe** starts the
node directly in the tray. Opening it again brings up the dashboard. You can
close the dashboard and settings without stopping a render. If you need to
inspect settings before launching a node, use `Rendash.exe --settings`.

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

## Recover a transfer

Once packing finishes, the add-on keeps one local ZIP and a small transfer record in the Blender configuration folder under `rendash-transfers`. Leave Blender open while saving and packing. If a connection drops during upload, wait for automatic reconnection or click **Retry now**. **Pause** preserves the checkpoint. **Resume** continues it. **Cancel** stops local retries and requests cancellation when the original node returns. Keep the original pairing, address and data directory. Reopen the same Blender version with Rendash enabled to resume. Avoid deleting the Blender configuration folder.

100% uploaded means the bytes have arrived. **Accepted** means the node has taken over, even if Blender on your Mac closes. If a transfer needs attention, restore the original drive, free space or pair again as indicated. If the package changed, cancel it and submit a new project. An interrupted legacy submission with an unknown outcome requires checking the node's job list first.

## Reuse a project or repair a render

- **New ranges** · Select a job with a saved snapshot. Click **Render more frames**, enter `384-426, 549-560, 759-766` and leave **Step** at 1. For different steps, enter `1-11:2, 20-30`. Each range gets a separate queue entry and numbered folder. The original scene, resources, device choice and output parent are reused. To include local edits use **Submit Render**. New submissions upload a new package.
- **Original folder** · Select a stopped job, click **Verify frames** and then **Render missing frames** if needed. The node checks its recorded files, leaves valid images unchanged and moves damaged images aside under hidden `.rendash-damaged-*` names. Move conflicting files without a Rendash record yourself. A cancelled job stays cancelled. Restore unavailable drives and the original folder marker before retrying.
- **Cache** · Open **Connection settings → Refresh project cache**. **Remove** clears the saved project for all its jobs, including the ability to repair those jobs. Images and their verification records stay on disk. Active snapshots are protected. The default budget is 64 GiB of unpacked snapshots. If it fills, remove an unused snapshot and retry the failed task.
- **Local files** · **View Results** lists verified files for new renders. **Download All** checks each image in the chosen job folder, skips identical files and resumes partial downloads. A file with different content must be moved before downloading. Reattach the original drive if it disappears. An old node offers whole-file downloads and a non-resumable ZIP.

See [Upgrade and rollback](docs/UPGRADE.md) before moving an existing node.

## If something needs attention

| What you see | What to do |
| --- | --- |
| Setup cannot find Blender | Install Blender or choose `blender.exe` under **Advanced settings → Browse**. |
| A console opens when Windows starts | Replace shortcuts that point to a legacy `.cmd` file with a shortcut to **Rendash.exe**. Check **Startup Apps** for older copies. |
| Node did not start | Choose **Open logs** in Settings and check `server.log` or, for starts from Settings, `launcher.log`. Check Blender's path and whether another Rendash node is using the port. |
| Mac cannot reach the node | Check for **Ready to pair** on Windows, verify both computers use the same LAN or Tailscale network, then click **Reconnect**. If the node's address changed, update **Listen on IP** and pair again. |
| LAN search finds no nodes | Enable **Trust this LAN** and start the node. Both devices must be on the same subnet. Your Windows firewall or router may block multicast. Check UDP 9486 on the LAN, or use a pairing code over Tailscale. Direct pairing works independently of multicast discovery. |
| Pairing code is invalid or rejected | Copy a fresh code from the Windows Setup window. Keep it private because it grants job access. |
| Windows Blender is older | Select the matching Windows Blender executable under **Advanced settings** while the node is stopped, start it again, then click **Reconnect** or **Test Connection** on the Mac. |
| Output folder unavailable | Reconnect the drive and check write access on Windows, or choose another location under **Save on render PC** and submit again. |
| A project check fails | Follow the step in Blender's Rendash panel. For missing textures, use **File → External Data → Find Missing Files** and point Blender at the source folder. |
| Submission status is unknown | Click **Check Submission** before retrying to avoid creating a duplicate render. |
| The job failed or a download stopped | Open **View Log** for render errors. For downloads, check the connection, available disk space, and **Connection settings → Download Folder**, then retry. |

## Updating an existing setup

Use **Stop node** in Setup or **Exit Rendash** from the tray before replacing its
program files. For a console node, press Ctrl+C in its window.
Extract the new Windows package and open **Rendash.exe**. Settings and jobs
are stored separately under `%LOCALAPPDATA%\Rendash` unless you chose another task
folder. Setup keeps an existing Blender selection until you select a different
executable. The first successful launch migrates the standard legacy
`Rendash.cmd` sign-in entry to the new executable for the current Windows user.
If sign-in was off, it stays off. Replace any personal shortcuts that still
open the old folder or a command file. The 0.4.0 Blender add-on remains compatible.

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
- On startup the node checks committed work, its snapshot and output folder before rendering missing images. Legacy interrupted renders without verification records require review.
- No multi-node splitting, shared-resource root mapping, auto installer, bundled Python runtime,
  TLS server, cloud, accounts, billing or pre-login service.
- Default upload limit: **10 GiB**; unpacked project limit: **20 GiB**. The client
  and server stream data in bounded chunks. The legacy archive route still needs temporary space on the node.
- Tasks are retained until manually removed. To reclaim space, stop the node and
  remove only terminal job folders that no longer own a shared snapshot. Use cache removal first. Keep enough disk space for results.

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
python3 tools/build.py
python3 -m unittest discover -s tests -v
```

Optional real Blender integration (background rendering and add-on registration):

```sh
RENDASH_BLENDER=/Applications/Blender.app/Contents/MacOS/Blender python3 -m unittest discover -s tests -v
```

See [test results and limitations](docs/VALIDATION.md) for the Windows and Blender checks.

The distribution includes the Windows GUI launcher. To rebuild it after editing
`tools/windows/Launcher.cs` or changing the icon, use `python3 tools/build_launcher.py`
with a .NET SDK and .NET Framework 4.8 reference assemblies. Set
`RENDASH_FRAMEWORK_REFS` to the folder containing mscorlib.dll when necessary.
Run `python3 tools/build.py` afterwards.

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
