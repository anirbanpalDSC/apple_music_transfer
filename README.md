# iPhone Music Transfer

A small Windows app that copies local audio files into your Apple Music library and then starts a sync to your iPhone, so the songs show up in the Music app rather than in Files.

It runs in your browser using [Streamlit](https://streamlit.io/).

> [!WARNING]
> An iPhone can sync music with only one computer library at a time. If your phone's music was synced from another computer, syncing from this one can replace it. The app clicks Sync for you by default, so untick **Try to click Sync in Apple Devices afterwards** in the sidebar if you want to check first.

## Requirements

- Windows 10 or 11
- [Apple Music](https://apps.microsoft.com/detail/9PFHDD62MXS1) and [Apple Devices](https://apps.microsoft.com/detail/9NP83LWLPZ9K) from the Microsoft Store
- Python 3.10 or newer
- An iPhone connected by USB, unlocked and trusted

## Install

```bash
git clone https://github.com/anirbanpalDSC/apple_music_transfer.git
cd apple_music_transfer
pip install -r requirements.txt
```

## One-time setup

1. Open Apple Music once so that it creates its media folder.
2. In Apple Devices, select your iPhone, open **Music**, tick **Sync music onto [your iPhone]**, choose what to sync, and click **Apply**.

If the sync option is unavailable, check whether **Sync Library** is turned on in the iPhone's Music settings.

## Run

```bash
streamlit run apple_music_transfer.py
```

Or double-click `launch_app.bat`, which serves the app at <http://localhost:8765>.

To get a shortcut that starts the app without a console window, run this once:

```bash
powershell -ExecutionPolicy Bypass -File create_shortcut.ps1
```

It creates `iPhone Music Transfer.lnk` in the project folder. Run it again if you move the folder.

## What it does

1. Scans the folder you choose. The default is your Downloads folder.
2. Opens Apple Devices and Apple Music if they aren't running.
3. Checks that an iPhone is connected, and stops if it isn't.
4. Copies the selected files into Apple Music's "Automatically Add to Apple Music" folder, which Apple Music imports from while it is open. Your original files stay where they are.
5. Tries to click **Sync** or **Apply** in Apple Devices. If it can't find the button, click it yourself.

## Supported formats

| Imported | Skipped |
| :--- | :--- |
| MP3, M4A, AAC, WAV, AIF, AIFF, ALAC, M4B | FLAC, OGG, OPUS, WMA |

## Troubleshooting

- **Auto-add folder not found:** enter its path in the sidebar. It is usually `Music\Apple Music\Media\Automatically Add to Apple Music` in your user folder.
- **Songs appear under Unknown Artist:** the files have no artist tags. Edit the song info in Apple Music.
- **The app doesn't open from the shortcut:** look in `launcher.log` in the project folder. `launch_app.bat` uses `%USERPROFILE%\anaconda3` if it exists, so install the requirements into that Python.
