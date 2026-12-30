"""
Apple Music transfer agent (Windows, Streamlit)

Run:  streamlit run apple_music_transfer.py

Pipeline, re-checked on every run:
  1. Source folder is chosen and scanned for audio files.
  2. Apple Devices and Apple Music are running; the agent launches whichever is not.
  3. An iPhone is connected; if not, the agent stops and asks you to plug it in.
  4. Files are copied into Apple Music's "Automatically Add to Apple Music" folder,
     which imports them while the app is open.
  5. Optionally clicks Sync for the iPhone in the Apple Devices app.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import streamlit as st

try:
    import psutil
except ImportError:  # handled in the UI
    psutil = None

IS_WINDOWS = sys.platform == "win32"
DEFAULT_SOURCE = str(Path.home() / "Downloads")

# Apple Music for Windows imports these. FLAC, OGG, OPUS and WMA are not imported.
SUPPORTED = {".mp3", ".m4a", ".aac", ".wav", ".aif", ".aiff", ".alac", ".m4b"}
UNSUPPORTED = {".flac", ".ogg", ".opus", ".wma"}

APPS = {
    "Apple Devices": {"start_name": "Apple Devices", "proc_hint": "appledevices"},
    "Apple Music": {"start_name": "Apple Music", "proc_hint": "applemusic"},
}


# ----------------------------------------------------------------------------
# Windows helpers
# ----------------------------------------------------------------------------
def powershell(script: str, timeout: int = 25) -> str:
    """Run a PowerShell snippet and return stdout ('' on any failure)."""
    if not IS_WINDOWS:
        return ""
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return out.stdout.strip()
    except Exception:
        return ""


def is_running(proc_hint: str) -> bool:
    """True if any process name contains proc_hint (case-insensitive)."""
    if psutil is None:
        return False
    for p in psutil.process_iter(["name"]):
        name = (p.info.get("name") or "").lower().replace(" ", "")
        if proc_hint in name:
            return True
    return False


def find_app_id(start_name: str) -> str | None:
    """Look up the AppUserModelID of a Start-menu app (works for Store apps)."""
    raw = powershell(
        "Get-StartApps | Where-Object { $_.Name -eq '%s' } | "
        "Select-Object -First 1 -ExpandProperty AppID" % start_name
    )
    return raw or None


def launch_app(start_name: str) -> tuple[bool, str]:
    app_id = find_app_id(start_name)
    if not app_id:
        return False, f"'{start_name}' was not found in the Start menu. Is it installed?"
    try:
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app_id}"])
        return True, f"Launched {start_name}."
    except Exception as exc:
        return False, f"Could not launch {start_name}: {exc}"


def ensure_app_open(label: str, timeout_s: int = 40) -> tuple[bool, str]:
    cfg = APPS[label]
    if is_running(cfg["proc_hint"]):
        return True, f"{label} is already open."
    ok, msg = launch_app(cfg["start_name"])
    if not ok:
        return False, msg
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if is_running(cfg["proc_hint"]):
            time.sleep(3)  # let the window finish loading
            return True, f"{label} was not running, so it was launched."
        time.sleep(1)
    return False, f"Launched {label} but no process appeared within {timeout_s}s."


def detect_iphone() -> list[str]:
    """Return friendly names of connected Apple mobile devices (USB)."""
    script = (
        "Get-PnpDevice -PresentOnly | Where-Object { "
        "$_.InstanceId -match 'VID_05AC' -and "
        "$_.FriendlyName -match 'iPhone|iPad|Apple Mobile Device' } | "
        "Select-Object -ExpandProperty FriendlyName | ConvertTo-Json -Compress"
    )
    raw = powershell(script)
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []
    names = [data] if isinstance(data, str) else list(data)
    return sorted(set(names))


def find_auto_add_folder() -> Path | None:
    """Locate Apple Music's 'Automatically Add to ...' import folder."""
    music = Path.home() / "Music"
    candidates = [
        music / "Apple Music" / "Media" / "Automatically Add to Apple Music",
        music / "iTunes" / "iTunes Media" / "Automatically Add to iTunes",
        music / "iTunes" / "iTunes Media" / "Automatically Add to Music",
    ]
    for c in candidates:
        if c.is_dir():
            return c
    if music.is_dir():
        for root, dirs, _ in os.walk(music):
            depth = Path(root).relative_to(music).parts
            if len(depth) > 4:
                dirs[:] = []
                continue
            for d in dirs:
                if d.lower().startswith("automatically add"):
                    return Path(root) / d
    return None


def try_click_sync() -> tuple[bool, str]:
    """Best-effort click of Sync/Apply in the Apple Devices window (needs pywinauto)."""
    if not IS_WINDOWS:
        return False, "Sync automation only runs on Windows."
    try:
        from pywinauto import Desktop
    except ImportError:
        return False, "pywinauto is not installed (pip install pywinauto)."
    try:
        win = Desktop(backend="uia").window(title_re=".*Apple Devices.*")
        win.set_focus()
        for label in ("Sync", "Apply"):
            btn = win.child_window(title=label, control_type="Button")
            if btn.exists(timeout=3) and btn.is_enabled():
                btn.click_input()
                return True, f"Clicked '{label}' in Apple Devices."
        return False, (
            "Apple Devices is open, but no enabled Sync or Apply button was found. "
            "Open the iPhone, then Music, and press Sync yourself."
        )
    except Exception as exc:
        return False, f"Sync automation failed: {exc}"


# ----------------------------------------------------------------------------
# File helpers (platform independent)
# ----------------------------------------------------------------------------
@dataclass
class ScanResult:
    supported: list[Path]
    unsupported: list[Path]


def scan_folder(folder: Path, recursive: bool) -> ScanResult:
    it = folder.rglob("*") if recursive else folder.glob("*")
    supported, unsupported = [], []
    for p in sorted(it):
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        if ext in SUPPORTED:
            supported.append(p)
        elif ext in UNSUPPORTED:
            unsupported.append(p)
    return ScanResult(supported, unsupported)


def copy_files(files: list[Path], dest: Path) -> list[dict]:
    rows = []
    for src in files:
        target = dest / src.name
        try:
            if target.exists() and target.stat().st_size == src.stat().st_size:
                rows.append({"file": src.name, "result": "skipped (already there)"})
                continue
            if target.exists():
                target = dest / f"{src.stem}_{int(time.time())}{src.suffix}"
            shutil.copy2(src, target)
            rows.append({"file": src.name, "result": "copied"})
        except Exception as exc:
            rows.append({"file": src.name, "result": f"failed: {exc}"})
    return rows


def browse_for_folder(initial: str) -> str | None:
    """Native folder dialog, run in a child process so Streamlit stays happy."""
    code = (
        "import tkinter as tk\n"
        "from tkinter import filedialog\n"
        "r = tk.Tk(); r.withdraw(); r.attributes('-topmost', True)\n"
        f"print(filedialog.askdirectory(initialdir={initial!r}, title='Select folder with songs'))\n"
    )
    try:
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=300)
        return out.stdout.strip() or None
    except Exception:
        return None


# ----------------------------------------------------------------------------
# UI
# ----------------------------------------------------------------------------
st.set_page_config(page_title="iPhone Music Transfer Agent", page_icon="🎵", layout="centered")
st.title("iPhone Music Transfer Agent")
st.caption("Folder to Apple Music to iPhone, with the app and device checks handled for you.")

ss = st.session_state
ss.setdefault("source", DEFAULT_SOURCE)
ss.setdefault("running", False)

if not IS_WINDOWS:
    st.warning("This tool controls Windows apps. Start it on your Windows PC.")
if psutil is None:
    st.error("psutil is missing. Run: pip install psutil")
    st.stop()

with st.sidebar:
    st.header("Settings")
    recursive = st.checkbox("Include subfolders", value=False)
    auto_sync = st.checkbox("Try to click Sync in Apple Devices afterwards", value=True)
    detected = find_auto_add_folder()
    auto_add_str = st.text_input(
        "Apple Music auto-add folder",
        value=str(detected) if detected else "",
        help="Files copied here are imported by Apple Music while it is open.",
    )

# Step 1: folder
st.subheader("1. Source folder")
c1, c2 = st.columns([5, 1])
ss.source = c1.text_input("Folder to copy from", value=ss.source, label_visibility="collapsed")
if c2.button("Browse"):
    picked = browse_for_folder(ss.source)
    if picked:
        ss.source = os.path.normpath(picked)
        st.rerun()

folder = Path(ss.source)
if not folder.is_dir():
    st.error(f"Folder not found: {folder}")
    st.stop()

scan = scan_folder(folder, recursive)
if scan.unsupported:
    st.info(
        f"{len(scan.unsupported)} file(s) use formats Apple Music cannot import "
        f"({', '.join(sorted({p.suffix.lower() for p in scan.unsupported}))}) and will be skipped."
    )
if not scan.supported:
    st.warning("No importable audio files in this folder.")
    st.stop()

table = st.data_editor(
    [{"send": True, "file": str(p.relative_to(folder)), "size_mb": round(p.stat().st_size / 1e6, 1)} for p in scan.supported],
    column_config={"send": st.column_config.CheckboxColumn("Send")},
    disabled=["file", "size_mb"],
    hide_index=True,
    use_container_width=True,
)
chosen = [folder / r["file"] for r in table if r["send"]]
st.write(f"{len(chosen)} of {len(scan.supported)} files selected.")

go = st.button("Transfer to iPhone", type="primary", disabled=not chosen)
if go:
    ss.running = True
if ss.running and st.button("Cancel", key="cancel"):
    ss.running = False
    st.rerun()

if not ss.running:
    st.stop()

# Steps 2 to 5: the agent run
st.divider()
log = st.container()

with log:
    # Step 2: apps
    with st.status("2. Checking Apple Devices and Apple Music", expanded=True) as s2:
        all_ok = True
        for label in APPS:
            ok, msg = ensure_app_open(label)
            (st.write if ok else st.error)(("OK: " if ok else "Problem: ") + msg)
            all_ok &= ok
        s2.update(label="2. Apps ready" if all_ok else "2. App check failed", state="complete" if all_ok else "error")
    if not all_ok:
        st.error("Fix the app problem above, then press Retry.")
        st.button("Retry", key="retry_apps")
        st.stop()

    # Step 3: iPhone
    with st.status("3. Looking for your iPhone", expanded=True) as s3:
        phones = detect_iphone()
        if phones:
            st.write("Found: " + ", ".join(phones))
            s3.update(label="3. iPhone connected", state="complete")
        else:
            st.write("No iPhone detected.")
            s3.update(label="3. iPhone not found", state="error")
    if not phones:
        st.warning(
            "Plug in the iPhone with its cable, unlock it, and tap Trust if it asks. "
            "Then press Check again."
        )
        st.button("Check again", key="retry_phone", type="primary")
        st.stop()

    # Step 4: copy
    with st.status("4. Copying into Apple Music", expanded=True) as s4:
        dest = Path(auto_add_str) if auto_add_str else None
        if not dest or not dest.is_dir():
            s4.update(label="4. Auto-add folder not found", state="error")
            st.error(
                "Could not find the 'Automatically Add to Apple Music' folder. "
                "Enter its path in the sidebar (open Apple Music, Settings, Files, to see the media folder)."
            )
            st.stop()
        rows = copy_files(chosen, dest)
        st.dataframe(rows, hide_index=True, use_container_width=True)
        n_ok = sum(r["result"] == "copied" for r in rows)
        n_fail = sum(r["result"].startswith("failed") for r in rows)
        s4.update(label=f"4. Copied {n_ok}, failed {n_fail}", state="error" if n_fail else "complete")
        time.sleep(5)  # give Apple Music a moment to import

    # Step 5: sync
    if auto_sync:
        with st.status("5. Syncing to iPhone", expanded=True) as s5:
            ok, msg = try_click_sync()
            st.write(msg)
            s5.update(label="5. Sync started" if ok else "5. Sync needs a manual click", state="complete" if ok else "error")

    st.success("Done. Check the Music app on the iPhone once Apple Devices finishes syncing.")
    ss.running = False
