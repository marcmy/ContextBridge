# ContextBridge

Find a development conversation, check its latest messages, and continue it in Codex,
Claude Code or Google Antigravity Desktop. ContextBridge is a Windows-first desktop app
built with Python and PySide6. It reads local conversation history and keeps a report for
each transfer.

![The session browser](docs/screenshots/sessions.png)

## Install on Windows (x64)

1. Open [Windows installer builds](https://github.com/marcmy/ContextBridge/actions/workflows/windows-installer.yml?query=branch%3Amain) and select the latest successful run. Sign in to GitHub to download **ContextBridge-Setup-x64.msi** under **Artifacts**.
2. Double-click the MSI, select **Install**, then **Finish**. Open **ContextBridge** from Start next time.

The installer includes Python, the desktop interface and the Antigravity SDK. It installs
for your Windows account under `%LOCALAPPDATA%\Programs\ContextBridge` and leaves PATH
unchanged. Install the clients you use separately. Sending to Codex requires the Codex CLI.
The MSI is unsigned, so Windows may display an unknown publisher warning.

Close ContextBridge and run a newer MSI to update. To remove it, use **Settings → Apps →
Installed apps**. Your conversations and `~/.contextbridge` history stay in place.

<details>
<summary>Run from source or use the command line</summary>

```powershell
python -m venv .venv
.venv\Scripts\pip install -e .[gui]
.venv\Scripts\contextbridge-gui
```

You can also double-click `run_contextbridge.pyw` once `.venv` exists. Python 3.12 or newer is
required. Below 3.14, the `zstandard` package reads compressed Codex rollouts; it is installed
automatically.

To try it without touching your real sessions, point it at copies:

```powershell
.venv\Scripts\contextbridge --codex-home D:\try\.codex --claude-home D:\try\.claude --app-home D:\try\app gui
```

</details>

## A handoff

1. In **Conversations**, search by title, folder, branch or session ID with **Ctrl+F**.
   Choose a chat to preview the last eight visible messages. **History** shows previous copies
   and links. **Workspace** checks the current repository. **Details** shows IDs and paths.
2. Choose a **Send to** button. If a Claude conversation has nothing new to send to its linked
   Codex thread, **View Codex copy** takes you there.
3. Review what will be created or updated. Use **Adjust context** to change limits or
   summaries when available. A merge always requires an explicit choice.
4. Confirm the destination and select **Start transfer**. The result includes an action to
   open the destination. Past results are under **Transfers and cleanup → Transfers**.

**Include internal** reveals nested agents and Claude subprocess sessions. ContextBridge uses
session metadata to recognize them. A short prompt alone never hides a conversation.
**Include archived** also shows archived sessions. **Reset filters** restores the default view.

A completed transfer moves conversation history, nothing else. The destination agent still
needs the right code, branch and dependencies, so each handoff reports the repository's branch,
HEAD and uncommitted changes. ContextBridge never resets, cleans or stashes anything.

## Google Antigravity Desktop

Choose **Send to Antigravity** on a Codex or Claude conversation. Quit Antigravity Desktop,
review the messages and tool activity, and click **Start transfer**. Reopen Antigravity and select the new
conversation in the sidebar. ContextBridge reuses a matching local project by folder, creates
one for a source project when needed, or lists the import under **Conversations**. It preserves
the conversation title and cleans chat paste wrappers and formatting escapes from user messages.

The Windows installer includes SDK **0.1.24**. Native imports no longer require a specific
Desktop version. ContextBridge checks that Desktop is closed, validates the generated
conversation and rolls back registration if the local index is incompatible. We tested
Desktop **2.37.0** and **2.39.0**, plus offline registration against an empty copy of the
**2.40.0** index schema.

<details>
<summary>SDK setup for source installations</summary>

Install the SDK in a separate Python 3.12 environment:

```powershell
uv venv --python 3.12 "$env:LOCALAPPDATA\AntigravitySDK\.venv"
uv pip install --python "$env:LOCALAPPDATA\AntigravitySDK\.venv\Scripts\python.exe" "google-antigravity==0.1.24"
```

</details>

A native import writes visible user messages, assistant progress and replies, and paired tool
calls and results locally. Desktop groups historical tool cards under **Worked for…**. Model
reasoning and attachments are omitted. To turn an old saved Antigravity
draft into a native conversation, select it under **Transfers and cleanup → Transfers**
and click **Review import**.

To send **from Antigravity**, choose a conversation with a local text transcript and select
**Send to Codex** or **Send to Claude**. Review the project folder and change it if needed.
An unavailable or missing project defaults to your home folder. Use **Preview** to check
the visible messages and **Start transfer** to create a new conversation. The Codex route
requires the Codex CLI. The Claude route creates a Claude Code transcript and can also add
a sidebar entry to Claude Desktop.

![Sending an Antigravity conversation to Claude](docs/screenshots/antigravity.png)

The copy keeps the title, speakers and full visible text. Tool logs, attachments and model
reasoning stay in Antigravity. For a shorter text export, choose **Save a text draft instead**
and optionally change the 24,000-token estimate under **Adjust context**. A draft creates
a local file only. A previous draft can be revisited under **Transfers and cleanup** to
create a native copy from the latest source.

Antigravity Desktop history is discovered under `~/.gemini/antigravity`. You can test a copy
with `--antigravity-home <path>` before the subcommand. Each native import creates a fresh
conversation. Antigravity handoffs do not establish sync checkpoints.

![Reviewing a diverged conversation](docs/screenshots/review-diverged.png)

## What each status means

The status is always relative to the selected session.

| Status | Meaning | What you're offered |
|---|---|---|
| Not transferred | No recorded link to the other agent | A new session |
| Up to date | Neither side moved since the last checkpoint | View the copy or leave it alone |
| New work here | This session has work the other side lacks | Add only that work |
| New work elsewhere | The other side has work this one lacks | Send from the other side |
| Both changed | They diverged | A separate continuation, or a merge if you choose it |
| Copy sent | Antigravity history has already been copied | Sending again creates another copy |
| No transcript | Antigravity has no readable local user messages | Open the conversation in Antigravity and refresh |
| Destination missing | The linked session is gone | A new session |
| Source modified | History changed after it was transferred, for example by a revert | A separate continuation |
| Possible duplicate | Recorded provenance shows this is a copy | Review it under Transfers and cleanup |
| Ambiguous lineage | Records disagree or the peer changed unexpectedly | Nothing by default; you choose |

Titles and folders never decide any of this. See [how lineage works](docs/ARCHITECTURE.md) and
[what has and has not been verified](docs/ARCHITECTURE.md#verification).

## Command line

The desktop app and `contextbridge` share one backend:

```powershell
contextbridge sessions --project MyRepo
contextbridge show 01a1ab29
contextbridge plan 01a1ab29 --to claude      # preview: no writes, no billable calls
contextbridge send 01a1ab29 --to claude --yes
contextbridge send 01a1ab29 --to antigravity --yes  # creates a native conversation
contextbridge send 3699463f --to codex --yes  # copy an Antigravity conversation
contextbridge send 3699463f --to claude --strategy context_note --yes  # optional text draft
contextbridge transfers
contextbridge duplicates
```

## Transfers and cleanup

| Tab | What it's for |
|---|---|
| Transfers | Every past handoff and its report |
| Duplicates | Copies shown by recorded provenance, which you can archive |
| Archived | Everything moved aside, with **Restore** |
| Import health | Whether each import is intact: transcript present, source rollout present, Codex not ahead. It also finds imports missing from the ledger. **Remove selected** moves an import, its sidebar rows and its ledger entry to Archived. |
| Bulk import | Sends many Codex threads to Claude at once. New threads get a new session, and threads already in Claude get only their new turns. |
| Claude Desktop | Clears sidebar rows that open on "session not found", and copies rows from another account |

Nothing on these tabs deletes a transcript or a card. Everything moves to
`~/.contextbridge/archive/` and can be put back. Sessions with native Claude work can't be removed.
Bulk import runs the same checks as a single handoff, so it skips threads in use. Diverged threads
stay unticked; ticking one merges it. To keep a diverged thread separate, use **Send to Claude**.

## Merging diverged threads

When both agents have moved on, a separate continuation is recommended and already selected.
**Merge the new Codex turns into the Claude session** is the other choice. It adds the Codex turns
after Claude's own newer turns, once a backup exists, and Claude then reads both branches as one
conversation even where they disagree. Claude's turns still haven't reached Codex, so the session
then shows as having work to send. Sending it later carries only Claude's own turns. Merging only
goes from Codex to Claude.

Quit Claude Desktop before changing its rows if you can. It keeps its session list in memory and
can write rows back, and it needs a restart to show new ones.

## Keeping within the context window

A full Codex transcript can be much larger than Claude's context window. A context budget builds
a smaller working view: recent turns stay whole, large older tool output is shortened with
tool-use and result pairs kept valid, and older turns are replaced by a note. The source rollout
is never changed, so Claude can still go back to it.

Choose how earlier history is kept:

| Option | What it does | Cost |
|---|---|---|
| Evidence index (default) | Labeled excerpts of earlier requests, outcomes and diagnostic output. It quotes the history and doesn't summarize it. | None; runs offline |
| AI summary | `claude -p` summarizes the omitted history in chunks, without tools, citing source turns. Unsupported output stops the transfer. | Uses your Claude account, and you authorize each run |
| From a file | A summary you wrote or reviewed | None |
| Off | Only the note listing what was left out | None |

Budgets are estimates (UTF-8 bytes divided by two), not Claude's token counter, and they run high.
Check Claude's context meter after opening a session.

## Transcript modes

**Faithful** (the default) writes real `tool_use` and `tool_result` pairs, so a session looks like
a native one. Codex `exec` and `shell` become `Bash`, MCP tools keep their `mcp__*` names, and
anything else gets a `codex__` prefix so it can't pass for a real tool.

**Archive** flattens tool calls and output into readable text, so no foreign tool names reach the
API. Use it when you mainly want the history searchable.

## What doesn't carry over

For Codex to Claude, user and assistant turns, tool calls, tool output, timestamps and the
working directory carry over. Codex's importer flattens tool activity. The Antigravity
directions are described above. The following stay with the source.

- **Model reasoning.** Codex reasoning records, including any summaries they contain, stay in the
  source rollout. The assistant's visible replies carry over.
- **Session details:** token accounting, rate-limit snapshots, sandbox and permission profiles,
  web-search result cards and compaction history.

## Where things are kept

For linked Codex and Claude conversations, ContextBridge keeps records in several places.

- **`~/.contextbridge/`** holds the lineage database, reports, backups, handoff files and archived
  sessions.
- **`~/.claude/codex-imports.json`** lists which Codex thread went to which Claude session, and how
  far. Imports from earlier versions of this tool are recognized from this file.
- **Each Codex-to-Claude import** starts with a background note naming its source, and ends with a
  machine-readable provenance record.

Before an existing transcript is changed, a copy goes to `~/.claude/codex-import-backups/`.

## Tests

```powershell
python -m unittest discover -s tests -p "test_*.py"
```

| File | Covers |
|---|---|
| `tests/test_convert.py`, `tests/test_summary.py` | The converter, budgets and summaries |
| `tests/test_lineage_scenarios.py` | The acceptance scenarios, including Codex to Claude to Codex to Claude, on synthetic homes |
| `tests/test_maintenance.py` | Import health, removal and restore, bulk import, Claude Desktop rows and account moves |
| `tests/test_antigravity.py`, `tests/test_antigravity_import.py` | Native copies, draft exports, project matching and recovery |
| `tests/test_gui.py` | The real window, dialog and pages, driven offscreen. Skipped without PySide6. |
| `tests/test_cli.py` | The `contextbridge` command line |
| `tests/test_real_codex.py` | The real `codex app-server` in an isolated `CODEX_HOME`. Set `CONTEXTBRIDGE_REAL_CODEX=1` to run it; it makes no model calls. |

## Layout

```
src/contextbridge/                 discovery, lineage database, handoffs, reports, CLI
src/contextbridge/converter.py     Codex rollouts to Claude transcripts
src/contextbridge/context_budget.py    bounded working views
src/contextbridge/history_summary.py   evidence indexes and AI summaries
src/contextbridge/desktop_register.py  the Claude desktop app's session cards
src/contextbridge/maintenance.py   import health, removal, sidebar rows, account moves
src/contextbridge/ui/              the PySide6 interface
docs/ARCHITECTURE.md               lineage model, Codex findings, limitations, verification
```

## Build the Windows installer

On Windows x64 with Python 3.12, run these commands from the repository root.

```powershell
py -3.12 -m venv build/venv
build/venv/Scripts/python.exe -m pip install -r scripts/windows/requirements.txt
build/venv/Scripts/python.exe scripts/windows/setup.py bdist_msi
```

The output is `dist/ContextBridge-Setup-x64.msi`. The Windows installer workflow also
checks the Start shortcut, opens an isolated profile, verifies a synthetic conversation
with the bundled offline worker and uninstalls the test copy before uploading the MSI.
