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
4. Click **Save**. These choices last until the app is closed; to keep them, set `SORTSENSE_WATCHED_DIR` and `SORTSENSE_SORTED_DIR`.
5. Drop or save a file in the watched folder. Recognized documents are renamed and filed within a few seconds; unclear ones appear in the **Review Queue**.

---

## User Data Location

All user data lives in `%USERPROFILE%\.sortsense\`:

```
~\.sortsense\
  rules.json       — your saved organization rules
  history.json     — move history (for Undo)
  first_run        — marker file (delete to re-trigger welcome dialog)
```

**Uninstalling does NOT delete this folder.** Your rules and history survive uninstall/reinstall.

---

## Enable Optional AI (Ollama + Gemma)

> **SortSense works fully without this, and AI is off by default.** Gemma is only a second opinion for documents the offline engine is unsure about.

```powershell
# 1. Install Ollama: https://ollama.com/download/windows

# 2. Pull the Gemma model (several GB, only needed once)
ollama pull gemma4:e4b

# 3. Turn AI on, then start SortSense from a new session
setx SORTSENSE_ENABLE_AI true
```

The AI switch in **Settings** does the same until the app is closed. To turn AI off again: `setx SORTSENSE_ENABLE_AI false`.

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
- [ ] Uninstall → `~\.sortsense\` survives → Reinstall → rules/history intact
- [ ] (If AI is turned on and the model is pulled) Dashboard shows "Gemma AI Active"
- [ ] (Default, AI off) Dashboard shows "Deterministic Mode"

---

## Reporting Issues

Please include:
- Windows version (`winver`)
- SortSense version (title bar or Settings page)
- Whether Ollama is installed and which model
- Steps to reproduce
- Screenshot of the Review Queue or error dialog

Open an issue at: https://github.com/Minnolter12/SortSense/issues
