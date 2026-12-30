"""
Apple Music transfer agent (Windows, Streamlit)

Run:  streamlit run apple_music_transfer.py

Pipeline, re-checked on every run:
  1. Source folder is chosen and scanned for audio files.
  2. Apple Devices and Apple Music are running; the agent launches whichever is not.
  3. An iPhone is connected; if not, the agent stops and asks you to plug it in.
  4. Files are copied into Apple Music's "Automatically Add to Apple Music" folder,
     which imports them while the app is open.
  5. Optionally syncs the iPhone through the Apple Devices app and waits for it.
  6. Optionally moves the original files to the Recycle Bin once they are safely in
     the Apple Music library and the sync has finished.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import streamlit as st

import library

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


def run_device_sync(on_progress, *args: str) -> dict:
    """Run device_sync.py and wait for it. Returns ok, message and errors."""
    if not IS_WINDOWS:
        return {"ok": False, "message": "Sync only runs on Windows.", "errors": []}
    proc = subprocess.Popen(
        [sys.executable, str(Path(__file__).with_name("device_sync.py")), *args],
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    result = {"ok": False, "message": "This step stopped unexpectedly.", "errors": []}
    for line in proc.stdout:
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if "progress" in data:
            on_progress(data["progress"])
        elif "ok" in data:
            result = data
    proc.wait()
    return result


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


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def media_files(auto_add: Path) -> set[Path]:
    """Audio files in Apple Music's media folder, whether or not the library lists them."""
    return {
        p for p in auto_add.parent.rglob("*")
        if auto_add not in p.parents and p.suffix.lower() in SUPPORTED and p.is_file()
    }


def matching(files: list[Path], candidates: set[Path]) -> set[Path]:
    """Return the files that are byte-identical to one of the candidates."""
    by_size: dict[int, list[Path]] = {}
    for p in candidates:
        try:
            by_size.setdefault(p.stat().st_size, []).append(p)
        except OSError:
            continue  # listed in the library, but the file is gone
    found = set()
    for src in files:
        try:
            same_size = by_size.get(src.stat().st_size, [])
            if same_size:
                digest = file_hash(src)
                if any(file_hash(p) == digest for p in same_size):
                    found.add(src)
        except OSError:
            continue  # unreadable or moved mid-check: treat as not imported
    return found


def in_library(files: list[Path], auto_add: Path) -> set[Path]:
    """Return the files Apple Music lists. A file merely on disk doesn't count."""
    return matching(files, library.listed_files(auto_add) or set())


def wait_for_import(
    files: list[Path], auto_add: Path, targets: dict[Path, Path], before: set[Path], timeout: float
) -> set[Path]:
    """Wait for Apple Music to import the files. Returns the ones it imported.

    A file counts if the library lists it, or if Apple Music took it out of the
    import folder and a new identical copy appeared in the media folder.
    """
    deadline = time.time() + timeout
    while True:
        waiting = {p.name for p in auto_add.rglob("*")}
        taken = [src for src, target in targets.items() if target.name not in waiting]
        done = in_library(files, auto_add) | matching(taken, media_files(auto_add) - before)
        if len(done) == len(files) or time.time() > deadline:
            return done
        time.sleep(2)


def copy_files(files: list[Path], dest: Path) -> tuple[list[dict], dict[Path, Path]]:
    """Copy files into the import folder. Returns table rows and where each file went."""
    rows, targets = [], {}
    present = in_library(files, dest)
    for src in files:
        target = dest / src.name
        try:
            if src in present:
                rows.append({"file": src.name, "result": "already in library"})
                continue
            if target.exists() and target.stat().st_size == src.stat().st_size:
                targets[src] = target
                rows.append({"file": src.name, "result": "skipped (already waiting to import)"})
                continue
            if target.exists():
                target = dest / f"{src.stem}_{int(time.time())}{src.suffix}"
            shutil.copy2(src, target)
            targets[src] = target
            rows.append({"file": src.name, "result": "copied"})
        except Exception as exc:
            rows.append({"file": src.name, "result": f"failed: {exc}"})
    return rows, targets


def only_missing_files(errors: list[str]) -> bool:
    """True if every sync error is about library songs whose file is gone.

    Those cannot be the files just sent, which were found in the library.
    """
    return all("could not be found" in e for e in errors)


def recycle_originals(files: list[Path], auto_add: Path, imported: set[Path]) -> list[dict]:
    """Move originals to the Recycle Bin, but only those Apple Music imported."""
    from send2trash import send2trash

    media = auto_add.parent.resolve()
    safe = imported & set(matching(files, media_files(auto_add)))
    rows = []
    for src in files:
        if media in src.resolve().parents:
            result = "kept (inside the Apple Music media folder)"
        elif src not in safe:
            result = "kept (not found in the Apple Music library)"
        else:
            try:
                send2trash(str(src))
                result = "moved to Recycle Bin"
            except Exception as exc:
                result = f"kept (could not delete: {exc})"
        rows.append({"file": src.name, "result": result})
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
    auto_sync = st.checkbox("Sync the iPhone automatically afterwards", value=True)
    delete_after = st.checkbox(
        "Delete files from this computer after a successful transfer",
        value=False,
        disabled=not auto_sync,
        help="Moves the originals to the Recycle Bin once each song is in the Apple Music library "
        "and the sync has finished. Needs automatic sync. The library keeps its own copy.",
    ) and auto_sync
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

if detected and detected.parent in (folder, *folder.parents):
    st.info(
        "This folder belongs to Apple Music. Songs placed here by hand are not in your library "
        "until they are imported. Keep new songs in another folder, such as Downloads."
    )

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
        before = media_files(dest)
        rows, targets = copy_files(chosen, dest)
        st.dataframe(rows, hide_index=True, use_container_width=True)
        n_ok = sum(r["result"] == "copied" for r in rows)
        n_fail = sum(r["result"].startswith("failed") for r in rows)
        st.write("Waiting for Apple Music to import the songs...")
        imported = wait_for_import(chosen, dest, targets, before, timeout=20 + 2 * len(targets))
        if len(imported) < len(chosen):
            st.write("Apple Music did not pick up every song. Restarting it so it checks again...")
            restarted = run_device_sync(lambda text: None, "--restart-music")
            if restarted["ok"]:
                imported = wait_for_import(chosen, dest, targets, before, timeout=min(45 + 5 * len(targets), 300))
            else:
                st.warning(restarted["message"])
        n_wait = len(chosen) - len(imported)
        if n_wait:
            st.warning(
                "Apple Music has not imported these, so they will not reach the iPhone this time: "
                + ", ".join(p.name for p in chosen if p not in imported)
            )
        s4.update(
            label=f"4. Copied {n_ok}, failed {n_fail}, in library {len(imported)} of {len(chosen)}",
            state="error" if n_fail or n_wait else "complete",
        )

    # Step 5: sync
    synced = None
    if auto_sync:
        with st.status("5. Syncing to iPhone", expanded=True) as s5:
            synced = run_device_sync(lambda text: s5.update(label=f"5. {text}"))
            st.write(synced["message"])
            for err in synced["errors"]:
                st.warning(f"Apple Devices reported: {err}")
            gone = library.missing_files(dest) if synced["errors"] else []
            if gone:
                st.write(
                    f"{len(gone)} song(s) in your Apple Music library point to files that no longer exist. "
                    "Put the files back, or delete these songs in Apple Music, to stop this error:"
                )
                st.dataframe([{"song": p.stem, "missing from": str(p.parent)} for p in gone], hide_index=True)
            s5.update(
                label="5. Sync finished" if synced["ok"] else "5. Sync did not finish",
                state="complete" if synced["ok"] else "error",
            )

    # Step 6: delete originals
    if delete_after:
        with st.status("6. Deleting originals", expanded=True) as s6:
            if synced["ok"] and only_missing_files(synced["errors"]):
                rows = recycle_originals(chosen, dest, imported)
                st.dataframe(rows, hide_index=True, use_container_width=True)
                n_del = sum(r["result"] == "moved to Recycle Bin" for r in rows)
                s6.update(label=f"6. Moved {n_del} of {len(rows)} originals to the Recycle Bin", state="complete")
            else:
                st.write("The sync did not finish cleanly, so no files were deleted.")
                s6.update(label="6. Originals kept", state="error")

    if synced is None:
        st.success("Songs added. Sync your iPhone in Apple Devices when you are ready.")
    elif synced["ok"] and n_wait:
        st.warning(f"Synced, but {n_wait} of {len(chosen)} songs were not imported. See step 4.")
    elif synced["ok"]:
        st.success("Done. Check the Music app on your iPhone.")
    else:
        st.error("The songs are in Apple Music, but the iPhone was not synced. See step 5.")
    ss.running = False
