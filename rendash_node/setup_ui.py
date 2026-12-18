"""First-run setup and status for the Rendash render node."""
import http.client
import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from urllib.parse import quote

from .__main__ import NodeLock
from .config import PORT, Config, discover_blender, new_config, suggested_host
from .control import request_stop


def service_command(config_path):
    if getattr(sys, "frozen", False):
        return [sys.executable, "serve", "--config", str(config_path)]
    return [sys.executable, "-m", "rendash_node", "serve", "--config", str(config_path)]


def health(config):
    connection = http.client.HTTPConnection(config.host, config.port, timeout=1.5)
    try:
        connection.request("GET", "/v1/health", headers={"Authorization": "Bearer " + config.token})
        response = connection.getresponse()
        if response.status == 200:
            result = json.loads(response.read(65536))
            if result.get("name") == "Rendash":
                return result
        return None
    except (OSError, http.client.HTTPException, ValueError):
        return None
    finally:
        connection.close()


def launch(config_path, *, start_existing=True):
    config_path = Path(config_path).resolve()
    existing = config_path.exists()
    app = tk.Tk()
    try:
        config = Config.load(config_path, validate=False) if existing else new_config(config_path.parent)
    except (OSError, ValueError, TypeError) as exc:
        app.withdraw()
        messagebox.showerror("Rendash", f"Could not read the saved settings. Move {config_path} aside and reopen Setup to create a fresh configuration.\n\n{exc}")
        app.destroy()
        return
    app.title("Rendash Setup")
    app.resizable(True, False)
    if sys.platform == "win32":
        try:
            from .windows_tray import ICON_FILE, identify_window
            identify_window(app, config_path, "setup")
            app.iconbitmap(str(ICON_FILE))
        except (OSError, tk.TclError):
            pass
    frame = ttk.Frame(app, padding=24)
    frame.pack(fill="both", expand=True)
    frame.columnconfigure(0, weight=1)

    ttk.Label(frame, text="Set up your render node", font=("Segoe UI", 20, "bold")).grid(row=0, sticky="w")
    status = tk.StringVar(value="Checking this PC…")
    ttk.Label(frame, textvariable=status, wraplength=525).grid(row=1, sticky="ew", pady=(12, 8))
    ttk.Label(frame, text="On your Mac, open the Rendash sidebar in Blender to find this node or use a pairing code.",
              wraplength=525).grid(row=2, sticky="w", pady=(0, 12))

    actions = ttk.Frame(frame)
    actions.grid(row=3, sticky="ew")
    fields = {s: tk.StringVar(value=str(getattr(config, s))) for s in
              ("blender", "host", "port", "data_dir", "gpu_backend")}
    updates = queue.Queue()
    child = None
    ready = False
    checking = False
    pending_poll = None
    advanced_panel = ttk.Frame(frame)
    advanced_panel.columnconfigure(0, weight=1)
    canvas = tk.Canvas(advanced_panel, height=1, width=590, highlightthickness=0)
    canvas.grid(row=0, column=0, sticky="ew")
    scrollbar = ttk.Scrollbar(advanced_panel, orient="vertical", command=canvas.yview)
    scrollbar.grid(row=0, column=1, sticky="ns")
    canvas.configure(yscrollcommand=scrollbar.set)
    advanced = ttk.Frame(canvas, padding=(0, 4, 10, 0))
    advanced.columnconfigure(1, weight=1)
    advanced_window = canvas.create_window((0, 0), window=advanced, anchor="nw")

    def size_advanced():
        height = advanced.winfo_reqheight()
        visible_height = min(height, max(180, int(app.winfo_screenheight() * 0.46)))
        canvas.configure(height=visible_height, scrollregion=(0, 0, canvas.winfo_width(), height))
        if height > visible_height:
            scrollbar.grid()
        else:
            scrollbar.grid_remove()

    def resize_advanced(event):
        canvas.itemconfigure(advanced_window, width=event.width)
        size_advanced()

    advanced.bind("<Configure>", lambda _: size_advanced())
    canvas.bind("<Configure>", resize_advanced)

    def scroll_settings(event):
        if str(event.widget).startswith(str(advanced_panel)) and not isinstance(event.widget, (tk.Listbox, ttk.Combobox)):
            if event.delta and scrollbar.winfo_ismapped():
                canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
                return "break"

    def keep_field_visible(event):
        if not str(event.widget).startswith(str(advanced)):
            return
        top = event.widget.winfo_rooty() - advanced.winfo_rooty()
        bottom = top + event.widget.winfo_height()
        start = canvas.canvasy(0)
        if top < start or bottom > start + canvas.winfo_height():
            canvas.yview_moveto(max(0, top - 8) / max(1, advanced.winfo_height()))

    app.bind("<MouseWheel>", scroll_settings, add="+")
    app.bind("<FocusIn>", keep_field_visible, add="+")
    startup_path = (Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup/Rendash.cmd"
                    if sys.platform == "win32" and "APPDATA" in os.environ else None)
    login = tk.BooleanVar(value=bool(startup_path and startup_path.is_file()))
    startup_requested = False
    trust_lan = tk.BooleanVar(value=config.trust_lan)

    def show_advanced():
        if advanced_panel.winfo_ismapped():
            advanced_panel.grid_remove()
            advanced_button.configure(text="Advanced settings")
        else:
            advanced_panel.grid(row=8, sticky="ew", pady=(8, 0))
            advanced_button.configure(text="Hide advanced settings")
            canvas.yview_moveto(0)

    def choose(field, select):
        value = select()
        if value:
            fields[field].set(value)

    def use_detected_blender():
        if ready or checking:
            status.set("Click Stop node before changing Blender, then click Use detected Blender and Start node.")
            return
        detected = discover_blender()
        if detected:
            fields["blender"].set(detected)
            status.set("Blender selected. Click Start node to apply this version.")
        else:
            status.set("Blender was not found in the standard install folders. Use Browse to select blender.exe.")

    def fill_config():
        for key, field in fields.items():
            value = field.get().strip()
            if key == "port":
                try:
                    value = int(value)
                except ValueError as exc:
                    raise ValueError("Enter a port number between 1 and 65535 under Advanced settings.") from exc
            setattr(config, key, value)
        config.validate()

    def change_lan_access():
        if ready or checking:
            trust_lan.set(config.trust_lan)
            status.set("Click Stop node before changing LAN access. After the change, click Start node.")
            return
        config.trust_lan = trust_lan.get()

    def review_lan_access():
        if not existing:
            status.set("Choose how this PC accepts connections. Enable Trust this LAN for automatic access, or use a pairing code.")
            prepare_defaults()
        else:
            start_or_check(start=start_existing, initial=True)

    def prepare_defaults():
        start_button.state(["disabled"])
        def run():
            updates.put(("fields", (config.blender, suggested_host())))
            updates.put(("defaults_ready", None))
        threading.Thread(target=run, name="Rendash interface check", daemon=True).start()

    def copy_code():
        if not ready:
            return
        app.clipboard_clear()
        app.clipboard_append(f"rendash://{quote(config.token, safe='')}@{config.host}:{config.port}")
        status.set("Pairing code copied. On the submitting computer, open the Rendash panel and click Pair from Clipboard.")

    def open_logs():
        try:
            os.startfile(str(Path(config.data_dir))) if sys.platform == "win32" else subprocess.Popen(["open", config.data_dir])
        except OSError as exc:
            messagebox.showerror("Rendash", f"Could not open the log folder. Check Task storage under Advanced settings.\n\n{exc}")

    def stop_node():
        nonlocal checking
        if checking or not ready:
            return
        checking = True
        start_button.state(["disabled"])
        status.set("Stopping the render node…")
        def run():
            try:
                reply = health(config)
                if reply and reply["status"] == "Busy":
                    updates.put(("keep_ready", "Wait until the current render jobs finish before stopping the node."))
                    return
                try:
                    request_stop(config.data_dir)
                except (OSError, ValueError, KeyError):
                    updates.put(("keep_ready", "This node must be stopped from its console or Task Manager. Then click Check again."))
                    return
                deadline = time.monotonic() + 12
                while time.monotonic() < deadline:
                    try:
                        lock = NodeLock(Path(config.data_dir) / "node.lock")
                    except RuntimeError:
                        time.sleep(0.45)
                        continue
                    lock.close()
                    updates.put(("error", "Node stopped. You can change settings and click Start node."))
                    return
                updates.put(("keep_ready", "The node is still stopping. Wait a moment, then click Check again."))
            except Exception as exc:
                updates.put(("keep_ready", "Could not stop the node. Open logs for details. " + str(exc)))
        threading.Thread(target=run, name="Rendash stop", daemon=True).start()

    def start_or_check(start=True, initial=False):
        nonlocal checking
        if checking:
            return
        checking = True
        start_button.state(["disabled"])
        status.set("Checking Blender and the render node…")

        def run():
            nonlocal child
            try:
                if start and not initial:
                    # Fields are applied on the UI thread before launching this worker.
                    config.validate()
                if initial:
                    # Preserve a saved interface and Blender selection. First-run
                    # suggestions are only used for a new configuration.
                    if not Path(config.blender).is_file():
                        config.blender = discover_blender()
                    updates.put(("fields", (config.blender, config.host)))
                reply = health(config)
                if reply:
                    updates.put(("ready", reply))
                    return
                if not start:
                    updates.put(("error", "The node is offline. Click Start node to bring it back online."))
                    return
                if not config.blender:
                    raise ValueError("Blender was not found. Install Blender or use Browse under Advanced settings to select blender.exe.")
                if config.host == "127.0.0.1":
                    raise ValueError("Connect this PC to your LAN or Tailscale and reopen Setup. You can also choose this PC's address under Advanced settings.")
                config.validate()
                root = Path(config.data_dir)
                root.mkdir(parents=True, exist_ok=True)
                lock = NodeLock(root / "node.lock")
                lock.close()
                config.save(config_path)
                log_path = root / "launcher.log"
                with log_path.open("ab") as log:
                    offset = log.tell()
                    child = subprocess.Popen(
                        service_command(config_path), cwd=Path(__file__).resolve().parent.parent,
                        stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                        start_new_session=os.name != "nt",
                        creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                    )
                deadline = time.monotonic() + 100
                while time.monotonic() < deadline:
                    reply = health(config)
                    if reply:
                        updates.put(("ready", reply))
                        return
                    if child.poll() is not None:
                        with log_path.open("rb") as log:
                            log.seek(offset)
                            details = log.read(8192).decode("utf-8", "replace").strip()
                        raise RuntimeError("The node stopped during startup. Check the Blender path and whether another Rendash node is using the port. " + details[-650:])
                    time.sleep(0.6)
                raise RuntimeError("The node did not become ready. Open logs and check launcher.log, then use Check again.")
            except Exception as exc:
                updates.put(("error", str(exc)))
        threading.Thread(target=run, name="Rendash setup", daemon=True).start()

    def start_clicked():
        if ready:
            start_or_check(start=False)
            return
        try:
            fill_config()
        except (ValueError, OSError) as exc:
            status.set(str(exc))
            if not advanced_panel.winfo_ismapped():
                show_advanced()
            return
        start_or_check()

    def change_login():
        nonlocal startup_requested
        if not startup_path:
            return
        if not login.get():
            startup_requested = False
            try:
                startup_path.unlink(missing_ok=True)
            except OSError as exc:
                status.set(f"Could not disable launch at sign-in. Remove Rendash.cmd from the Windows Startup folder. {exc}")
                login.set(True)
            return
        startup_requested = True
        if ready:
            save_login()

    def save_login():
        nonlocal startup_requested
        if not startup_requested or not startup_path:
            return
        try:
            startup_path.parent.mkdir(parents=True, exist_ok=True)
            args = [arg.replace("%", "%%") for arg in service_command(config_path)]
            workdir = str(Path(__file__).resolve().parent.parent).replace("%", "%%")
            logfile = str(Path(config.data_dir) / "launcher.log").replace("%", "%%")
            startup_path.write_text(f'@echo off\ncd /d "{workdir}"\n{subprocess.list2cmdline(args)} >> "{logfile}" 2>&1\n',
                                    encoding="utf-8")
        except OSError as exc:
            login.set(False)
            status.set(f"Could not enable launch at sign-in. You can still open Rendash Setup after signing in. {exc}")
        startup_requested = False

    def poll():
        nonlocal ready, checking, pending_poll
        try:
            while True:
                kind, value = updates.get_nowait()
                if kind == "fields":
                    fields["blender"].set(value[0])
                    fields["host"].set(value[1])
                    continue
                if kind == "defaults_ready":
                    start_button.state(["!disabled"])
                    continue
                checking = False
                start_button.state(["!disabled"])
                if kind == "keep_ready":
                    status.set(value)
                    continue
                ready = kind == "ready"
                if ready:
                    devices = value.get("devices", [])
                    backend = value.get("gpu_backend")
                    device = next((item["name"] for item in devices if item["backend"] == backend), None)
                    status.set(f"Ready to pair · Blender {value['blender_version']}\n"
                               f"{device or 'No GPU selected. Choose CPU (Cycles) when submitting.'}"
                               + ("\nSame-subnet devices can connect automatically." if config.trust_lan else "")
                               + ("\n" + value["discovery_error"] if value.get("discovery_error") else ""))
                    copy_button.state(["!disabled"])
                    stop_button.state(["!disabled"])
                    start_button.configure(text="Check again")
                    save_login()
                else:
                    status.set(value)
                    copy_button.state(["disabled"])
                    stop_button.state(["disabled"])
                    start_button.configure(text="Start node")
                    if not Path(fields["blender"].get()).is_file() and not advanced_panel.winfo_ismapped():
                        show_advanced()
        except queue.Empty:
            pass
        pending_poll = app.after(180, poll)

    def close():
        if pending_poll is not None:
            app.after_cancel(pending_poll)
        app.destroy()

    start_button = ttk.Button(actions, text="Start node", command=start_clicked)
    start_button.pack(side="left", padx=(0, 8))
    copy_button = ttk.Button(actions, text="Copy pairing code", command=copy_code)
    copy_button.pack(side="left")
    copy_button.state(["disabled"])
    stop_button = ttk.Button(actions, text="Stop node", command=stop_node)
    stop_button.pack(side="left", padx=(8, 0))
    stop_button.state(["disabled"])
    ttk.Button(actions, text="Open logs", command=open_logs).pack(side="left", padx=8)
    if startup_path:
        startup = ttk.Frame(frame)
        startup.grid(row=4, sticky="ew", pady=(12, 0))
        ttk.Checkbutton(startup, text="Start Rendash when I sign in", variable=login, command=change_login).pack(anchor="w")
        ttk.Label(startup, text="Starts the render node and tray icon after you sign in to this Windows account.",
                  wraplength=525).pack(anchor="w", padx=(22, 0))
    access = ttk.Frame(frame)
    access.grid(row=5, sticky="ew", pady=(8, 0))
    ttk.Checkbutton(access, text="Trust this LAN", variable=trust_lan, command=change_lan_access).pack(anchor="w")
    ttk.Label(access, text="Devices on the same local network can submit renders and view jobs without a pairing code. "
              "Leave this off for shared Wi-Fi or when you only use Tailscale.",
              wraplength=525).pack(anchor="w", padx=(22, 0))
    advanced_button = ttk.Button(frame, text="Advanced settings", command=show_advanced)
    advanced_button.grid(row=7, sticky="w", pady=(8, 0))
    ttk.Label(advanced, text="The defaults work for most setups. If the node is running, click Stop node before editing. "
              "Click Start node to apply changes.", wraplength=525).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))
    for index, (field, label, help_text) in enumerate((
        ("blender", "Blender executable",
         "The copy of Blender that renders on this PC. Use the detected installation or pick blender.exe to match the submitting computer."),
        ("host", "Listen on IP",
         "The address other computers use to reach this PC. Use this PC's Tailscale address for remote access, or its local IP for your home network."),
        ("port", "Port",
         f"The connection number Rendash uses at this address. Keep {PORT} unless it is in use. If you change it, copy a fresh pairing code."),
        ("data_dir", "Task storage",
         "Where uploaded projects, job history, logs and default renders are stored. Choose a drive with room for large projects. Existing jobs stay in the old folder."),
        ("gpu_backend", "Cycles GPU",
         "How Blender uses the graphics card for Cycles. AUTO picks a supported device. OptiX is for compatible NVIDIA cards."),
    )):
        row = 1 + index * 3
        ttk.Label(advanced, text=label).grid(row=row, column=0, sticky="w", pady=4)
        if field == "gpu_backend":
            widget = ttk.Combobox(advanced, textvariable=fields[field],
                                  values=("AUTO", "OPTIX", "CUDA", "HIP", "ONEAPI", "METAL"), state="readonly")
        else:
            widget = ttk.Entry(advanced, textvariable=fields[field], width=49)
        widget.grid(row=row, column=1, sticky="ew", padx=8, pady=4)
        if field == "blender":
            ttk.Button(advanced, text="Browse…", command=lambda: choose("blender", filedialog.askopenfilename)).grid(row=row, column=2)
        elif field == "data_dir":
            ttk.Button(advanced, text="Browse…", command=lambda: choose("data_dir", filedialog.askdirectory)).grid(row=row, column=2)
        ttk.Label(advanced, text=help_text, wraplength=525).grid(
            row=row + 1, column=0, columnspan=3, sticky="w", pady=(0, 6))
        if field == "blender":
            ttk.Button(advanced, text="Use detected Blender", command=use_detected_blender).grid(
                row=row + 2, column=1, sticky="w", pady=(0, 8))
    folders = tk.Listbox(advanced, height=3, exportselection=False)
    ttk.Label(advanced, text="Render output folders").grid(row=16, column=0, sticky="w")
    folders.grid(row=16, column=1, sticky="ew", padx=8)
    ttk.Label(advanced, text="Extra folders for finished images. Add one to make it available under Save on render PC "
              "in Blender. Removing a folder keeps its files on disk, but hides that location from Rendash.",
              wraplength=525).grid(row=17, column=0, columnspan=3, sticky="w", pady=(5, 0))
    for path in config.output_folders:
        folders.insert("end", path)

    def edit_folder(add):
        if ready or checking:
            status.set("Click Stop node before changing output folders, then click Start node to apply.")
            return
        if add:
            chosen = filedialog.askdirectory(title="Choose a render output folder", mustexist=True)
            if not chosen:
                return
            path = str(Path(chosen).resolve())
            if path not in folders.get(0, "end"):
                folders.insert("end", path)
        elif folders.curselection():
            folders.delete(folders.curselection()[0])
        config.output_folders = folders.get(0, "end")
        status.set("Click Start node to apply output locations, then refresh the Rendash panel in Blender.")

    buttons = ttk.Frame(advanced)
    buttons.grid(row=16, column=2, sticky="w")
    app.protocol("WM_DELETE_WINDOW", close)
    ttk.Button(buttons, text="Add folder…", command=lambda: edit_folder(True)).pack()
    ttk.Button(buttons, text="Remove", command=lambda: edit_folder(False)).pack()
    review_lan_access()
    poll()
    app.mainloop()
