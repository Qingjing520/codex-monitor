<p align="center"><img src="codex-monitor.png" width="80" height="80" alt="Codex Monitor pixel cat"></p>
<h1 align="center">Codex Monitor</h1>
<p align="center">Track tasks, token usage and conversation history across Codex CLI, desktop and IDE sessions on one PC.</p>
<p align="center"><a href="README.md">简体中文</a> · <b>English</b> · Windows x64 · <a href="LICENSE">MIT</a></p>

**[Download EXE](https://github.com/Qingjing520/codex-monitor/releases/latest/download/CodexMonitor.exe)** · [Portable ZIP](https://github.com/Qingjing520/codex-monitor/releases/latest/download/CodexMonitor-Windows-x64.zip) · [Release notes](https://github.com/Qingjing520/codex-monitor/releases/latest) · [SHA-256 checksums](https://github.com/Qingjing520/codex-monitor/releases/latest/download/SHA256SUMS.txt)

![Illustration of running tools, pending input, daily tokens and system resources](docs/overview-en.svg)

*Illustration with synthetic sessions. Downloads point to the latest published release, which may differ from the source tree.*

**Source v2.2.0** includes a WebView2 desktop window, a floating mini panel and animated pixel cat status indicators.

**Optional Windows memory optimization**. Open System resources → Optimize memory. Each run requires confirmation. There are no automatic runs.

- **Light** is the default. It clears the in-memory search cache and trims only the Monitor service.
- **Smart** trims only selected supported background apps in the same Windows session and account. The list expires after two minutes. Visible or busy apps are excluded on recheck. Research runtimes, terminals, IDEs and unknown programs are outside the supported list. Avoid selecting a browser hosting important work.
- **Deep** affects all processes including research tasks. Only this mode requests administrator approval when needed. It trims working sets, flushes modified pages and clears standby cache via Windows internal interfaces. Disk activity and temporary slowdowns are possible. Avoid using it during heavy workloads.

The report compares available system memory and ranks up to ten working set decreases and increases among readable processes in scope, matching both PID and creation time. Shared pages can count multiple times. Other applications can change memory usage during sampling. The figures are not additive. Only the latest result stays in service memory. A full or partial run has a 30-second cooldown.

- Windows watches session directories and batches file changes to refresh the tray, mini window and visible dashboard sooner. Detection starts once Codex writes local logs. Scheduled checks still run about every 5 seconds when active and 20 seconds when idle.
- If three failed refreshes lock the panel, reopen it from the tray or launch the app again after the service recovers. A healthy window keeps its current page.
- The browser and desktop share alert acknowledgments and reversals on the same local service. Other panels pick up changes on their next successful refresh. A new incident in the same session still raises an alert.
- The mini panel reads today's token count separately. It can show the last value while scanning and a dash on failure. Task counts and shutdown status keep updating.

## Quick start

1. Use Codex on the PC first. Download the EXE into a trusted folder, or extract the ZIP. The portable app needs no separate Python installation or administrator privileges.
2. The portable build is unsigned. Check the download source and compare `Get-FileHash .\CodexMonitor.exe -Algorithm SHA256` with the matching entry in the checksums above. Stop if they differ.
3. Double-click **CodexMonitor.exe**. The local dashboard opens in a dedicated WebView2 window, with a browser fallback. Choose **⚙ 设置 → 界面语言 → English**. The interface reloads and keeps original session titles and messages.
4. Click the pixel cat in the Windows tray to return to the panel. Closing the main window hides it to the tray and leaves monitoring active. Exit from the tray to stop Monitor. This clears any pending shutdown plan and leaves Codex tasks running.

## Desktop controls

- Click **Mini** or use the tray menu. Drag to move, double-click to restore the main window and right-click to change opacity, edge snapping or always-on-top. The cat reflects task status. Counts follow the tray, tokens use the local calendar day and retries cover 24 hours of unarchived sessions.
- Left-click the down arrow on the strip to expand or the up arrow in the panel header to collapse. Hovering, leaving the panel or switching apps keeps the current size. Drag the background to move the window. The layout persists when hidden and across restarts.
- With **Snap to edge** off, the panel can extend beyond the work area. A draggable portion remains visible. Re-enable snapping to bring it back inside.
- **Send test notification** shows a short report at the top of the screen, even when muted. Windows can dismiss a notification immediately. Select **Use Monitor banners** in the tray for direct task and network recovery alerts. These are independent of Windows Do not disturb. Turn off background notifications to mute them. Shutdown alerts still use Windows.
- Toggle **Keep mini window on top** from the tray or mini menu to control whether the window floats above regular apps. This setting is independent of the layout. The previous auto-collapse mode becomes a floating strip.
- Pin the main window separately. **Desktop** offers a global Ctrl + Alt + M shortcut, startup at sign-in and starting in the tray. The shortcut brings the dashboard forward. Press it again while the dashboard is active to return to the previous window and hide the dashboard (minimize without a tray). These are opt-in. Disable sign-in startup before moving the executable.
- Hiding or minimizing suspends the WebView when possible. After about five minutes, or earlier if suspension fails, Monitor releases it. Reopening reloads the page and may discard unsaved input. The mini panel, monitoring and pending shutdown plan remain active.
- Use `--mini` for the floating window, `--silent` for background startup, `--show` to bypass hidden startup or `--browser` to use the browser once. The tray can make the browser the default. A saved mini panel may reappear on startup.
- WebView2 uses separate site storage. An empty desktop profile can adopt a valid local backup on first use. Use Settings to transfer later changes. Keep the per-port window settings and WebView profile under `%LOCALAPPDATA%\.codex-monitor` private.
- Source builds use Windows x64, .NET Framework 4.8 and the WebView2 Runtime. The build downloads a pinned, checksum-verified SDK from NuGet. For offline compilation pass `--sdk <local nupkg>` to `scripts/build_host.py` or `scripts/build_windows.py`.

## Find a task or a conversation

| Goal | How |
| --- | --- |
| Check a long task | Hover over its status or open session details for elapsed time, last activity, tool calls and pending input. Background notifications work with the browser closed when the tray is available. |
| Search history | Press `/` to focus the list filter. Press `Ctrl + K` to search across conversations with the current filter text. Open a match to read or export the conversation as Markdown. |
| Organize work | Pin, favorite, tag, group by project or sort by activity and tokens. Acknowledging an alert clears that occurrence from the dashboard, desktop bar, mini panel and tray counts. Pending work remains active and new incidents are counted again. |
| Investigate disconnects | Open network health for a provider’s observed retries, timeouts, HTTP errors and recovery history. Nearby errors are grouped. These records cannot establish an overall request success rate. |
| Compare usage | Filter by CLI, App or IDE. Empty channels disappear. Totals cover rolling 24-hour, 7-day and 365-day windows. The daily chart includes today and six preceding local dates. |

The retry chart stacks attempts by recorded reason. Hover or tap a bar to see the total and a breakdown. Explicit HTTP status codes take priority. Timeouts, connection failures, DNS errors, TLS failures, transport errors, rate limits and stream errors are classified separately. Neither a timeout nor a stream error identifies which side caused it. Local network history fills gaps after log rotation. “Unclassified history” means the original evidence is no longer available. “Other” means the available record has no recognized reason.

With **All** selected, each token bar stacks CLI (blue), App (green), IDE (orange) and unknown sources (gray). The legend shows totals for the selected period. Hover or tap a bar to see its breakdown. Filtering to one source keeps its color.

For recent activity, select **Token usage → Last 15 minutes**. Each bar covers 30 seconds. The visible short-range chart checks about every five seconds even when status polling slows down. **Latest record** shows the last recorded increment for the selected channel, which can predate the chart window. **Checked** is the time of the last successful scan. Usage appears after Codex writes it to the local log.

A desktop fork can retain its CLI parent's client marker. For these `vscode` forks, the monitor looks for explicit client information or corroborating desktop records of the same build in the same store. A build shared with an IDE is ambiguous. Attribution remains per session.

Status is inferred from local records and processes. Detached scripts, missing events and a shared process can make results incomplete. Token figures depend on retained logs and recorded session origin. Cached input and reasoning tokens are subsets. Token counts alone do not determine billed costs.

Archiving, restoring and deleting require a working local Codex CLI and confirmation. Monitor may refuse a change when it cannot verify session state. Prefer archiving. Permanent deletion cannot be undone.

## Optional shutdown

With the Windows tray available, open automatic shutdown and confirm the plan separately. It starts disabled and applies once. Work and reconnect attempts keep it waiting. A confirmed failure, interruption or exhausted retry sequence counts as stopped. Uncertain coverage delays shutdown. Pending input blocks by default. Optional wait limits may leave unfinished work.

Save open documents before leaving. New work resets the countdown. Cancel from the dashboard or tray before the request reaches Windows. Closing the browser preserves the plan. Restarting Monitor clears it.

## Privacy and settings

- The service listens on IPv4 loopback. Open it through the launcher or tray for a temporary authorization link. Keep that link private and do not forward the port. Monitoring needs no model API key.
- Monitor reads the current user’s `.codex` directory and optional `CODEX_HOME`. For more roots, place a JSON array of trusted absolute paths in `homes.json` beside the executable. Keep `projects.json` and `resume-profiles.json` private as well.
- Settings can export preferences and organization data as JSON. Files may contain session IDs and labels. They omit chat content, credentials and shutdown plans. Matching session IDs are required to reuse marks on another PC.
- Local backups retain the latest and previous copies under `%LOCALAPPDATA%\.codex-monitor` by port. Check the last successful save time. After a failed write Monitor retries twice. If versions conflict, review them before choosing which to keep.
- For support, review the redacted diagnostics export. Avoid sharing settings, chat logs, authentication links or private screenshots. Manual update checks request release metadata from GitHub. Downloads and installation stay under your control.

### Advanced option · Cross-client collaboration

If your CLI and desktop sessions share work on a project, the collaboration panel shows who has claimed each task. It stays hidden until a refresh finds claims and disappears after the last claim is released. Ordinary sessions do not create claims. Interrupted tasks can leave stale entries. These records do not affect automatic shutdown.

To opt in, list project root paths in a JSON array in `projects.json` next to the application. Monitor reads `Collaboration/active/task-*.json` files containing `owner`, `task`, `start` and `paths`. Omit the configuration or use `[]` to disable the feature.

## Troubleshooting and upgrades

**Disconnected?** Check the last refresh time and retry. After restarting the service, reopen the dashboard from the tray for fresh authorization.

**No sessions?** Clear filters, check archived sessions and verify the Windows account and Codex home. Look for compatibility warnings in Settings.

**Upgrading?** Check for a pending shutdown plan before exiting. Keep your optional configuration files and replace the executable after exit. To uninstall, remove the application and its shortcuts. Optionally remove browser site data and the corresponding Monitor files for this port. Keep your Codex session directory intact.

## Run and test from source

Use Windows x64 and Python 3.11 or newer. In PowerShell, run `.\install.ps1` from the repository to create a virtual environment and desktop shortcut. For a manual setup, run the following instead.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -I -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -B -m unittest
.\.venv\Scripts\python.exe -I scripts/build_host.py
.\.venv\Scripts\python.exe -I monitor.py
```

## Build the portable app

Use a separate CPython 3.14 x64 environment. Dependencies are pinned with hashes.

```powershell
py -3.14 -m venv .build-venv
.\.build-venv\Scripts\python.exe -I -m pip install --require-hashes --only-binary=:all: -r scripts/requirements-build.txt
.\.build-venv\Scripts\python.exe -B -m unittest
.\.build-venv\Scripts\python.exe -I scripts/build_windows.py
```

The Windows workflow tests the app, checks both dashboard languages and verifies portable artifacts. It does not publish releases. Signing is optional and requires a valid code-signing certificate.

## Repository guide

[Monitoring backend](backend/) · [Dashboard](ui/) · [Windows desktop](windows/) · [Tray icons](icons/) · [Tests](tests/) · [Build scripts](scripts/)

## License

[MIT](LICENSE). The portable package includes third-party notices.
