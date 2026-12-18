"""Local Windows dashboard backed by the node's existing authenticated API."""
from datetime import datetime, timedelta
import http.client
import json
import os
from pathlib import Path
import queue
import re
import sys
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from .config import Config
from .dashboard_status import duration, render_state
from .jobs import TERMINAL
from .outputs import check_directory, locations


def snapshot(config_path):
    config = Config.load(config_path, validate=False)
    connection = http.client.HTTPConnection(config.host, config.port, timeout=2)
    headers = {"Authorization": "Bearer " + config.token}
    try:
        data = []
        for endpoint in ("health", "jobs"):
            connection.request("GET", "/v1/" + endpoint, headers=headers)
            response = connection.getresponse()
            if response.status in (401, 403):
                raise ValueError("Access was rejected. Check the saved connection in Rendash Setup.")
            if response.status != 200:
                raise ValueError("The node did not return its status. Check the server log in Rendash Setup.")
            data.append(json.load(response))
        return config, data[0], data[1]["jobs"]
    finally:
        connection.close()


def launch(config_path):
    app = tk.Tk()
    app.title("Rendash Dashboard")
    app.minsize(630, 415)
    if sys.platform == "win32":
        from .windows_tray import ICON_FILE, identify_window
        identify_window(app, config_path, "dashboard")
        try:
            app.iconbitmap(str(ICON_FILE))
        except tk.TclError:
            pass

    frame = ttk.Frame(app, padding=18)
    frame.pack(fill="both", expand=True)
    frame.columnconfigure(0, weight=1)
    frame.rowconfigure(6, weight=1)
    headline = tk.StringVar(value="Connecting to the render node…")
    hardware = tk.StringVar()
    current = tk.StringVar()
    timing = tk.StringVar()
    detail = tk.StringVar()
    ttk.Label(frame, textvariable=headline, font=("Segoe UI", 15, "bold")).grid(row=0, column=0, sticky="w")
    ttk.Label(frame, textvariable=hardware).grid(row=1, column=0, sticky="w", pady=(3, 10))
    ttk.Label(frame, textvariable=current, font=("Segoe UI", 11, "bold"),
              wraplength=575).grid(row=2, column=0, sticky="w", pady=(0, 8))
    list_panel = ttk.Frame(frame)
    list_panel.grid(row=6, column=0, sticky="nsew")
    list_panel.columnconfigure(0, weight=1)
    list_panel.rowconfigure(0, weight=1)
    table = ttk.Treeview(list_panel, columns=("status", "frames"), show="tree headings", height=7, selectmode="browse")
    table.heading("#0", text="Job")
    table.heading("status", text="Status")
    table.heading("frames", text="Saved frames")
    table.column("#0", width=285)
    table.column("status", width=132, stretch=False)
    table.column("frames", width=105, stretch=False)
    table.grid(row=0, column=0, sticky="nsew")
    slider = ttk.Scrollbar(list_panel, orient="vertical", command=table.yview)
    slider.grid(row=0, column=1, sticky="ns")
    table.configure(yscrollcommand=slider.set)
    progress = ttk.Progressbar(frame, maximum=100)
    progress.grid(row=3, column=0, sticky="ew", pady=(0, 4))
    ttk.Label(frame, textvariable=timing).grid(row=4, column=0, sticky="w")
    ttk.Label(frame, textvariable=detail, wraplength=575).grid(row=5, column=0, sticky="w", pady=(4, 8))
    actions = ttk.Frame(frame)
    actions.grid(row=7, column=0, sticky="w", pady=(8, 0))
    jobs = {}
    focused = None
    config = None
    selected = None
    replies = queue.SimpleQueue()
    pending_refresh = None

    def paths():
        if config is None or selected not in jobs or not re.fullmatch(r"[0-9a-f]{32}", selected):
            return None, None
        job = jobs[selected]
        job_dir = Path(config.data_dir) / "jobs" / selected
        output = Path(job["output_path"]) if job.get("output_path") else job_dir / "output"
        return output, job_dir / "render.log"

    def open_path(index):
        path = paths()[index]
        try:
            if path is None or not path.is_absolute():
                raise FileNotFoundError
            if index == 0:
                check_directory(path)
                if path.resolve(strict=True) != path:
                    raise FileNotFoundError
                if jobs[selected].get("output_path"):
                    marker = path / ".rendash-job"
                    roots = (Path(location["path"]).resolve() for location in locations(config).values())
                    if (not any(path.is_relative_to(root) and path != root for root in roots)
                            or marker.is_symlink() or marker.stat().st_size != 32
                            or marker.read_bytes() != selected.encode("ascii")):
                        raise FileNotFoundError
            elif not path.is_file() or path.is_symlink():
                raise FileNotFoundError
            os.startfile(str(path))
        except (OSError, ValueError):
            messagebox.showinfo("Rendash", "The folder or log is still unavailable. Check the job status and try again.",
                                parent=app)

    folder_button = ttk.Button(actions, text="Open Output Folder", command=lambda: open_path(0))
    log_button = ttk.Button(actions, text="View Log", command=lambda: open_path(1))
    if sys.platform == "win32":
        folder_button.pack(side="left", padx=(0, 8))
        log_button.pack(side="left")

    def display_selection():
        job = jobs.get(selected)
        if not job:
            progress["value"] = 0
            timing.set("")
            detail.set("")
            folder_button.state(["disabled"])
            log_button.state(["disabled"])
            return
        fraction, elapsed, eta = render_state(job)
        total = job.get("total_frames") or 0
        saved = job.get("saved_frames", 0)
        line = [f"{saved} / {total} frames saved"] if total else []
        if job.get("verified_frames") is not None and job["status"] in {"Failed","Completed","Cancelled"}:
            line = [f"{job['verified_frames']} / {total} verified on render PC"]
        if job["status"]=="Rendering" and job.get("current_frame") is not None:
            line.insert(0, f"Frame {job['current_frame']}")
        progress["value"] = round(100 * fraction) if fraction is not None else 0
        if fraction is not None:
            line.append(f"{round(100 * fraction)}%")
        if elapsed is not None:
            line.append(f"Elapsed {duration(elapsed)}")
        if eta is not None and eta > 0:
            finish = datetime.now() + timedelta(seconds=eta)
            line.append(f"About {duration(eta)} left (finishes around {finish:%H:%M})")
        elif job["status"] == "Rendering" and not job.get("cancel_requested") and saved < total:
            line.append("Estimating remaining time…")
        elif job["status"] == "Queued":
            line.append("Waiting for a render slot")
        timing.set("  ·  ".join(line) or job["status"])
        uploaded = job.get("upload_total")
        if job["status"] == "Preparing" and not job.get("committed") and uploaded:
            progress["value"] = 100 * job.get("upload_offset", 0) / uploaded
            timing.set(f"Upload: {progress['value']:.2f}% confirmed")
        detail.set(job.get("error") or job.get("detail", ""))
        folder_button.state(["!disabled"] if saved else ["disabled"])
        log_button.state(["!disabled"] if job.get("started_at") else ["disabled"])

    def choose_job(_event):
        nonlocal selected
        selection = table.selection()
        if selection:
            selected = selection[0]
            display_selection()

    def apply(result):
        nonlocal config, jobs, focused, selected
        if isinstance(result, str):
            headline.set(result)
            hardware.set("")
            current.set("")
            if table.get_children():
                table.delete(*table.get_children())
            jobs = {}
            focused = selected = None
            display_selection()
            return
        config, health, items = result
        active = next((j for j in items if j["committed"] and j["status"] in {"Rendering", "Preparing"}), None)
        pending = [j for j in items if j["status"] == "Queued"]
        uploads = [j for j in items if j["status"] == "Preparing" and not j["committed"]]
        counts = [f"{len(pending)} queued"]
        if uploads:
            counts.append(f"{len(uploads)} awaiting upload or verification")
        headline.set("  ·  ".join([f"Node {health['status'].lower()}", *counts]))
        backend = health.get("gpu_backend")
        device = next((d["name"] for d in health.get("devices", []) if d["backend"] == backend), None)
        hardware.set(f"Blender {health.get('blender_version', '—')}  ·  " +
                     (f"{device} ({backend})" if device else "No GPU selected"))
        if active:
            current.set(f"{active['status']}: {active['name']}")
        elif pending:
            current.set(f"Next in queue: {pending[-1]['name']}")
        else:
            current.set("Ready for render jobs")
        jobs = {job["id"]: job for job in items}
        next_focus = active["id"] if active else pending[-1]["id"] if pending else items[0]["id"] if items else None
        if selected not in jobs or selected == focused:
            selected = next_focus
        focused = next_focus
        order = sorted(items, key=lambda j: (j["id"] != next_focus, j["status"] in TERMINAL))
        for job_id in set(table.get_children()) - jobs.keys():
            table.delete(job_id)
        for index, job in enumerate(order):
            job_id = job["id"]
            total = job.get("total_frames", 0)
            values = (job["status"], f"{job.get('saved_frames', 0)} / {total}" if total else "—")
            if table.exists(job_id):
                table.item(job_id, text=job["name"], values=values)
                if table.index(job_id) != index:
                    table.move(job_id, "", index)
            else:
                table.insert("", index, iid=job_id, text=job["name"], values=values)
        if selected and table.selection() != (selected,):
            table.selection_set(selected)
        display_selection()

    def fetch():
        try:
            replies.put(snapshot(config_path))
        except ValueError as exc:
            replies.put(str(exc))
        except (OSError, http.client.HTTPException, KeyError, TypeError):
            replies.put("Node unavailable. Open Rendash Setup to check it.")

    def poll():
        nonlocal pending_refresh
        try:
            result = replies.get_nowait()
        except queue.Empty:
            pending_refresh = app.after(100, poll)
            return
        apply(result)
        pending_refresh = app.after(1000, refresh)

    def refresh():
        nonlocal pending_refresh
        threading.Thread(target=fetch, daemon=True, name="Rendash dashboard refresh").start()
        pending_refresh = app.after(100, poll)

    def close():
        if pending_refresh is not None:
            app.after_cancel(pending_refresh)
        app.destroy()

    table.bind("<<TreeviewSelect>>", choose_job)
    app.protocol("WM_DELETE_WINDOW", close)
    refresh()
    app.mainloop()
