"""
Sync the connected iPhone through the Apple Devices window.

Run on its own with:  python device_sync.py
Restart Apple Music:   python device_sync.py --restart-music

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
MUSIC_APP_ID = r"shell:AppsFolder\AppleInc.AppleMusicWin_nzyj5cx40ttqa!App"
MUSIC_PROCESS = "applemusic.exe"
# Owns the library and watches the import folder. Exits once both apps are closed.
AGENT_PROCESS = "amplibraryagent.exe"
# Sidebar entries for devices use the device's UDID as their automation ID.
UDID = re.compile(r"^([0-9A-F]{8}-[0-9A-F]{16}|[0-9A-F]{40})$", re.I)
SW_RESTORE = 9
WM_CLOSE = 0x0010

WINDOW_TIMEOUT = 45
START_TIMEOUT = 60
PAGE_TIMEOUT = 15
ERRORS_WAIT = 8
IDLE_FOR = 3
ATTEMPTS = 2
QUESTION = "Apple Devices is asking a question. Please answer it there."
SYNC_TIMEOUT = 60 * 60


class SyncError(Exception):
    pass


_last: dict = {}


def emit(**data) -> None:
    """Print a message, skipping repeats of the previous one."""
    global _last
    if data != _last:
        _last = data
        print(json.dumps(data), flush=True)


def pids_of(process: str) -> set[int]:
    import psutil

    return {p.pid for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() == process}


def find_window(title: str = "Apple Devices", process: str = PROCESS) -> int | None:
    """Handle of an Apple app's window, including when it is minimised."""
    from pywinauto import Desktop

    pids = pids_of(process)
    # The UIA backend treats minimised windows as invisible; win32 does not.
    for win in Desktop(backend="win32").windows(title=title, visible_only=True):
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


def take_errors(win) -> list[str]:
    """Read and close the Errors dialog. Any other dialog is left for the user."""
    messages = [
        t.element_info.name
        for t in win.descendants(control_type="Text")
        if t.element_info.automation_id == "ErrorReportMessage" and t.element_info.name
    ]
    # The OK button can appear slightly after the message.
    close_by = time.time() + 5
    while messages and time.time() < close_by:
        ok = primary_buttons(win).get("OK")
        if ok:
            ok.invoke()
            time.sleep(1)
            break
        time.sleep(0.3)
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


def press_sync(win):
    """Press Sync once Apple Devices is idle. Returns the window, which may be reopened."""
    deadline = time.time() + START_TIMEOUT
    reopen_at = time.time() + PAGE_TIMEOUT
    idle_since = None
    while time.time() < deadline:
        buttons = primary_buttons(win)
        btn = buttons.get("Sync") or buttons.get("Apply")
        if "Stop Sync" in buttons:
            # Apple Devices also starts syncs by itself. Let this one finish.
            idle_since = None
            deadline = time.time() + START_TIMEOUT
            emit(progress="Waiting for a sync that is already running")
        elif set(buttons) - {"Sync", "Apply"}:
            idle_since = None
            if not take_errors(win):  # an Errors dialog left over from earlier
                emit(progress=QUESTION)
        elif btn is None:
            # Still loading, or showing another page such as Settings.
            idle_since = None
            if reopen_at and time.time() > reopen_at:
                win = reopen_on_device(win)
                reopen_at = None
        elif btn.is_enabled():
            # Sync and Stop Sync are the same button, so pressing it just as
            # another sync starts would cancel that one. Wait until it settles.
            idle_since = idle_since or time.time()
            if time.time() - idle_since >= IDLE_FOR and btn.window_text() in ("Sync", "Apply"):
                btn.invoke()
                return win
        time.sleep(0.5)
    raise SyncError("The Sync button did not become available. Check that the iPhone is unlocked and trusted.")


def wait_for_sync(win) -> bool:
    """Wait for the sync to end. Returns False if it was cancelled."""
    began = cancelled = False
    start_deadline, deadline = time.time() + START_TIMEOUT, time.time() + SYNC_TIMEOUT
    while time.time() < deadline:
        time.sleep(0.4)
        text = status_text(win)
        buttons = primary_buttons(win)
        if text:
            emit(progress=text)
            cancelled = cancelled or "cancel" in text.lower()
        # Sync turns into Stop Sync while running, then back again.
        if "Stop Sync" in buttons:
            began = True
        elif began and buttons and not text:
            return not cancelled
        elif not began:
            if set(buttons) - {"Sync", "Apply"}:
                emit(progress=QUESTION)
                start_deadline = time.time() + START_TIMEOUT
            elif time.time() > start_deadline:
                raise SyncError("Sync was pressed, but Apple Devices did not start syncing.")
    raise SyncError("The sync did not finish within an hour.")


def sync() -> list[str]:
    """Start a sync, wait for it to finish, and return the errors it reported."""
    win = open_window()
    emit(progress="Waiting for the iPhone in Apple Devices")
    for _ in range(ATTEMPTS):
        win = press_sync(win)
        emit(progress="Sync started")
        if wait_for_sync(win):
            # The Errors dialog can appear a few seconds after the sync ends.
            errors_until = time.time() + ERRORS_WAIT
            while time.time() < errors_until:
                errors = take_errors(win)
                if errors:
                    return errors
                time.sleep(0.5)
            return []
        emit(progress="The sync was cancelled. Trying again")
    raise SyncError("The sync was cancelled before it finished.")


def restart_music() -> list[str]:
    """Close both Apple apps and reopen Apple Music, so it checks its import folder again.

    The library agent can stop noticing new files. It only exits when both apps
    are closed. Nothing is force-quit, and playback or a sync is never interrupted.
    """
    from pywinauto import Desktop

    music = find_window("Apple Music", MUSIC_PROCESS)
    devices = find_window()
    if music:
        win = Desktop(backend="uia").window(handle=music, visible_only=False).wrapper_object()
        for btn in win.descendants(control_type="Button"):
            if btn.element_info.automation_id == "TransportControl_PlayPauseStop" and btn.element_info.name != "Play":
                raise SyncError("Apple Music is playing. Stop the music, then transfer again.")
    if devices:
        win = Desktop(backend="uia").window(handle=devices, visible_only=False).wrapper_object()
        if "Stop Sync" in primary_buttons(win):
            raise SyncError("A sync is running. Wait for it to finish, then transfer again.")
    for handle in (music, devices):
        if handle:
            ctypes.windll.user32.PostMessageW(handle, WM_CLOSE, 0, 0)
    deadline = time.time() + 60
    while pids_of(AGENT_PROCESS) or pids_of(MUSIC_PROCESS):
        if time.time() > deadline:
            subprocess.Popen(["explorer.exe", MUSIC_APP_ID])
            raise SyncError("Apple Music did not close fully. Restart the PC, then transfer again.")
        time.sleep(1)
    subprocess.Popen(["explorer.exe", MUSIC_APP_ID])
    return []


def main() -> None:
    restart = "--restart-music" in sys.argv[1:]
    try:
        errors = restart_music() if restart else sync()
    except SyncError as exc:
        emit(ok=False, message=str(exc), errors=[])
    except ImportError as exc:
        emit(ok=False, message=f"Missing package: {exc.name}. Run: pip install -r requirements.txt", errors=[])
    except Exception as exc:
        print(repr(exc), file=sys.stderr)  # kept in launcher.log
        emit(ok=False, message="Lost contact with the Apple apps. Keep them open and try again.", errors=[])
    else:
        emit(ok=True, message="Apple Music restarted." if restart else "Sync finished.", errors=errors)


if __name__ == "__main__":
    main()
