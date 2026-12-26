# SortSense — Installation & Testing Instructions

## Quick Install (Windows 10/11 x64)

### Option A: Installer (recommended)
1. Download `SortSense-Setup.exe` from the [GitHub Actions artifact](https://github.com/Minnolter12/SortSense/actions)
2. Double-click to install (no admin rights needed; installs to `%LOCALAPPDATA%\Programs\SortSense`)
3. Launch from **Start Menu → SortSense** or the Desktop shortcut

### Option B: Portable ZIP
1. Download `SortSense-Portable.zip`
2. Extract anywhere (e.g. `D:\Tools\SortSense\`)
3. Run `SortSense.exe` — no installation step

---

## First Run

1. SortSense opens the Dashboard. If running for the first time, a welcome dialog appears.
2. Go to **Settings** → set your watch folder (default: `Downloads`).
3. Set your sorted output folder (default: `Documents\Sorted`).
4. Click **Save Settings**. Your choices are kept for the next launch.
5. Drop or save a file in the watched folder. Recognized documents are renamed and filed within a few seconds; unclear ones appear in the **Review Queue**.

---

## User Data Location

All user data lives in `%USERPROFILE%\.sortsense\`:

```
~\.sortsense\
  settings.json    — your choices on the Settings page
  rules.json       — your saved organization rules
  history.json     — move history (for Undo)
  state.json       — files waiting for review
  sortsense.log    — diagnostic log; stays on this computer
  tessdata\        — optional: extra languages for reading scans (create it yourself)
  .first_run_completed — marker file (delete to see the welcome dialog again)
```

**Uninstalling does NOT delete this folder.** Your rules and history survive uninstall/reinstall.

---

## Enable Optional AI (Ollama + Gemma)

> **SortSense works fully without this, and AI is off by default.** Gemma is only a second opinion for documents the offline engine is unsure about.

```powershell
# 1. Install Ollama: https://ollama.com/download/windows

# 2. Pull the Gemma model (several GB, only needed once)
ollama pull gemma4:e4b
```

3. In SortSense, open **Settings**, turn on the AI switch and click **Save Settings**.

Turn the switch off to stop using it.

## Read Scans in Other Languages

SortSense reads English scans out of the box. For another language, download its file from [tessdata_fast](https://github.com/tesseract-ocr/tessdata_fast) (for example `hin.traineddata` for Hindi), create the folder `%USERPROFILE%\.sortsense\tessdata`, and put it there together with `eng.traineddata` from the same page.

---

## Multi-PC Testing Checklist

For each test machine, verify:

- [ ] Installer runs without admin rights
- [ ] App launches from Start Menu shortcut
- [ ] App launches from Desktop shortcut
- [ ] Deterministic mode: drop a recognizable PDF/TXT (e.g. an electricity bill) into the watched folder → it is renamed and filed within a few seconds
- [ ] An unclear document stays in place and appears in the Review Queue
- [ ] Create a new folder such as `Documents\Electricity Bills` → the next bill goes there without a restart
- [ ] Proposal has a content-based filename (not the opaque original name)
- [ ] Approve + Execute moves the file and shows it in History
- [ ] Undo restores the file to its original path with its original name
- [ ] Reject leaves the file untouched
- [ ] A Word file, a scanned PDF and a photo of a bill are each renamed and filed
- [ ] Change the sorted folder in Settings, restart → the choice is kept
- [ ] Leave a file in the Review Queue, restart → it is still there
- [ ] Uninstall → `~\.sortsense\` survives → Reinstall → rules/history intact
- [ ] (If AI is turned on and the model is pulled) Dashboard shows "Gemma AI Active"
- [ ] (Default, AI off) Dashboard shows "Offline Engine Ready"

---

## Reporting Issues

Please include:
- Windows version (`winver`)
- SortSense version (title bar or Settings page)
- Whether Ollama is installed and which model
- Steps to reproduce
- Screenshot of the Review Queue or error dialog

Open an issue at: https://github.com/Minnolter12/SortSense/issues
