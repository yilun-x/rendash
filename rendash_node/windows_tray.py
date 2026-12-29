"""Windows notification-area control for the running render node."""
import ctypes as c
from ctypes import wintypes as w
import hashlib
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading

LRESULT = c.c_ssize_t
WNDPROC = c.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
user32 = c.WinDLL("user32", use_last_error=True)
shell32 = c.WinDLL("shell32", use_last_error=True)
kernel32 = c.WinDLL("kernel32", use_last_error=True)

WM_READY = 0x8002
WM_CLOSE, WM_DESTROY, WM_NULL = 0x0010, 0x0002, 0
WM_CONTEXTMENU, WM_LBUTTONUP, WM_RBUTTONUP = 0x007B, 0x0202, 0x0205
TRAY_EVENT = 0x8001  # WM_APP + 1
NIN_SELECT, NIN_KEYSELECT = 0x0400, 0x0401
NIM_MODIFY = 1
NIM_ADD, NIM_DELETE, NIM_SETFOCUS, NIM_SETVERSION = 0, 2, 3, 4
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_SHOWTIP = 1, 2, 4, 0x80
OPEN_DASHBOARD, OPEN_SETTINGS, EXIT_RENDASH = 1, 2, 3
GA_ROOT, SW_RESTORE = 2, 9
ICON_FILE = Path(__file__).with_name("rendash.ico")
TRAY_ICON_FILE = ICON_FILE.with_name("rendash-tray.ico")
SM_CXSMICON, SM_CYSMICON = 49, 50
LOG = logging.getLogger(__name__)


class WindowClass(c.Structure):
    _fields_ = [
        ("style", w.UINT), ("procedure", WNDPROC), ("class_extra", c.c_int),
        ("window_extra", c.c_int), ("instance", w.HINSTANCE), ("icon", w.HICON),
        ("cursor", w.HANDLE), ("background", w.HBRUSH), ("menu_name", w.LPCWSTR),
        ("class_name", w.LPCWSTR),
    ]


class NotifyIconData(c.Structure):
    _fields_ = [
        ("size", w.DWORD), ("window", w.HWND), ("icon_id", w.UINT),
        ("flags", w.UINT), ("callback", w.UINT), ("icon", w.HICON),
        ("tip", w.WCHAR * 128), ("state", w.DWORD), ("state_mask", w.DWORD),
        ("info", w.WCHAR * 256), ("version", w.UINT), ("title", w.WCHAR * 64),
        ("info_flags", w.DWORD), ("guid", w.DWORD * 4), ("balloon_icon", w.HICON),
    ]


class Message(c.Structure):
    _fields_ = [("window", w.HWND), ("message", w.UINT), ("wparam", w.WPARAM),
                ("lparam", w.LPARAM), ("time", w.DWORD), ("point", w.POINT), ("private", w.DWORD)]


def bind(library, name, result, *arguments):
    function = getattr(library, name)
    function.restype = result
    function.argtypes = arguments
    return function


module_handle = bind(kernel32, "GetModuleHandleW", w.HINSTANCE, w.LPCWSTR)
register_message = bind(user32, "RegisterWindowMessageW", w.UINT, w.LPCWSTR)
register_class = bind(user32, "RegisterClassW", w.ATOM, c.POINTER(WindowClass))
unregister_class = bind(user32, "UnregisterClassW", w.BOOL, w.LPCWSTR, w.HINSTANCE)
create_window = bind(user32, "CreateWindowExW", w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
                     c.c_int, c.c_int, c.c_int, c.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID)
default_proc = bind(user32, "DefWindowProcW", LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
destroy_window = bind(user32, "DestroyWindow", w.BOOL, w.HWND)
post_message = bind(user32, "PostMessageW", w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
post_quit = bind(user32, "PostQuitMessage", None, c.c_int)
get_message = bind(user32, "GetMessageW", w.BOOL, c.POINTER(Message), w.HWND, w.UINT, w.UINT)
translate = bind(user32, "TranslateMessage", w.BOOL, c.POINTER(Message))
dispatch = bind(user32, "DispatchMessageW", LRESULT, c.POINTER(Message))
get_system_metrics = bind(user32, "GetSystemMetrics", c.c_int, c.c_int)
load_image = bind(user32, "LoadImageW", w.HANDLE, w.HINSTANCE, w.LPCWSTR, w.UINT, c.c_int, c.c_int, w.UINT)
destroy_icon = bind(user32, "DestroyIcon", w.BOOL, w.HICON)
notify = bind(shell32, "Shell_NotifyIconW", w.BOOL, w.DWORD, c.POINTER(NotifyIconData))
popup_menu = bind(user32, "CreatePopupMenu", w.HMENU)
append_menu = bind(user32, "AppendMenuW", w.BOOL, w.HMENU, w.UINT, c.c_size_t, w.LPCWSTR)
track_menu = bind(user32, "TrackPopupMenu", w.UINT, w.HMENU, w.UINT, c.c_int, c.c_int,
                  c.c_int, w.HWND, c.POINTER(w.RECT))
end_menu = bind(user32, "EndMenu", w.BOOL)
destroy_menu = bind(user32, "DestroyMenu", w.BOOL, w.HMENU)
cursor_pos = bind(user32, "GetCursorPos", w.BOOL, c.POINTER(w.POINT))
foreground = bind(user32, "SetForegroundWindow", w.BOOL, w.HWND)
show_window = bind(user32, "ShowWindowAsync", w.BOOL, w.HWND, c.c_int)
message_box = bind(user32, "MessageBoxW", c.c_int, w.HWND, w.LPCWSTR, w.LPCWSTR, w.UINT)
find_window = bind(user32, "FindWindowExW", w.HWND, w.HWND, w.HWND, w.LPCWSTR, w.LPCWSTR)
ancestor = bind(user32, "GetAncestor", w.HWND, w.HWND, w.UINT)
get_prop = bind(user32, "GetPropW", w.HANDLE, w.HWND, w.LPCWSTR)
set_prop = bind(user32, "SetPropW", w.BOOL, w.HWND, w.LPCWSTR, w.HANDLE)
remove_prop = bind(user32, "RemovePropW", w.HANDLE, w.HWND, w.LPCWSTR)


WINDOW_TITLES = {"dashboard": "Rendash Dashboard", "setup": "Rendash Setup"}


def window_property(config_path, view):
    key = os.path.normcase(str(Path(config_path).resolve()))
    return "Rendash." + view + "." + hashlib.sha256(os.fsencode(key)).hexdigest()


def identify_window(app, config_path, view):
    # Tk's client HWND sits inside the top-level window that the shell can activate.
    app.update_idletasks()
    window = ancestor(app.winfo_id(), GA_ROOT)
    if window:
        prop = window_property(config_path, view)
        if set_prop(window, prop, 1):
            app.bind("<Destroy>", lambda event: remove_prop(window, prop) if event.widget == app else None,
                     add="+")


class Tray(threading.Thread):
    def __init__(self, config_path, quit_if_idle):
        super().__init__(name="Rendash notification area", daemon=True)
        self.config_path = Path(config_path).resolve()
        self.quit_if_idle = quit_if_idle
        self.closing = threading.Event()
        self.started = threading.Event()
        self.ready = threading.Event()
        self.visible = False
        self.window = None
        self.view_processes = {}
        self.icon_data = None
        self.icon_version = 0
        self.taskbar_created = register_message("TaskbarCreated")

    def mark_ready(self):
        self.ready.set()
        if self.window:
            post_message(self.window, WM_READY, 0, 0)

    def close(self):
        self.closing.set()
        if self.window:
            post_message(self.window, WM_CLOSE, 0, 0)
        if self.is_alive():
            self.join(timeout=2)

    def find_view(self, view):
        prop = window_property(self.config_path, view)
        window = None
        while window := find_window(None, window, None, WINDOW_TITLES[view]):
            if get_prop(window, prop):
                return window
        return None

    def open_view(self, view):
        window = self.find_view(view)
        if window:
            show_window(window, SW_RESTORE)
            foreground(window)
            return
        process = self.view_processes.get(view)
        if process is not None and process.poll() is None:
            return
        command = [sys.executable]
        if not getattr(sys, "frozen", False):
            command.extend(["-m", "rendash_node"])
        command.extend([view, "--config", str(self.config_path)])
        if view == "setup":
            command.append("--check-only")
        try:
            self.view_processes[view] = subprocess.Popen(
                command, cwd=Path(__file__).resolve().parent.parent,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except OSError:
            LOG.exception("Could not open %s from the tray.", WINDOW_TITLES[view])
            message_box(self.window, "Reopen Rendash.exe from the extracted folder. Check that Python includes Tcl/Tk.",
                        "Could not open " + WINDOW_TITLES[view], 0x00010010)  # Foreground error

    def exit_node(self):
        if self.quit_if_idle():
            for view in WINDOW_TITLES:
                window = self.find_view(view)
                if window:
                    post_message(window, WM_CLOSE, 0, 0)
        else:
            message_box(self.window, "Wait for uploads and render jobs to finish, then choose Exit Rendash again.",
                        "Rendash is busy", 0x00010040)  # Foreground information

    def menu(self):
        point = w.POINT()
        cursor_pos(c.byref(point))
        menu = popup_menu()
        if not menu:
            return
        try:
            append_menu(menu, 0, OPEN_DASHBOARD, "Open Dashboard")
            append_menu(menu, 0, OPEN_SETTINGS, "Settings")
            append_menu(menu, 0, EXIT_RENDASH, "Exit Rendash")
            foreground(self.window)
            # TPM_RETURNCMD | TPM_RIGHTBUTTON. The null message lets the menu dismiss normally.
            choice = track_menu(menu, 0x0102, point.x, point.y, 0, self.window, None)
            post_message(self.window, WM_NULL, 0, 0)
        finally:
            destroy_menu(menu)
        if self.closing.is_set():
            return
        if choice == OPEN_DASHBOARD:
            self.open_view("dashboard")
        elif choice == OPEN_SETTINGS:
            self.open_view("setup")
        elif choice == EXIT_RENDASH:
            self.exit_node()
        else:
            notify(NIM_SETFOCUS, c.byref(self.icon_data))

    def add_icon(self):
        data = self.icon_data
        self.visible = False
        for attempt in range(30):
            if self.closing.is_set():
                return
            if notify(NIM_ADD, c.byref(data)) or notify(NIM_MODIFY, c.byref(data)):
                self.icon_version = 4 if notify(NIM_SETVERSION, c.byref(data)) else 0
                self.visible = True
                return
            if self.closing.wait(0.5):
                return
        LOG.error("Windows could not add the Rendash tray icon.")
        if self.ready.is_set():
            message_box(self.window, "The node is still running. Reopen Rendash.exe to view the dashboard. "
                        "Restart Windows Explorer to restore the tray icon.", "Rendash", 0x10030)

    def window_proc(self, window, message, wparam, lparam):
        try:
            if message == WM_CLOSE:
                end_menu()
                destroy_window(window)
                return 0
            if message == WM_DESTROY:
                if self.icon_data is not None:
                    notify(NIM_DELETE, c.byref(self.icon_data))
                    self.icon_data = None
                self.window = None
                post_quit(0)
                return 0
            if self.icon_data is not None:
                if message == WM_READY:
                    self.icon_data.tip = "Rendash render node"
                    notify(NIM_MODIFY, c.byref(self.icon_data))
                    return 0
                if self.taskbar_created and message == self.taskbar_created:
                    self.add_icon()
                    return 0
                if message == TRAY_EVENT and not self.closing.is_set():
                    event = lparam & 0xFFFF
                    click = event in (NIN_SELECT, NIN_KEYSELECT) or (event == WM_LBUTTONUP and not self.icon_version)
                    context = event == WM_CONTEXTMENU or (event == WM_RBUTTONUP and not self.icon_version)
                    if not self.ready.is_set() and (click or context):
                        message_box(window, "Checking the network, Blender and GPU. The node will be ready shortly.",
                                    "Rendash is starting", 0x10040)
                    elif click:
                        self.open_view("dashboard")
                    elif context:
                        self.menu()
                    return 0
        except Exception:
            LOG.exception("Rendash could not handle a Windows tray event.")
        return default_proc(window, message, wparam, lparam)

    def run(self):
        instance = module_handle(None)
        name = "RendashNotificationArea"
        procedure = WNDPROC(self.window_proc)
        atom = register_class(c.byref(WindowClass(procedure=procedure, instance=instance, class_name=name)))
        if not atom:
            self.started.set()
            LOG.error("Could not register the Rendash tray window: %s", c.WinError(c.get_last_error()))
            return
        icon = None
        try:
            self.window = create_window(0, name, "Rendash render node", 0, 0, 0, 0, 0,
                                        None, None, instance, None)
            if not self.window:
                raise c.WinError(c.get_last_error())
            # Ask for the notification area's small icon, not the default window size.
            width = get_system_metrics(SM_CXSMICON) or 16
            height = get_system_metrics(SM_CYSMICON) or 16
            icon = load_image(None, str(TRAY_ICON_FILE), 1, width, height, 0x0010)
            if not icon:
                LOG.warning("Tray artwork unavailable. Using the Rendash window icon.")
                icon = load_image(None, str(ICON_FILE), 1, width, height, 0x0010)
            if not icon:
                raise c.WinError(c.get_last_error())
            self.icon_data = NotifyIconData(size=c.sizeof(NotifyIconData), window=self.window, icon_id=1,
                                           flags=NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_SHOWTIP,
                                           callback=TRAY_EVENT, icon=icon, tip="Rendash · Starting…", version=4)
            if self.closing.is_set():
                return
            self.add_icon()
            self.started.set()
            if not self.visible:
                return
            message = Message()
            while (result := get_message(c.byref(message), None, 0, 0)) > 0:
                translate(c.byref(message))
                dispatch(c.byref(message))
            if result == -1:
                raise c.WinError(c.get_last_error())
        except Exception:
            LOG.exception("Rendash tray unavailable. Use Rendash Setup to manage the node.")
        finally:
            self.started.set()
            if self.window:
                destroy_window(self.window)
            if icon:
                destroy_icon(icon)
            unregister_class(name, instance)
