# Supervised execution runtime

The companion is a durable, supervised agent execution
runtime for a single Windows user. Voice is an optional input. The useful
distinction is between a proposed action, a reviewed plan, a dispatched effect
and an independently observed outcome.

This is a local prototype. The companion runtime and the earlier research
executor are separate paths; historical task-success percentages do not certify
the newer runtime.

## Execution contract

1. A deterministic planner selects from configured documents, app/file/page
   targets and trusted Python checks. Negative or informational requests do not
   authorize checks or opening targets. Unsupported offline requests ask for
   clarification.
2. The complete plan is persisted with a content hash, workspace/source identity,
   conversation, expiry and approval requirement. Model-generated text is an
   answer, with no executable-tool channel.
3. A human approves checks and any outgoing hosted-model content; listed targets
   and common apps open without a review step. Approval is single use. Changed
   sources or configuration require a fresh plan.
4. SQLite WAL transactions admit and claim bounded work. A local OS file lock
   prevents two companion workers executing simultaneously in the same data
   folder, including when a still-live worker has an expired database lease.
5. The worker checks its live lease, cancellation and source identity before each
   effect. Expired workers cannot renew ownership, checkpoint or acknowledge
   success. Python and test-configuration source files are included in the bounded
   snapshot; this is not a complete filesystem or dependency attestation.
6. Windows check processes start suspended, join a kill-on-close Job Object and
   resume only after assignment succeeds. There is no uncontained fallback.
   Cancellation, timeout, controller loss and a parent exiting with live
   descendants terminate the owned tree.
7. Each effect has a durable start record and a separate result record. Check
   output is drained through a pipe into at most 64 KiB of memory. A fast exit
   cannot turn oversized output into a pass. A successful exit can additionally
   require independently observed file existence, absence or SHA256.
8. On worker loss, unacknowledged effects become uncertain and the task needs
   review. Completed steps remain inspectable. Recovery never automatically
   replays the interrupted action. This is not an exactly-once guarantee.

The execution lease is 30 seconds, the overall task budget is three minutes,
and individual check deadlines are 1–120 seconds. Interactive actions require an
unlocked desktop. A successful file/page launch request remains unverified when
no independent desktop observer is available.

## Try a real, bounded demonstration

From the repository root, using the existing project environment:

```powershell
venv\Scripts\python.exe scripts/companion_resilience_demo.py --output D:\SentinAL-Synthetic-Demo --repeat 3
```

The output folder must be new. All documents, state stores, effects and child
processes belong to this synthetic fixture. It does not read personal documents,
contact accounts, call hosted models, download models or start an always-on
service. The worker-crash case waits for the real lease expiry, so three
repetitions take several minutes.

The manifest declares 12 scenarios and their expected outcomes before execution:
artifact verification; zero-exit false success; duplicate delivery; changed-source
approval; mutation between checks; competing claims; stale-worker fencing;
cancellation; abrupt worker loss; hostile model prose; model outage; and restore
without replay. `PASS` means that particular invariant held. It does not mean that
the intentionally failed/blocked task accomplished its original request.

Each case retains its database, task receipts and raw case record. `report.json`
includes the candidate source hashes, unchanged-source check and repetitions.
Synthetic model transports test the authority boundary; they do not measure a
live model's reasoning quality.

For a sustained, explicitly bounded lab run:

```powershell
venv\Scripts\python.exe scripts/companion_lab.py --profile endurance --seconds 900 --output D:\SentinAL-Synthetic-Endurance
```

The endurance workload alternates cited retrieval with approved artifact checks,
suppresses duplicate submissions and records real elapsed time, task latency,
memory and store size. Source changes or predeclared gate violations fail the
run. A 15-minute result is not a 24-hour acceptance run. The separate `soak`
profile still requires 86,400 real elapsed seconds and does not cover the full
desktop/model/host-lifecycle matrix by itself.

## Expected check outputs

In workspace settings, select a trusted Python check and optionally enter the
relative output file expected from each check. A missing expected file fails the
task even if the script prints success and exits zero. Existence alone proves
only existence; use a SHA256 condition when exact bytes matter.

The API also supports these conditions in each check's `postconditions` list:

```json
[
  {"kind": "file_exists", "path": "reports/result.txt"},
  {"kind": "file_absent", "path": "scratch/temporary.txt"},
  {"kind": "file_sha256", "path": "reports/result.txt", "sha256": "<64 lowercase hex characters>"}
]
```

At most eight conditions are allowed per check. Observation is read only and
restricted to workspace-relative paths. Traversal, linked paths, alternate data
streams, credential files and databases are rejected. Hash observation reads at
most 2 MB. Checks themselves are trusted project code running with the current
user's permissions: they are **not** restricted by an OS filesystem/network
sandbox.

## Inspect and export evidence

Open a finished task's **Execution record** to inspect recorded versus uncertain
steps. **Task evidence → Download task evidence** exports the saved plan,
observations, check output and event history through the authenticated,
conversation-scoped API.

```powershell
venv\Scripts\python.exe scripts/verify_task_receipt.py D:\path\sentinal-task-ID.json
```

The verifier checks receipt consistency and the saved plan hash without executing
tools or opening a database. The receipt digest is not a signature: a person who
can rewrite the receipt can recompute it. Receipts may contain selected source
excerpts or captured check output; review them before sharing. Removing selected
documents also clears their derived step receipts and cached results in the
current store. Backups and exported files remain separate copies.

## Scope

Established by the tests: deterministic authority outside model output; immutable reviewed
plans; durable per-effect records; single-worker execution with live-lease
fencing and an OS lock; Windows process-tree cleanup; independent output-file
predicates; and explicit uncertainty rather than automatic replay after crashes.

Not established: arbitrary desktop success, security against malicious selected
check code, multi-user isolation, distributed execution, production uptime,
general model quality, complete adversarial resistance, or exactly-once effects.
The legacy research executor still has raw-shell and optional model-repair paths;
its additional regression guards are not equivalent to the companion's typed
tool boundary. Physical voice and full-duration field acceptance remain
open.

Windows lifetime behavior follows the documented
[Job Object semantics](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)
and [process assignment contract](https://learn.microsoft.com/en-us/windows/win32/api/jobapi2/nf-jobapi2-assignprocesstojobobject).
