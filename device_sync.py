"""
Sync the connected iPhone through the Apple Devices window.

Run on its own with:  python device_sync.py

The app runs this as a child process, because Windows UI Automation is not
reliable across Streamlit's short-lived script threads. It prints one JSON
object per line:
  {"progress": "..."}                              while working
  {"ok": bool, "message": "...", "errors": [...]}  once, at the end
"""

from __future__ import annotations

import ctypes
import json
import re
import subprocess
import sys
import time

APP_ID = r"shell:AppsFolder\AppleInc.AppleDevices_nzyj5cx40ttqa!App"
PROCESS = "appledevices.exe"
# Sidebar entries for devices use the device's UDID as their automation ID.
UDID = re.compile(r"^([0-9A-F]{8}-[0-9A-F]{16}|[0-9A-F]{40})$", re.I)
SW_RESTORE = 9
WM_CLOSE = 0x0010

WINDOW_TIMEOUT = 45
START_TIMEOUT = 60
PAGE_TIMEOUT = 15
ERRORS_WAIT = 8
SYNC_TIMEOUT = 60 * 60


class SyncError(Exception):
    pass


def emit(**data) -> None:
    print(json.dumps(data), flush=True)


def find_window() -> int | None:
    """Handle of the Apple Devices window, including when it is minimised."""
    import psutil
    from pywinauto import Desktop

    pids = {p.pid for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() == PROCESS}
    # The UIA backend treats minimised windows as invisible; win32 does not.
    for win in Desktop(backend="win32").windows(title="Apple Devices", visible_only=True):
        if win.process_id() in pids:
            return win.handle
    return None


def open_window():
    """Return the Apple Devices window, launching or restoring it if needed."""
    from pywinauto import Desktop

    deadline = time.time() + WINDOW_TIMEOUT
    handle = find_window()
    if handle is None:
        # Also reopens the window when only the background process is left.
        subprocess.Popen(["explorer.exe", APP_ID])
        while handle is None and time.time() < deadline:
            time.sleep(1)
            handle = find_window()
    if handle is None:
        raise SyncError("Apple Devices did not open a window.")
    if ctypes.windll.user32.IsIconic(handle):
        ctypes.windll.user32.ShowWindow(handle, SW_RESTORE)
        time.sleep(1)
    return Desktop(backend="uia").window(handle=handle, visible_only=False).wrapper_object()


def primary_buttons(win) -> dict:
    """Main buttons by name: Sync / Stop Sync / Apply on the page, OK etc. in dialogs."""
    found = {}
    for btn in win.descendants(control_type="Button"):
        if btn.element_info.automation_id == "PrimaryButton":
            found[btn.element_info.name] = btn
    return found


def take_errors(win, buttons: dict) -> list[str]:
    """Read and close the Errors dialog. Any other dialog is left for the user."""
    messages = [
        t.element_info.name
        for t in win.descendants(control_type="Text")
        if t.element_info.automation_id == "ErrorReportMessage" and t.element_info.name
    ]
    if messages and "OK" in buttons:
        buttons["OK"].invoke()
        time.sleep(1)
    return messages


def status_text(win) -> str:
    for t in win.descendants(control_type="Text"):
        name = t.element_info.name or ""
        if name.startswith("Syncing"):
            return name
    return ""


def reopen_on_device(win):
    """Close and reopen the window, which brings it back to the iPhone page.

    Selecting the iPhone in the sidebar through UI Automation does not switch
    pages, and a real mouse click could land on another window.
    """
    devices = [
        i for i in win.descendants(control_type="ListItem")
        if UDID.match(i.element_info.automation_id or "")
    ]
    if len(devices) > 1:
        raise SyncError("More than one device is connected. Select your iPhone in Apple Devices, then try again.")
    ctypes.windll.user32.PostMessageW(win.handle, WM_CLOSE, 0, 0)
    time.sleep(3)
    return open_window()


def sync() -> list[str]:
    """Start a sync, wait for it to finish, and return the errors it reported."""
    win = open_window()
    emit(progress="Waiting for the iPhone in Apple Devices")

    # Press Sync once it is available.
    deadline = time.time() + START_TIMEOUT
    reopen_at = time.time() + PAGE_TIMEOUT
    while True:
        buttons = primary_buttons(win)
        if "Stop Sync" in buttons:  # one is already running; let it finish
            emit(progress="Waiting for a sync that is already running")
            deadline = time.time() + START_TIMEOUT
        elif "OK" in buttons and take_errors(win, buttons):  # left over from earlier
            pass
        elif set(buttons) - {"Sync", "Apply"}:
            emit(progress="Apple Devices is asking a question. Please answer it there.")
        else:
            btn = buttons.get("Sync") or buttons.get("Apply")
            if btn is None:
                # Still loading, or showing another page such as Settings.
                if reopen_at and time.time() > reopen_at:
                    win = reopen_on_device(win)
                    reopen_at = None
            elif btn.is_enabled():
                btn.invoke()
                break
        if time.time() > deadline:
            raise SyncError("The Sync button did not become available. Check that the iPhone is unlocked and trusted.")
        time.sleep(1)

    # Sync turns into Stop Sync while running, then back again.
    emit(progress="Sync started")
    began, last = False, ""
    start_deadline, deadline = time.time() + START_TIMEOUT, time.time() + SYNC_TIMEOUT
    while time.time() < deadline:
        time.sleep(0.4)
        buttons = primary_buttons(win)
        if "Stop Sync" in buttons:
            began = True
            text = status_text(win)
            if text and text != last:
                last = text
                emit(progress=text)
        elif began and buttons:
            # The Errors dialog can appear a few seconds after the sync ends.
            errors_until = time.time() + ERRORS_WAIT
            while time.time() < errors_until:
                errors = take_errors(win, primary_buttons(win))
                if errors:
                    return errors
                time.sleep(0.5)
            return []
        elif not began:
            if set(buttons) - {"Sync", "Apply"}:
                text = "Apple Devices is asking a question. Please answer it there."
                if text != last:
                    last = text
                    emit(progress=text)
                start_deadline = time.time() + START_TIMEOUT
            elif time.time() > start_deadline:
                raise SyncError("Sync was pressed, but Apple Devices did not start syncing.")
    raise SyncError("The sync did not finish within an hour.")


def main() -> None:
    try:
        errors = sync()
    except SyncError as exc:
        emit(ok=False, message=str(exc), errors=[])
    except ImportError as exc:
        emit(ok=False, message=f"Missing package: {exc.name}. Run: pip install -r requirements.txt", errors=[])
    except Exception as exc:
        print(repr(exc), file=sys.stderr)  # kept in launcher.log
        emit(ok=False, message="Lost contact with the Apple Devices window. Keep it open and try again.", errors=[])
    else:
        emit(ok=True, message="Sync finished.", errors=errors)


if __name__ == "__main__":
    main()
