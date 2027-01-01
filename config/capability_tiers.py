# config/capability_tiers.py
# Risk-tier map for SentinAL's capability broker (S4 containment substrate).
#
# Every allowlisted intent is assigned a containment tier. The tier answers one
# question: "how bad is it if this action runs when it shouldn't have, and can
# the effect be taken back?" — NOT "is this action allowed" (that stays with
# agentic_core/validator.py's allowlist + denylists, which run first and are
# untouched by this file).
#
#   T0  read-only, nothing to reverse            -> fully autonomous
#   T1  scoped/low-harm write, trivially undone  -> autonomous within scope
#   T2  real write, reversible only with a saved snapshot (which does NOT
#       exist yet — see CONTAINMENT_ARCHITECTURE.md §6 "today every capability
#       effectively runs at T2 without the snapshot")
#   T3  irreversible: delete, terminate, run arbitrary code, send, purchase
#       -> never autonomous; a direct human command still proceeds (with a
#          confirmation flag), an autonomous/background goal is denied outright
#
# Tier assignments below are a judgement call, documented per-intent. They are
# deliberately conservative: when a sub-action could be lower-tier but detecting
# that reliably is fragile (the same problem api_wrapper._derive_expected_state()
# hits), the whole intent keeps the higher tier.

T0 = "T0"
T1 = "T1"
T2 = "T2"
T3 = "T3"

VALID_TIERS = (T0, T1, T2, T3)

# ── Default tier per intent ──────────────────────────────────────────────────
INTENT_TIERS: dict[str, str] = {
    # T0 — read-only / conversational, no OS-state change
    "ConversationalIntent": T0,       # pure chat
    "ContinuationIntent": T0,         # memory/context expansion, no side effect
    "InformationRetrievalIntent": T0, # web search, read-only

    # T1 — low-harm, trivially reversible
    "ApplicationLaunchIntent": T1,    # fixed application names; other launches are T3
    "WebNavigationIntent": T1,        # opens a browser tab; undo = close it
    "MediaStreamingIntent": T1,       # opens a media page; undo = close it
    "MediaControlIntent": T1,         # volume/playback virtual keys; transient
    "WindowManagementIntent": T1,     # snap/minimize/screenshot; reversible or additive
    "SchedulerIntent": T1,            # writes a SQLite reminder row; undo = cancel it
    "DataModelingIntent": T1,         # reads a CSV, writes a PNG to DATA_DIR; additive, contained
    "AcademicResearchIntent": T1,     # reads a PDF, writes a .txt to DATA_DIR; additive, contained

    # T2 — real write, not snapshot-backed, not trivially reversible
    "DictationIntent": T2,            # types text into whatever has focus — could land in a real document
    "SysUtilityIntent": T2,           # changes registry / display / mic settings — real system writes
    "ProjectScaffoldIntent": T2,      # creates a project dir + runs npx/create-react-app — filesystem + network
    "DependencyInstallIntent": T2,    # installs packages, runs install scripts — modifies the environment

    # T3 — irreversible
    "FileDeletionIntent": T3,         # delete — the canonical irreversible action
    "CodeActIntent": T3,             # arbitrary LLM-generated PowerShell on the host — the widest surface
    "GeneralizedOSIntent": T3,        # can run arbitrary shell + GUI actions per its own docstring
    "ProcessManagementIntent": T3,    # default (kill) — terminating a process can lose unsaved work

    "PersonalSkillIntent": T3,        # default for an unlisted action; the real ones are below

    # Never reaches the broker in practice (validator/pipeline rejects it first),
    # assigned defensively.
    "UnknownIntent": T3,
}

# ── Sub-action overrides ─────────────────────────────────────────────────────
# Some intents span a range: a read-only variant and a mutating one. Where the
# variant is a plain, reliable signal on the step dict (not an LLM decision made
# later inside the handler), it earns a distinct tier.
#
# Shape: {intent: {normalised_action_value: tier}}. The resolver lower-cases and
# strips step["action"] before lookup; anything not listed falls back to
# INTENT_TIERS[intent].
ACTION_TIER_OVERRIDES: dict[str, dict[str, str]] = {
    # "list" is read-only; "kill" is the T3 default. "close" only asks an everyday
    # app's window to close, so the app can still prompt about unsaved work.
    "ProcessManagementIntent": {
        "list": T0,
        "close": T1,
    },
    # "list" is read-only; add/cancel keep the T1 default.
    "SchedulerIntent": {
        "list": T0,
    },
    # Read-only skills are T0. The rest change only the assistant's own notes, or something
    # visible that the user can undo at once (brightness, front window, a locked screen).
    "PersonalSkillIntent": {
        **dict.fromkeys(("status", "battery", "activity", "screen", "clipboard", "weather", "clock", "calendar", "news", "briefing",
                         "recall", "find_file", "help", "routines", "goals", "read_aloud", "past_answers", "waiting", "ai_status", "storage"), T0),
        **dict.fromkeys(("remember", "forget", "set_name", "set_city", "focus", "brightness", "lock", "open_file",
                         "save_routine", "delete_routine", "quiet", "briefing_time",
                         "save_document", "goal_done", "goal_stop", "suggestions", "save_answer", "drop_waiting", "voice"), T1),
        # The user finishes these: they press Send or Save themselves.
        **dict.fromkeys(("draft_email", "book_event"), T1),
        # Ordinary controls of an app whose use was approved; the skill refuses anything else.
        "app_act": T1,
        # Work that continues by itself, entering an app, and buttons such as Send or Delete.
        **dict.fromkeys(("start_goal", "revise_goal", "use_app", "app_risky", "erase_answers"), T3),
    },
}


# Everyday applications that open without asking. Shells, terminals, system tools
# and anything given as a path still need approval.
TRUSTED_APPS = frozenset(
    name + suffix
    for name in ("notepad", "calc", "calculator", "mspaint", "explorer", "chrome", "msedge", "firefox",
                 "brave", "winword", "excel", "powerpnt", "outlook", "msteams", "code", "spotify",
                 "discord", "snippingtool")
    for suffix in ("", ".exe")
) | {"ms-settings:"}


def tier_for(step: dict) -> str:
    """
    Resolves the containment tier for a single validated step dict.

    Reads step["intent"] and, when present, an override on step["action"]
    (case-insensitive). Unknown intents get T3 — the safe default, matching how
    the rest of the system treats anything it does not have an explicit rule for.
    """
    if not isinstance(step, dict):
        return T3

    intent = str(step.get("intent", "") or "").strip()
    base = INTENT_TIERS.get(intent, T3)
    if intent == "SysUtilityIntent" and any(key in step for key in ("target", "prompt", "action")):
        from capabilities.system.sys_utility import resolve_system_action
        action = resolve_system_action(step.get("target", ""), step.get("prompt", ""))
        return T3 if action in {"recycle_bin", "unknown"} else T2
    if intent == "ApplicationLaunchIntent":
        target = str(step.get("target", "") or "").strip().lower()
        # Arbitrary executables, scripts and explicit paths are code execution.
        # Only the fixed everyday names keep the low-risk launch classification.
        if target and target not in TRUSTED_APPS:
            return T3

    overrides = ACTION_TIER_OVERRIDES.get(intent)
    if overrides:
        action = str(step.get("action", "") or "").strip().lower()
        if action in overrides:
            return overrides[action]

    return base
