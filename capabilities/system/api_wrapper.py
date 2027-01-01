# api_wrapper.py
# Deterministic Backend Interface for SentinAL
# Replaces the ReAct agent with a strict extracted intent pipeline.
# V2.0 — Fix 3.12: process_command is now async to avoid blocking the ASGI event loop.
# V2.1 — Fix [observe-wire]: STAGE 3 now calls execute_pipeline_observed()
#         instead of execute_pipeline() directly — see comment at that call site.

import asyncio
import os
import re
import time
from functools import partial
from typing import Any

from agentic_core.tracing import traced_step

# How long observe_postcondition() may poll before calling a browser navigation
# failed. Configurable like the executor's other timing knobs (EXECUTOR_STEP_DELAY,
# GUI_FOCUS_WAIT, EXECUTOR_MAX_REPLANS) so it can be tuned per machine, and set to
# 0 to disable the browser checks entirely without a code change. A verified result
# returns immediately, so this is the cost of a FAILURE, not of normal operation.
_BROWSER_SETTLE_MS = float(os.getenv("OBSERVER_BROWSER_SETTLE_MS", "6000"))

# Same reasoning as the browser settle window, needed for a different failure
# mode: benchmark task multi_open_two_apps ("open notepad and calculator", two
# ApplicationLaunchIntent steps back-to-back) failed 0/3 on effect_not_observed.
# A single launch is normally fast enough to beat a single postcondition check;
# two launches in quick succession shift that timing enough for the second
# check to fire before its process has actually appeared. Kept separate from
# _BROWSER_SETTLE_MS (rather than reusing it) since process startup and page
# rendering are different costs with no reason to share one tuning knob.
_APP_LAUNCH_SETTLE_MS = float(os.getenv("OBSERVER_APP_LAUNCH_SETTLE_MS", "5000"))


def _site_label(target: str) -> str | None:
    """
    Reduces a URL or mnemonic to the label a browser window title is likely to
    contain: "https://www.youtube.com/watch?v=x" -> "youtube", "github" -> "github".

    Deliberately returns the bare second-level label rather than the full host.
    Window titles are page titles ("YouTube", "GitHub · Where software is built"),
    which contain the brand but essentially never the full hostname, so matching
    on "www.youtube.com" would fail on a page that is plainly open.
    """
    if not target:
        return None
    raw = target.strip()

    host = raw
    if "//" in host:
        host = host.split("//", 1)[1]
    host = host.split("/", 1)[0].split("?", 1)[0].split(":", 1)[0]
    if not host:
        return None

    parts = [p for p in host.split(".") if p and p.lower() != "www"]
    if not parts:
        return None

    # Drop the TLD only when there is something else to keep, so a bare mnemonic
    # ("github", "spotify") survives intact while "youtube.com" -> "youtube".
    label = parts[-2] if len(parts) >= 2 else parts[0]
    return label.lower() or None


def _mkdir_target_from_command(command: str) -> str | None:
    """Extracts the one path operand from simple Windows mkdir/md commands."""
    if not command:
        return None

    command = os.path.expandvars(command.strip())
    match = re.match(
        r"^(?:mkdir|md)\s+(?P<path>\"[^\"]+\"|'[^']+'|.+?)\s*$",
        command,
        flags=re.IGNORECASE,
    )
    if not match:
        return None

    raw_path = match.group("path").strip()
    if not raw_path.startswith(('"', "'")) and any(ch.isspace() for ch in raw_path):
        return None
    path = raw_path.strip('"').strip("'")
    if not path:
        return None
    if os.path.isabs(path):
        return os.path.abspath(path)
    return os.path.abspath(os.path.join(os.getcwd(), path))


def _derive_expected_state(step: dict) -> dict | None:
    """Derive supported verification predicates from executable action fields.

    Process/path checks and bounded UI settling provide scoped observations, not
    proof of causality. An already-present process or window can satisfy a check.
    Unsupported actions receive no invented predicate."""
    if not isinstance(step, dict):
        return None

    intent = step.get("intent")
    target = str(step.get("target", "") or "").strip()

    # ── ApplicationLaunchIntent: the app's process must now exist ──────────────
    if intent == "ApplicationLaunchIntent":
        if not target:
            return None
        basename = os.path.basename(target.replace("\\", "/").rstrip("/\\"))
        return (
            {"process_name": basename, "settle_timeout_ms": _APP_LAUNCH_SETTLE_MS}
            if basename else None
        )

    # ── FileDeletionIntent: the path must now be gone ─────────────────────────
    # Mirrors the executor's own resolution (abspath, cwd-relative if not
    # absolute) so the observer checks the exact path the executor acted on,
    # not a differently-resolved one that would spuriously "verify".
    if intent == "FileDeletionIntent":
        if not target:
            return None
        full_path = os.path.abspath(target) if os.path.isabs(target) else os.path.abspath(os.path.join(os.getcwd(), target))
        return {"path_absent": full_path}

    # ── ProcessManagementIntent: only "kill" has a verifiable postcondition ────
    # "list" is read-only — there is no state change to confirm, and asserting
    # one would be a fabricated check that could only ever produce noise.
    if intent == "ProcessManagementIntent":
        action = str(step.get("action", "list") or "list").lower().strip()
        if action == "kill" and target:
            return {"process_absent": target}
        return None

    # ── ProjectScaffoldIntent: the project directory must now exist ───────────
    if intent == "ProjectScaffoldIntent":
        project_name = str(step.get("project_name", "") or "").strip()
        if not project_name:
            return None
        location = str(step.get("location", "") or "").strip()
        base = location if location else os.getcwd()
        return {"path_exists": os.path.abspath(os.path.join(base, project_name))}

    # ── GeneralizedOSIntent: only simple directory creation is verifiable ─────
    # This intent can run arbitrary shell and GUI actions, so most effects are
    # not safe to infer here. The narrow safe case is a single shell action whose
    # command is exactly mkdir/md with one path operand: the executor runs that
    # command synchronously, and the directory's existence is a deterministic OS
    # fact. Other shell commands, GUI actions, Explorer opens, and visible
    # install commands are deliberately left uncovered because "not verified"
    # would not reliably mean "did not happen".
    if intent == "GeneralizedOSIntent":
        actions = step.get("actions")
        if not isinstance(actions, list) or len(actions) != 1:
            return None
        action = actions[0]
        if not isinstance(action, dict) or str(action.get("type", "") or "").lower().strip() != "shell":
            return None
        payload = str(action.get("payload", "") or "").strip()
        value = str(action.get("value", "") or "").strip()
        if value:
            command_value = os.path.expandvars(value)
            if " " in command_value and not command_value.startswith(('"', "'")):
                command_value = f'"{command_value}"'
            command = f"{payload} {command_value}".strip()
        else:
            command = payload
        mkdir_target = _mkdir_target_from_command(command)
        return {"path_exists": mkdir_target} if mkdir_target else None

    # ── Browser intents: a window for the site must appear within the settle window ──
    if intent == "WebNavigationIntent":
        label = _site_label(target)
        return {"window_title": label, "settle_timeout_ms": _BROWSER_SETTLE_MS} if label else None

    if intent == "MediaStreamingIntent":
        # Platform lives in step["value"], defaulting to youtube — mirrors
        # executor._resolve_url_template(step, default_platform="youtube") so the
        # observer looks for the site the executor actually opened.
        platform = str(step.get("value", "") or "youtube").lower().strip()
        label = _site_label(platform)
        return {"window_title": label, "settle_timeout_ms": _BROWSER_SETTLE_MS} if label else None

    # ── WindowManagementIntent: only the screenshot branch is verifiable ───────
    # The handler picks its action via an LLM classification at EXECUTION time,
    # so this derivation site cannot generally know what will happen. The one
    # safe exception is an explicit "screenshot" in the request: that is the same
    # signal handle_window_management()'s own no-LLM fallback keys on
    # (action = "screenshot" if "screenshot" in prompt_text.lower()), so deriving
    # from it cannot disagree with the handler more often than the handler
    # disagrees with itself. Snap/minimize/maximize leave no durable artifact to
    # check and are deliberately left alone.
    if intent == "WindowManagementIntent":
        request = f"{step.get('prompt', '') or ''} {target}".lower()
        if "screenshot" not in request:
            return None
        from config.paths import known_folder
        desktop = known_folder("Desktop") or os.path.join(os.path.expanduser("~"), "Desktop")
        return {
            "glob_recent": os.path.join(desktop, "SentinAL_Screenshot_*.png"),
            "within_seconds": 120,
            "settle_timeout_ms": 3000,
        }

    # ── DataModelingIntent: the EDA handler saves a real heatmap PNG to DATA_DIR ──
    # Same shape as the WindowManagementIntent screenshot check below: the exact
    # filename embeds a stem derived from the resolved CSV path plus a call-time
    # timestamp, which this derivation site cannot recompute without duplicating
    # the handler's own filename resolution (_safe_stem + _resolve_csv_path) — and
    # a second, independently-arrived-at resolution could disagree with the
    # handler's, which is the same trap SysUtilityIntent is skipped for below. A
    # wildcard glob scoped to the intent's fixed filename prefix, with freshness
    # bounded by settle/within_seconds, is conclusive without that duplication.
    if intent == "DataModelingIntent":
        from config.paths import DATA_DIR
        return {
            "glob_recent": os.path.join(DATA_DIR, "SentinAL_EDA_*.png"),
            "within_seconds": 120,
            "settle_timeout_ms": 3000,
        }

    # ── AcademicResearchIntent: the summarizer saves a real .txt to DATA_DIR ────
    # Same reasoning and same wildcard-by-prefix approach as DataModelingIntent
    # above — see capabilities/developer/academic_research.py's own docstring,
    # which anticipated this: "the postcondition is a filesystem check on the
    # summary."
    if intent == "AcademicResearchIntent":
        from config.paths import DATA_DIR
        return {
            "glob_recent": os.path.join(DATA_DIR, "SentinAL_Summary_*.txt"),
            "within_seconds": 120,
            "settle_timeout_ms": 3000,
        }

    # ── SchedulerIntent: routes deterministically on prompt keywords, same as ──
    # the handler itself (handle_scheduler() checks _LIST_TRIGGERS, then
    # _CANCEL_TRIGGERS, else falls through to add) — reusing that exact
    # precedence and those exact trigger lists means this cannot disagree with
    # the handler more often than the handler disagrees with itself, the same
    # principle WindowManagementIntent's screenshot check relies on above.
    # "list" is read-only, like ProcessManagementIntent's list action — no
    # postcondition. "cancel"/"add" reuse scheduler.py's own keyword-cleaning
    # (_cancel_keyword, _clean_description) rather than re-deriving it, so a
    # second, independently-arrived-at cleaning can't drift from the one the
    # handler actually searches with.
    if intent == "SchedulerIntent":
        from capabilities.system.scheduler import (
            _cancel_keyword,
            _clean_description,
            request_kind,
        )
        kind = request_kind(str(step.get("prompt", "") or ""))
        if kind == "list":
            return None

        if kind == "cancel":
            keyword = _cancel_keyword(target, step.get("prompt", "") or "")
            return {"task_cancelled": keyword} if keyword else None

        description = _clean_description(target, step.get("prompt", "") or "")
        return {"task_description_recent": description, "within_seconds": 30} if description else None

    # Evaluated and intentionally skipped:
    # SysUtilityIntent: action is classified inside the handler at execution time; deriving registry checks from prompt text could disagree and duplicate side effects.
    # MediaControlIntent: volume/playback virtual keys leave no durable OS-state fact where "not verified" reliably means the keypress failed.
    # DictationIntent: typed text lands in whichever app has focus, with no reliable generic OS-state readback.
    # DependencyInstallIntent: supervised asynchronously via the process supervisor (sentinel + real PID), not the synchronous postcondition observer this function feeds — see capabilities/developer/dependency_installer.py.
    # CodeActIntent: completion is already supervised by the same sentinel-file mechanism, so a second postcondition layer would duplicate it.
    # InformationRetrievalIntent, ConversationalIntent, ContinuationIntent: read-only/conversational outputs have no durable OS-state postcondition.
    return None


def _paths_for_step(step: dict) -> list[str]:
    """
    The host filesystem path(s) a step is about to write to, when that is
    reliably derivable from the step dict — for pre-action snapshots.
    Returns [] when the write target can't be known in advance (arbitrary
    shell, GUI actions, CodeAct — the same unpredictability
    _derive_expected_state() already declines to guess at).

    Reuses the exact resolution _derive_expected_state() uses so the snapshot
    covers the path the executor actually touches, not a differently-resolved
    one.
    """
    if not isinstance(step, dict):
        return []
    intent = step.get("intent")
    target = str(step.get("target", "") or "").strip()

    if intent == "FileDeletionIntent" and target:
        full = os.path.abspath(target) if os.path.isabs(target) else os.path.abspath(os.path.join(os.getcwd(), target))
        return [full]

    if intent == "ProjectScaffoldIntent":
        project_name = str(step.get("project_name", "") or "").strip()
        if not project_name:
            return []
        location = str(step.get("location", "") or "").strip()
        base = location if location else os.getcwd()
        return [os.path.abspath(os.path.join(base, project_name))]

    if intent == "GeneralizedOSIntent":
        actions = step.get("actions")
        if isinstance(actions, list) and len(actions) == 1 and isinstance(actions[0], dict):
            a = actions[0]
            if str(a.get("type", "") or "").lower().strip() == "shell":
                payload = str(a.get("payload", "") or "").strip()
                value = str(a.get("value", "") or "").strip()
                if value:
                    cv = os.path.expandvars(value)
                    if " " in cv and not cv.startswith(('"', "'")):
                        cv = f'"{cv}"'
                    command = f"{payload} {cv}".strip()
                else:
                    command = payload
                tgt = _mkdir_target_from_command(command)
                return [tgt] if tgt else []
        return []

    if intent in ("DataModelingIntent", "AcademicResearchIntent"):
        # These append a timestamped file to DATA_DIR — snapshot the directory
        # (entry manifest), so rollback removes exactly the file the step added.
        from config.paths import DATA_DIR
        return [DATA_DIR]

    return []


async def process_command(prompt: str, *, autonomous: bool = False,
                          confirm_token: str | None = None, owner: str = 'local',
                          cancel_event=None, given_steps: list | None = None,
                          always_confirm: bool = False, internal: bool = False) -> dict[str, Any]:
    """Route a request through validation, exact-action confirmation and observed execution.

    internal marks one action of a larger goal (agentic_core/agent.py): it is not itself a
    conversation turn. given_steps are that action's exact steps, and always_confirm asks
    the user even where the tier alone would not.

    Autonomous T2/T3 actions are denied. An approval runs the saved plan that was
    reviewed, for the same requester, and never repairs or replans it. Resolved
    dependencies and replans must pass authorization again."""
    from agentic_core.execution_authority import (
        ExecutionAuthority,
        action_fingerprint,
        resolve_action,
        run_with_authority,
        validate_resolved_steps,
    )
    from agentic_core.executor import (
        FAILURE_CATEGORY_POSTCONDITION_MISMATCH,
        execute_pipeline_observed,
    )
    from agentic_core.processor import extract_intent

    if confirm_token is not None and not internal and not autonomous:
        from agentic_core import agent
        if agent.is_paused(confirm_token):
            resumed = await agent.resume(confirm_token, prompt, cancel_event=cancel_event, owner=owner)
            if resumed["execution"] != "PendingConfirmation":
                _remember_interaction(prompt, resumed, "", autonomous)
            return resumed

    # 1. Initialize output structure
    _t0 = time.monotonic()
    meaning = prompt  # the request with words like "it" filled in
    busy = None  # why the reasoning model could not take a request that needs it
    output: dict[str, Any] = {
        "input": prompt,
        "steps": [],
        "validation": "N/A",
        "execution": "N/A",
        "response": ""
    }

    try:
        with traced_step("pipeline.process_command", prompt_len=len(prompt)):
            # ── STAGE 1: INTENT EXTRACTION ──
            from agentic_core.confirmation import has_deferred_arguments, pending_confirmations
            approved = confirm_token is not None
            if approved:
                steps = pending_confirmations.consume_plan(prompt, confirm_token, owner=owner)
                if steps is None or autonomous:
                    output.update(validation="Denied", execution="Blocked", response="Approval invalid or expired.")
                    return output
                if has_deferred_arguments(steps):
                    output.update(validation="Denied", execution="Blocked",
                                  response="Unresolved tool-result arguments require a concrete plan and fresh review.")
                    return output
                output["confirmation"] = "provided"
            elif given_steps is not None:
                steps = given_steps  # chosen by the agent; every check below still applies
            else:
                from agentic_core import dialogue
                more = not autonomous and dialogue.accepts_offer(prompt)
                offered = None if autonomous or internal else dialogue.answers_proposal(prompt)
                if offered == "":
                    output.update(validation="Approved", execution="Success", response="Of course. I'll leave it.")
                    _remember_interaction(prompt, output, "", autonomous)
                    return output
                if offered:
                    from agentic_core import agent
                    reasoned = await agent.pursue(offered, cancel_event=cancel_event, owner=owner, said=prompt, suggested=True)
                    if reasoned is None:
                        output.update(validation="Error", execution="Error",
                                      response=agent.busy_message() or "My reasoning model isn't answering just now. Please ask me again in a minute.")
                        return output
                    if reasoned["execution"] != "PendingConfirmation":
                        _remember_interaction(prompt, reasoned, offered, autonomous)
                    return reasoned
                if not autonomous and not more and not internal:
                    from agentic_core import agent, answers, waiting
                    fresh = answers.FRESH.match(prompt)
                    meaning = dialogue.resolve(prompt[fresh.end():] if fresh else prompt, use_model=False)
                    # "Again" means the answer was not enough, so it is worked out anew.
                    if not fresh and meaning == prompt and await asyncio.to_thread(agent.wants, meaning):
                        earlier = answers.reuse(meaning)
                        if earlier:
                            _remember_interaction(prompt, earlier, meaning, autonomous)
                            return earlier
                    if await asyncio.to_thread(agent.should_handle, meaning):
                        reasoned = await agent.pursue(meaning, cancel_event=cancel_event, owner=owner, said=prompt)
                        if reasoned is not None:
                            if reasoned["execution"] != "PendingConfirmation":
                                _remember_interaction(prompt, reasoned, meaning, autonomous)
                            return reasoned
                    if await asyncio.to_thread(agent.wants, meaning):
                        busy = agent.busy_message()
                        kept = waiting.keep(meaning, agent.models.wait_minutes()) if busy else None
                        if kept:
                            output.update(validation="Approved", execution="Success", response=kept, failure_category="success", capability_tier="T0", waiting=True)
                            return output
                    if meaning == prompt:
                        meaning = await asyncio.to_thread(dialogue.resolve, prompt)
                with traced_step("extract_intent", prompt_len=len(prompt)):
                    # Planning loads models and may call one; off the event loop, so the
                    # server keeps answering while it runs.
                    steps = ([{"intent": "ContinuationIntent", "target": prompt}] if more else
                             await asyncio.to_thread(extract_intent, meaning, autonomous=autonomous))
            if cancel_event is not None and cancel_event.is_set():
                output["execution"] = "Cancelled"
                output["response"] = "Mission interrupted by system."
                return output
            steps = [resolve_action(step) for step in steps]
            for step in steps:
                if isinstance(step, dict):
                    # Preserve caller text outside the extractor's authority.
                    step["_source_prompt"] = prompt
            output["steps"] = steps

            if any(s.get("intent") == "UnknownIntent" for s in steps):
                output["validation"] = "Error"
                output["execution"] = "Error"
                output["response"] = busy or (
                    steps[0].get("target", "Extraction failed.")
                    or "I couldn't work that out just now. Please try again in a minute, or say it another way.")
                return output

            from agentic_core.capability_manifest import validate_plan
            contract_ok, contract_reason = validate_plan(steps)
            if not contract_ok:
                output.update(validation="Error", execution="Error",
                              response=f"Invalid capability parameters: {contract_reason}")
                return output

            # ── STAGE 2: VALIDATION ──
            with traced_step("validate_steps", step_count=len(steps)):
                is_valid, validation_msg, _requires_confirm = validate_resolved_steps(
                    steps, prompt if meaning == prompt else f"{prompt}\n{meaning}")

            from agentic_core.capability_broker import grant_all

            grant_decision = grant_all(steps, autonomous=autonomous)
            output["capability_tier"] = grant_decision.tier
            output["requires_confirmation"] = grant_decision.requires_confirmation
            output["capability_reason"] = grant_decision.reason
            output["autonomous"] = autonomous

            if not is_valid:
                output["validation"] = "Denied"
                output["execution"] = "Blocked"
                output["response"] = validation_msg
                return output

            output["validation"] = "Approved"

            if autonomous and not grant_decision.allowed:
                output["validation"] = "Denied"
                output["execution"] = "Blocked"
                output["response"] = (
                    f"Autonomous goal blocked by containment policy: {grant_decision.reason}"
                )
                return output

            # ── STAGE 1a': DIRECT-HUMAN CONFIRMATION GATE (P2-5) ───────────────
            # Only when SENTINAL_REQUIRE_CONFIRMATION is on. A T2/T3 direct-human
            # request either presents a valid one-time token bound to THIS exact
            # request (consume it, continue) or gets a PendingConfirmation
            # result with a fresh token and nothing runs. Enabled by default;
            # existing REST callers / the benchmark are unaffected. The
            # autonomous path never reaches here: it already returned Blocked
            # for T2/T3 above.
            needs_approval = grant_decision.requires_confirmation or always_confirm
            if not autonomous and needs_approval and not approved:
                from agentic_core.confirmation import (
                    REQUIRE_CONFIRMATION,
                    pending_confirmations,
                    summarize,
                )
                if REQUIRE_CONFIRMATION:
                    if has_deferred_arguments(steps):
                        output.update(validation='Denied', execution='Blocked',
                                      response='Unresolved tool-result arguments require a concrete plan and fresh review.')
                        return output
                    token = pending_confirmations.issue(prompt, steps, grant_decision.tier, owner=owner)
                    output["validation"] = "Approved"
                    output["execution"] = "PendingConfirmation"
                    output["confirm_token"] = token
                    output["response"] = summarize(
                        steps, grant_decision.tier, grant_decision.reason
                    )
                    return output
                else:
                    output["validation"] = "Denied"
                    output["execution"] = "Blocked"
                    output["response"] = "Guarded actions require confirmation; unsafe compatibility mode is unsupported."
                    return output

            authority = ExecutionAuthority(
                prompt=prompt,
                autonomous=autonomous,
                confirmed_actions=frozenset(action_fingerprint(s) for s in steps)
                if output.get("confirmation") == "provided" else frozenset(),
            )

            if len(steps) > 1:
                from agentic_core.budget import budget_for
                from agentic_core.goal_graph import GoalGraph

                # An autonomous background goal runs under the tighter
                # autonomous ceilings (12 actions / 120 s vs 24 / 300 s).
                plan_budget = budget_for(autonomous=autonomous)

                with traced_step("execute_goal_graph", step_count=len(steps)):
                    graph = GoalGraph.from_pipeline(steps, goal_description=prompt)
                    runner = (partial(execute_goal_graph_observed, allow_repair=False)
                              if approved else execute_goal_graph_observed)
                    goal_observed = await asyncio.to_thread(
                        run_with_authority, runner, authority, graph, cancel_event, plan_budget,
                    )

                output["validation"] = goal_observed["validation"]
                output["execution"] = goal_observed["execution"]
                output["response"] = goal_observed["response"]
                output["failure_category"] = goal_observed["failure_category"]
                output["replanned"] = goal_observed["replanned"]
                output["results"] = goal_observed.get("results")
                output["budget"] = goal_observed.get("budget")
                output["snapshots"] = goal_observed.get("snapshots")
                output["plan_source"] = _plan_source_of(graph)
                _remember_interaction(prompt, output, meaning, autonomous or internal)
                _record_procedural_outcome(prompt, graph, output)
                _record_capability_outcomes(output, _t0)
                _record_skill_outcome(graph, output)
                return output

            # ── STAGE 2: VALIDATION ──
            from agentic_core.execution_authority import trusted_postconditions
            steps = [trusted_postconditions(step) for step in steps]

            with traced_step("execute_pipeline", step_count=len(steps)):
                args = (steps,) if cancel_event is None else (steps, cancel_event)
                runner = (partial(execute_pipeline_observed, allow_repair=False)
                          if approved else execute_pipeline_observed)
                observed = await asyncio.to_thread(run_with_authority, runner, authority, *args)
            execution_result = observed["result"]

            # Additive fields — new for any caller that wants them; existing
            # consumers checking only input/steps/validation/execution/response
            # are completely unaffected.
            output["failure_category"] = observed["failure_category"]
            output["replanned"] = observed["replanned"]
            output["attempts"] = observed["attempts"]

            if isinstance(execution_result, str) and execution_result.startswith("ERROR"):
                output["execution"] = "Failed"
                # A simpler path tried a request it was not made for; its error would only confuse.
                output["response"] = busy if busy and output.get("capability_tier") == "T0" else execution_result

            elif observed["failure_category"] in (FAILURE_CATEGORY_POSTCONDITION_MISMATCH, "observation_unavailable"):
                # The postcondition observer checked real system state after the
                # run (and after any bounded replan) and the expected effect was
                # NOT there. execute_pipeline() returned a cheerful string anyway
                # because it only knows whether its own calls raised.
                #
                # Found by benchmarks/run_benchmark.py: "i need to do some math,
                # open the calculator" reported execution="Success" with the
                # response "I have launched calculator." while no calculator was
                # running. The observer had already caught it - replanned=True,
                # failure_category="postcondition_mismatch" - but that verdict
                # was recorded as metadata and then discarded here, so the user
                # was still told it worked.
                #
                # That is the same defect as the fabricated-success stubs fixed
                # in 24aad7f, and worse in one respect: the system had already
                # detected the failure and reported success regardless. Honest
                # reporting is the entire point of building the observer, so the
                # observer's verdict has to win over the executor's optimism.
                #
                # Safe to fail closed here precisely because _derive_expected_state()
                # only attaches postconditions whose mismatch reliably means "did
                # not happen" - deterministic system queries, plus browser checks
                # that poll a settle window first.
                output["execution"] = "Failed"
                output["response"] = (
                    "I tried, but I couldn't confirm it actually worked — the "
                    "expected result wasn't there when I checked. It may still have "
                    "happened, so please check before asking me again."
                )
                output["unverified_claim"] = execution_result
            else:
                output["execution"] = "Success"
                output["response"] = execution_result

    except Exception as e:
        output["validation"] = "Error"
        output["execution"] = "Error"
        output["response"] = f"Pipeline Integration Error: {e!s}"

    _remember_interaction(prompt, output, meaning, autonomous or internal)
    _record_capability_outcomes(output, _t0)
    return output


def _record_skill_outcome(graph: Any, output: dict) -> None:
    """S8-5: if this run used a learned skill, record its success/failure so
    the monitor can demote a drifting skill. No-op otherwise; never raises."""
    try:
        from agentic_core.skill_matcher import skill_id_of
        sid = skill_id_of(graph)
        if not sid:
            return
        from agentic_core.skill_monitor import record_skill_run
        record_skill_run(sid, output.get("execution") == "Success")
    except Exception:
        pass


def _record_capability_outcomes(output: dict, t0: float | None = None) -> None:
    """S7 Half B: record one capability outcome per distinct intent in this
    run (verified = whole-run success). No-op unless SENTINAL_ENV_MODEL_ENABLED;
    never raises."""
    try:
        from agentic_core.world_model import record_run
        latency_ms = (time.monotonic() - t0) * 1000.0 if t0 is not None else None
        record_run(output, latency_ms=latency_ms)
    except Exception:
        pass


def _joined_reply(results: list[dict]) -> str:
    """Every step's short answer, so none is lost; long material from earlier steps is not repeated."""
    replies = [str(item["result"]).strip() for item in results]
    kept = [reply for reply in replies[:-1] if len(reply) <= 300 and not reply.startswith("Pipeline successfully")]
    return " ".join(dict.fromkeys(kept + replies[-1:]))


def _remember_interaction(prompt: str, output: dict, meaning: str = "", autonomous: bool = False) -> None:
    """S6 semantic memory: embed this request for retrieval by meaning. No-op
    unless SENTINAL_SEMANTIC_MEMORY_ENABLED; never raises; skips error/blocked
    outcomes so the store isn't polluted with non-events.

    Increment 2: for a SUCCESSFUL multi-step run, also records the step-shape
    ([{intent, target}, ...]) so the planner can be shown how a similar past
    goal was decomposed. Single-step and failed runs record no plan."""
    if output.get("execution") not in ("Success", "Failed"):
        return
    from capabilities.personal.skills import PRIVATE
    private = any(isinstance(step, dict) and step.get("intent") == "PersonalSkillIntent" and step.get("action") in PRIVATE
                  for step in output.get("steps") or []) or bool((output.get("agent") or {}).get("private"))
    if not autonomous:
        from agentic_core import dialogue
        dialogue.record(prompt, output.get("response", ""), private=private, meaning=meaning,
                        personal=bool((output.get("agent") or {}).get("personal")))
        from agentic_core import answers
        try:
            answers.record(meaning or prompt, output, depends=bool(dialogue._FOLLOW_UP.search(prompt)))
        except Exception as exc:
            print(f"[Answers] Not kept: {type(exc).__name__}")
    if private:
        return
    try:
        from agentic_core.semantic_memory import remember
        steps = output.get("steps") or []
        first = steps[0] if steps and isinstance(steps[0], dict) else {}
        plan = None
        if output.get("execution") == "Success" and len(steps) > 1:
            plan = [
                {"intent": s.get("intent"), "target": s.get("target")}
                for s in steps if isinstance(s, dict)
            ]
        remember(prompt, {
            "intent": first.get("intent"),
            "target": first.get("target"),
            "result": output.get("response"),
            "plan": plan,
        })
    except Exception:
        pass


def _plan_source_of(graph: Any) -> str:
    """'procedural' if this graph was replayed from a stored recipe, else
    'planner'. Surfaced on the response for telemetry/debugging."""
    try:
        from agentic_core.procedural_memory import plan_source_of
        return plan_source_of(graph)
    except Exception:
        return "planner"


def _record_procedural_outcome(prompt: str, graph: Any, output: dict) -> None:
    """S6 procedural memory: a successful multi-step run reinforces its plan
    structure (promoting it toward replay eligibility); a failed run that was
    ITSELF a recipe replay retires that recipe. No-op unless
    SENTINAL_PROCEDURAL_MEMORY_ENABLED; never raises."""
    try:
        from agentic_core.procedural_memory import (
            recipe_fingerprint_of,
            record_failure,
            record_success,
        )
        execution = output.get("execution")
        if execution == "Success":
            record_success(prompt, graph.to_dict())
        elif execution == "Failed" and output.get("plan_source") == "procedural":
            record_failure(recipe_fingerprint_of(graph))
    except Exception:
        pass


def execute_goal_graph_observed(graph: Any, cancel_event=None, budget: Any = None, *,
                                allow_repair: bool = True) -> dict[str, Any]:
    """Execute a dependency graph under per-action authorization and a finite budget.

    Resolved and replanned actions are checked before dispatch. Supported filesystem
    paths are snapshotted for partial rollback. Failed observations trigger bounded
    replanning; changed guarded actions stop until explicitly confirmed."""
    from agentic_core.budget import FAILURE_CATEGORY_BUDGET_EXCEEDED, budget_for
    from agentic_core.critic import critic
    from agentic_core.execution_authority import AuthorizationDenied, authorize_action, trusted_postconditions
    from agentic_core.executor import (
        FAILURE_CATEGORY_CANCELLED,
        FAILURE_CATEGORY_PIPELINE_ERROR,
        FAILURE_CATEGORY_POSTCONDITION_MISMATCH,
        FAILURE_CATEGORY_SUCCESS,
        _run_and_observe,
    )
    from agentic_core.goal_graph import GoalGraph
    from agentic_core.planner import planner
    from agentic_core.snapshot import capture, new_snapshot
    from agentic_core.validator import validate_steps

    if budget is None:
        budget = budget_for(autonomous=False)

    if not isinstance(graph, GoalGraph):
        if isinstance(graph, list):
            graph = GoalGraph.from_pipeline(graph)
        else:
            return {
                "validation": "Error",
                "execution": "Error",
                "response": "Invalid graph provided.",
                "failure_category": FAILURE_CATEGORY_PIPELINE_ERROR,
                "replanned": False,
            }

    results: list[dict[str, Any]] = []
    replanned_any = False
    final_failure_category = FAILURE_CATEGORY_SUCCESS
    overall_response = ""

    try:
        ordered_nodes = graph.topological_sort()
    except ValueError as e:
        return {
            "validation": "Denied",
            "execution": "Blocked",
            "response": f"Goal graph validation error: {e}",
            "failure_category": FAILURE_CATEGORY_PIPELINE_ERROR,
            "replanned": False,
        }

    budget.start()
    plan_snapshot = new_snapshot(graph.goal_description or "plan")

    def _finish(payload: dict, *, ok: bool) -> dict:
        """Discard captures on success, restore them on any failure, then
        attach the snapshot summary to the result."""
        if ok:
            plan_snapshot.discard()
        else:
            plan_snapshot.restore()
        payload["snapshots"] = plan_snapshot.summary()
        return payload

    for node in ordered_nodes:
        # ── S4 BUDGET GATE: stop the plan cleanly if its ceiling is spent ─────
        budget_reason = budget.check()
        if budget_reason:
            for pending in graph.nodes.values():
                if pending.status in ("pending", "running"):
                    pending.status = "skipped"
            results.append({"step_id": node.step_id, "status": "skipped",
                            "detail": f"Plan budget: {budget_reason}"})
            return _finish({
                "validation": "Approved",
                "execution": "Failed",
                "response": f"Stopped: {budget_reason}. Remaining steps were not run.",
                "failure_category": FAILURE_CATEGORY_BUDGET_EXCEEDED,
                "replanned": replanned_any,
                "results": results,
                "budget": budget.snapshot(),
                "graph": graph.to_dict(),
            }, ok=False)

        # Check cancellation before starting node
        if cancel_event and cancel_event.is_set():
            graph.mark_node_failed(node.step_id, "Cancelled by user/system")
            return _finish({
                "validation": "Approved",
                "execution": "Failed",
                "response": "Execution cancelled by user.",
                "failure_category": FAILURE_CATEGORY_CANCELLED,
                "replanned": replanned_any,
                "budget": budget.snapshot(),
                "graph": graph.to_dict(),
            }, ok=False)

        # Check if node was blocked by a failed parent dependency
        if node.status == "blocked":
            results.append({
                "step_id": node.step_id,
                "status": "blocked",
                "detail": "Blocked due to dependency failure.",
            })
            continue

        # Dynamic data resolution (e.g. {{LAST_RESULT}})
        resolved_step = graph.resolve_data_dependencies(node)
        try:
            resolved_step = trusted_postconditions(authorize_action(resolved_step))
            node.expected_state = resolved_step.get("expected_state")
        except AuthorizationDenied as exc:
            graph.mark_node_failed(node.step_id, str(exc))
            return _finish({"validation": "Denied", "execution": "Blocked", "response": f"Step blocked by security validation/authorization: {exc}",
                            "failure_category": FAILURE_CATEGORY_PIPELINE_ERROR, "replanned": replanned_any,
                            "results": results, "budget": budget.snapshot(), "graph": graph.to_dict()}, ok=False)

        # ── DETERMINISTIC SECURITY GATE: validate_steps() MUST RUN FIRST ─────
        is_valid, validation_msg, _ = validate_steps([resolved_step])
        if not is_valid:
            graph.mark_node_failed(node.step_id, f"Validation denied: {validation_msg}")
            return _finish({
                "validation": "Denied",
                "execution": "Blocked",
                "response": f"Step '{node.step_id}' blocked by security validation: {validation_msg}",
                "failure_category": FAILURE_CATEGORY_PIPELINE_ERROR,
                "replanned": replanned_any,
                "budget": budget.snapshot(),
                "graph": graph.to_dict(),
            }, ok=False)

        # Attach expected_state if not already attached
        if "expected_state" not in resolved_step or not resolved_step["expected_state"]:
            derived = _derive_expected_state(resolved_step)
            if derived:
                resolved_step["expected_state"] = derived
                node.expected_state = derived

        # ── S4 SNAPSHOT: capture the prior state of this step's write target ──
        # (no-op for steps with no derivable target — read-only, GUI, arbitrary
        # shell). Idempotent per path across replans of the same node.
        capture(plan_snapshot, _paths_for_step(resolved_step))

        # ── EXECUTION & OBSERVATION PASS ──────────────────────────────────────
        node.status = "running"
        result_str, _snapshot_diff, step_obs = _run_and_observe([resolved_step], cancel_event)
        budget.charge_action()
        observation = None
        if step_obs:
            first_obs = step_obs[0]
            observation = first_obs.get("observation") if isinstance(first_obs, dict) else first_obs

        # ── RESIDENT CRITIC VERDICT ───────────────────────────────────────────
        verdict = critic.evaluate_step(node, result_str, observation)

        # ── BOUNDED REPLAN ON POSTCONDITION MISMATCH ──────────────────────────
        while allow_repair and critic.should_replan(node, verdict):
            # A replan attempt is another action — do not start one the budget
            # cannot pay for. The node's replan_count still bounds this loop
            # (MAX_REPLANS) independently.
            if budget.would_exceed_actions():
                verdict = critic.evaluate_step(
                    node, f"ERROR plan action budget exhausted before replan ({budget.actions_used}/{budget.max_actions})",
                )
                break

            replanned_any = True
            graph = planner.replan_failed_node(graph, node.step_id, verdict.feedback)
            node = graph.nodes[node.step_id]

            resolved_step = graph.resolve_data_dependencies(node)
            try:
                resolved_step = trusted_postconditions(authorize_action(resolved_step))
                node.expected_state = resolved_step.get("expected_state")
            except AuthorizationDenied as exc:
                graph.mark_node_failed(node.step_id, str(exc))
                return _finish({"validation": "Denied", "execution": "Blocked", "response": f"Step blocked by security validation/authorization: {exc}",
                                "failure_category": FAILURE_CATEGORY_PIPELINE_ERROR, "replanned": True,
                                "results": results, "budget": budget.snapshot(), "graph": graph.to_dict()}, ok=False)
            is_valid, validation_msg, _ = validate_steps([resolved_step])
            if not is_valid:
                graph.mark_node_failed(node.step_id, f"Replanned step denied: {validation_msg}")
                verdict = critic.evaluate_step(node, f"ERROR validation: {validation_msg}")
                break

            if "expected_state" not in resolved_step or not resolved_step["expected_state"]:
                derived = _derive_expected_state(resolved_step)
                if derived:
                    resolved_step["expected_state"] = derived
                    node.expected_state = derived

            # A replan may point the step at a new path — capture that too
            # (idempotent for a path already snapshotted).
            capture(plan_snapshot, _paths_for_step(resolved_step))

            result_str, _snapshot_diff, step_obs = _run_and_observe([resolved_step], cancel_event)
            budget.charge_action()
            observation = None
            if step_obs:
                first_obs = step_obs[0]
                observation = first_obs.get("observation") if isinstance(first_obs, dict) else first_obs
            verdict = critic.evaluate_step(node, result_str, observation)

        # Record node outcome
        if verdict.approved:
            graph.mark_node_completed(node.step_id, result=result_str, observation=observation)
            results.append({
                "step_id": node.step_id,
                "status": "completed",
                "result": result_str,
                "observation": observation,
            })
            overall_response = result_str
        else:
            graph.mark_node_failed(node.step_id, error=result_str, observation=observation)
            final_failure_category = verdict.failure_category
            results.append({
                "step_id": node.step_id,
                "status": "failed",
                "result": result_str,
                "observation": observation,
                "reason": verdict.reason,
            })
            overall_response = (
                f"Step '{node.step_id}' failed: {verdict.reason}"
                if verdict.failure_category != FAILURE_CATEGORY_POSTCONDITION_MISMATCH
                else "I tried, but I couldn't confirm the action took effect on system state."
            )
            break

    all_completed = graph.is_complete() and not graph.has_failures()
    if all_completed:
        overall_response = _joined_reply(results)
    return _finish({
        "validation": "Approved",
        "execution": "Success" if all_completed else "Failed",
        "response": overall_response,
        "failure_category": final_failure_category if not all_completed else FAILURE_CATEGORY_SUCCESS,
        "replanned": replanned_any,
        "results": results,
        "budget": budget.snapshot(),
        "graph": graph.to_dict(),
    }, ok=all_completed)

