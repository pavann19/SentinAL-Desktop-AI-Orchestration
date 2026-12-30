# SentinAL companion candidate

2026-11-22: execution hardening adds live-lease write fencing, an OS execution
lock, durable per-effect receipts, Windows check-process lifetime containment,
bounded pipe capture and independent check-output postconditions. See the
[execution contract and fault demonstration](EXECUTION_RUNTIME.md) and
[hardening evidence](reports/EXECUTION_HARDENING_2026-11-22.md). Historical research
percentages do not describe this candidate.

The 2026-11-14 user-approved direction makes selected personal workflows the primary product: a cinematic Windows companion for desktop work, documents and project continuity. This supersedes the older exclusion of personal automation and strict local-only planning. Financial changes, external sending, privileged changes, publication and self-modifying code remain outside this candidate.

## Start and use

The new default interface is the companion command center. The earlier research HUD remains accessible with `?legacy=1` when running the original `main.py` backend. Its historical benchmarks do not describe this candidate.

### Desktop candidate

Build the lightweight backend using the isolated packaging environment and `scripts/build_companion.py`, then run `npm run electron:build` in `sentinal-ui`. The NSIS installer and unpacked application are written to `sentinal-ui/release-companion/`. No credentials, project data, model weights or Python installation are included from the development machine. The application bundles its own lightweight backend.

For this host, native Electron launch remains blocked even for the upstream runtime version probe; see the validation report. The bundled browser fallback is available: launch `resources/companion-backend/sentinal-companion.exe` from the installed/unpacked application, open `http://127.0.0.1:8000/`, and use `.companion_token` from `%APPDATA%/SentinAL/companion/` (or the explicitly selected `SENTINAL_DATA_DIR`). It does not require an external Python installation.

When the native runtime can launch, the desktop application connects automatically through its restricted preload bridge. Startup does not launch Ollama, download weights, open applications or start a microphone. A missing dependency leaves text and deterministic workflows available.

### Source run

From the project root, with the project environment available:

```powershell
$env:SENTINAL_DATA_DIR = 'D:\SentinAL-Companion-Data'
venv\Scripts\python.exe companion_server.py
```

After the frontend has been built, open `http://127.0.0.1:8000/`. Enter the token from `.companion_token` in the selected data folder. The token stays in browser memory. A non-secret conversation identifier persists locally so task history survives reloads.

Select **Add workspace** and choose a folder; that is enough to start. The name comes from the folder and the readable text documents at its top level are selected, skipping names that suggest secrets. Under **More settings**, change the documents and add the applications, pages and check scripts the assistant may use. Subfolders are read only if you add them.\n\nOpening a listed application, file or page runs at once, and common apps such as Chrome, Edge, Explorer, VS Code, Office, Notepad and Settings open by name without being listed (`open chrome`). Checks and hosted-model requests still wait for your approval. Checks execute selected trusted project code with your user account; they are not an OS sandbox. Executable arguments are reviewed before execution. Do not select untrusted project code.

Try:

- `Prepare my workspace` — open the listed targets; observe application processes. File/page launch requests remain **needs review** until an independent observer can prove the result.
- `Compare my selected documents` — retrieve exact source passages, with file/page/line references and content hashes. With a configured model, also prepare a cited synthesis. Without a model, the result is explicitly labelled source excerpts.
- `Resume my project` — combine recorded context, selected targets, documents and approved checks. Save the resulting session record.
- `Explain the second failure` — retrieve the second failed check from this conversation's recorded outcome, including after restart.
- `Where did I stop?` — inspect recent project and task memories.
- `Stop` or Escape — cancel pending/running tasks and speech. Already-applied effects are retained as evidence; stopping does not imply undo.

Memory can be corrected or forgotten. User corrections are labelled unverified. Removing a document selection clears source-derived cached results, task memories and notices; it does not delete the original file. This is logical removal from the current database, not secure erasure of backups or disk pages.

## AI and voice

All modes use the same local tools, permission boundary and task store:

| Mode | Behavior |
|---|---|
| Offline | Selected installed Ollama model, plus deterministic tools. No hosted reasoning fallback. |
| Hybrid (default) | Local reasoning unless the workspace explicitly prefers hosted reasoning. |
| Cloud-led | Hosted reasoning after workspace sharing consent and approval of the exact outgoing content. |

The current adapters are Ollama and Groq. Other providers require another adapter; their availability is not claimed. Set `COMPANION_GROQ_API_KEY` in the backend environment. Never enter credentials into document content, workspace configuration or prompts. Configure the selected model's input/output prices and daily USD cap. Each request reserves a conservative ceiling, including failed attempts. A zero budget or missing prices blocks hosted requests. Billing depends on the configured prices being correct; the ledger is not a provider billing reconciliation service.

**Connection details → Check available models and voice** performs a bounded availability check. It never installs or starts a model. `scripts/compare_companion_models.py` compares the three policies on frozen synthetic reasoning tasks. Hosted comparison requires explicit `--allow-cloud`, a model, prices and a positive budget. Generated answers require human quality review; generation alone is not an accuracy result.

Voice capture is opt-in, limited to eight seconds, processed locally, and presented for transcript review before submission. Audio is not retained. Spoken replies use a locally available browser/system voice. Escape stops recording without submitting the clip. The lightweight Windows bundle deliberately excludes recognition dependencies and weights; source recognition requires the optional `requirements-companion-voice.txt` profile and already-cached weights. Physical microphone accuracy, interruption latency and audible speech remain separate field checks.

## Proactive preparation and storage

Preparation is off until enabled for a workspace. While the application is running, a single supervisor checks only selected documents every minute, deduplicates changes, and prepares source excerpts and suggested next steps. It does not execute the suggestions. Pause/resume, one-hour snooze and dismiss are available in **Prepared for you**. There is no startup task, always-on service, account monitoring or overnight availability claim.

Run one candidate version per data folder. One task worker runs at a time. Limits: 20 pending tasks, 10,000 task-history records, 1,000 stored notices per workspace, 20 selected documents, five checks and eight open targets. Checks have 1–120 second deadlines, captured output is limited to 64 KiB, and tasks have a three-minute execution budget. Model requests time out after 25 seconds. These are application limits, not OS containment of trusted check scripts. At history capacity, new tasks are refused rather than silently deleting evidence.

Tasks use SQLite WAL, atomic claims, heartbeats, idempotency keys and persistent cancellation. Expired running leases become **needs review**, never automatic action retries. Approval expires after five minutes and is bound to the entire plan, conversation, workspace configuration, selected source snapshot and execution authority. Source/configuration changes invalidate it. Model output is prose; it has no path to authorize a tool or modify permissions.

The local execution lock prevents a second companion worker from claiming work
while a still-live worker owns the process lock. Every check and selected target
gets its own start/result record. Source identity is checked before each effect,
including between checks within the same task. Check snapshots cover selected
files and bounded Python/test configuration sources: at most 2,000 files and
32 MB of project bytes, with a five-second snapshot budget; executable hashing
streams at most 256 MB per selected executable. This is not a complete dependency
or filesystem attestation.

Approved checks have Windows Job Object process-tree cleanup and at most 64 KiB
of captured output. These limits do not sandbox trusted scripts' filesystem or
network access. Optional output-file predicates are checked independently of
the script's exit code and text. Open **Execution record** and **Task evidence**
on a finished task to inspect or export the result. Receipt hashes check
consistency, not authenticity against a malicious local owner.

## Backup, recovery and rollback

Use `scripts/companion_backup.py --backup-data DATA_FOLDER --output NEW_BACKUP_FOLDER` to create a consistent SQLite backup with integrity check and hash manifest. Use `--restore-from BACKUP_FOLDER --output NEW_DATA_FOLDER` to verify and restore into a new folder. Existing folders are never overwritten. Pending approvals, queued jobs and interrupted actions become **needs review** on restore; they are not replayed automatically.

Stop the application before changing its data-folder configuration. Point `SENTINAL_DATA_DIR` at the restored folder and review tasks before continuing. Backups cover the companion database, not selected source documents, models or credentials. The synthetic restore test measures only this local database procedure; it does not establish whole-machine RTO/RPO.

Pre-change source copies and hashes are retained in `_evidence/companion-20261114/before/`. To roll back implementation, review those copies against current edits and restore only the intended files. Never reset the checkout or overwrite concurrent work. Keep the companion database and prior run reports for diagnosis.

## Validation and remaining gates

Run `tests/test_companion_runtime.py` with a dedicated temporary data directory. The tests use synthetic sources and owned child processes, never original user documents. They exercise approval replay/crossover/source mutation, real check subprocesses, crash uncertainty, citations, injection, cancellation, memory/source removal, cloud consent and budget, backup/restore, pilot consent and authenticated API flows.

`scripts/companion_fixture.py --root NEW_LAB_FOLDER --port 8017` serves a synthetic workspace for real-browser checks. Its fixed token is deliberately synthetic. `scripts/companion_lab.py --output NEW_REPORT_FOLDER` runs a 15-second smoke. Only an explicit `--profile soak` selects a real 86,400-second run. The basic lab workload covers retrieval, duplicate suppression, crash uncertainty and resource/latency gates; it is not the complete model/desktop/host-lifecycle fault matrix.

The optional seven-day pilot starts only from its control in the command center. It counts local task outcomes/timing and explicit usefulness ratings. Elapsed seven-day time alone never becomes a usability PASS. The pilot and the full 24-hour acceptance run remain pending until their actual evidence exists.

Do not describe the complete fictional JARVIS vision, general desktop autonomy, live provider quality, field voice reliability or production operation as delivered.
