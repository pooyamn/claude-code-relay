---
name: windows-desktop-uia
description: Use when Pouya asks a PC/WSL session (Claude or Codex) to look at or act in his Windows desktop, an app window, or his signed-in Chrome (open a tab, read a page, fill a form, press a button, read a value shown once, capture a window image). Works from WSL through hidden Windows PowerShell + UI Automation, using his existing sign-ins. Not for passwords, payments or security prompts, which stay with Pouya.
---

# Windows desktop and Chrome from WSL (UI Automation)

Relay sessions run in WSL with no browser tools. Pouya's Chrome and desktop apps run on native
Windows with his sign-ins. Windows UI Automation (UIA), driven by a **hidden** PowerShell process,
reads and operates those windows by their accessible names. It doesn't need the Claude-in-Chrome
extension or a debugging port, and it never sends keystrokes. Use it when Pouya asks for desktop,
app or Chrome work. Prefer an API, the CLI or a public fetch when one does the job.

PowerShell from WSL (it isn't on PATH):

```sh
PS=/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe
SK='C:\Users\pou\.agents\skills\windows-desktop-uia\scripts'   # Windows path to these scripts
"$PS" -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "$SK\read-window.ps1" -TitleRx 'GitHub'
```

If the native-Windows mirror of this skill is not published, copy `scripts/*.ps1` to
`/mnt/c/Users/pou/AppData/Local/Temp/<task>/` and run them from there.

## Scripts (`scripts/`)

| Script | What it does |
|---|---|
| `open-url.ps1 -Url <u>` | Opens a new tab in the existing Chrome, so its sign-ins carry over. **Brings Chrome forward**: use only when Pouya asked for browser work. |
| `read-window.ps1 -TitleRx <rx>` | Lists the Edit, Button and Text names on the page in the first Chrome window whose title matches. Read-only; start here. |
| `fill-click.ps1 -TitleRx <rx> -Json '{"Field name":"value"}' -Click '<Button name>'` | Sets fields with ValuePattern and presses a button with InvokePattern. Names come exactly from `read-window` (including `*`). |
| `capture-to-file.ps1 -TitleRx <rx> -Rx '<regex>' -Out <C:\...file>` | Writes the first page text matching `-Rx` to a file and prints only its length. Use it for secrets shown once. |
| `capture-window.ps1 -TitleRx <rx> -Out <C:\...png>` | Captures an image of the window without activating it. Read the PNG through `/mnt/c/...`. |

A window title is the active tab's title plus `- Google Chrome`. UIA sees the **active tab of each
window**. After `open-url`, the new tab is active, so match its page title.

## Workflow

1. `read-window` to learn the exact accessible names. Don't guess.
2. `fill-click` to change one step, then `read-window` again to confirm the result before the next step.
3. Values shown once (API secrets, tokens, app passwords): `capture-to-file`. Then move the value
   into its destination with a script that never prints it, check its format, and delete the temp
   file. Never put it in chat, logs or a commit. Say only where it went.
4. Close nothing you didn't open. Don't rearrange, maximize or focus Pouya's windows beyond
   `open-url`.

## Rules

- **Hidden processes only** (`-WindowStyle Hidden`), following the global launch policy. No `start`,
  no `cmd /k`, no new terminal windows.
- **Never type or handle Pouya's passwords, 2FA codes or recovery data.** When a page asks for
  re-authentication ("verify it's you", sudo mode, a password field), stop. Tell Pouya which tab
  needs him, and continue after he says done.
- **Stop and ask** before anything that spends money, sends messages or email for him, publishes,
  deletes, changes security settings beyond what he asked for, or accepts terms.
- **Read what you set:** confirm each change with `read-window`, and report the facts (for example
  "app created, client ID X; secret in `<file>`").
- If UIA can't find a control (a canvas or custom-drawn UI), use `capture-window` to look, and tell
  Pouya rather than falling back to synthetic mouse clicks or keystrokes.
- If Pouya already uses the Claude-in-Chrome extension or the desktop app's browser in a native
  Windows session, that path is fine there. This skill is for WSL and relay sessions.

## Proven uses

- Reading a JLCPCB order page (form values, BOM rows) and capturing its placement previews.
- Creating a GitHub OAuth app (fill the form, register, generate the secret, capture it to the env file).
- Opening Google's app-password page, which stopped at "verify it's you" for Pouya to sign in.
