"""Names only. Project runtime selection, Git and terminal metadata onto isolated fixtures."""

# Local Claude/Codex processes and moru-cli runtime.rs. HQ bindings need actual
# evidence and claims, so exercise those separately in NativeGate.test_hq_binding.
APP = """MORU_ADE_BIN MORU_ADE_CATALOG_PATH MORU_CLI_LAUNCHED MORU_CLI_SESSION_ID
MORU_CORE_ROOT MORU_HARNESS_MODE MORU_HISTFILE MORU_PROJECT_ID MORU_PROJECT_ROOT
MORU_SESSION_ID MORU_TASK_ID""".split()
HQ = """MORU_HQ_OWNER_APP_PID MORU_HQ_PREVIOUS_LEDGER_STATE MORU_HQ_PROJECT_ID
MORU_HQ_REQUESTING_PROJECT MORU_HQ_SUB_REQUEST_ID MORU_HQ_TARGET_REPO
MORU_HQ_APPROVED_EFFECT MORU_HQ_ATTEMPT_RUN_ID MORU_RUN_ID""".split()

# Runtime identities from agent_runtime_identity. Shell deltas from the
# reported Claude Bash environment, this Codex shell and AGY child processes.
# Hook profiles model inheritance plus hook inputs, not captured hook dumps.
RUNTIMES = {
    "claude": ("CLAUDE_CODE_SESSION_ID", ["CLAUDECODE"], ["GIT_EDITOR"], ["CLAUDE_PROJECT_DIR", "SPILL_AI_TOOL"]),
    "codex": ("CODEX_THREAD_ID", ["GIT_PAGER", "CODEX_SESSION_ID"],
              "CODEX_APPLY_PATCH_PRESERVE_LINE_ENDINGS CODEX_CI CODEX_TOOL_CALL_ID CODEX_VERSION".split(), []),
    "agy": ("ANTIGRAVITY_CONVERSATION_ID", """GIT_PAGER ANTIGRAVITY_AGENT ANTIGRAVITY_AGENTAPI_EXE
            ANTIGRAVITY_APP_DATA_DIR ANTIGRAVITY_CSRF_TOKEN ANTIGRAVITY_LS_ADDRESS
            ANTIGRAVITY_LS_VERSION ANTIGRAVITY_PROJECT_ID ANTIGRAVITY_ROOT_CONVERSATION_ID
            ANTIGRAVITY_SOURCE_METADATA ANTIGRAVITY_TRAJECTORY_ID""".split(), [], []),
}
PROFILES = {
    f"{runtime}-{kind}-{terminal}": [identity, *common, *extra, *app]
    for runtime, (identity, common, shell, hook) in RUNTIMES.items()
    for kind, extra in (("shell", shell), ("hook", [*hook, "MORU_HOOK_SOFT_FAIL"]))
    for terminal, app in (("outside", []), ("app", APP))
}


def profile(name, project, session):
    values = dict.fromkeys(PROFILES[name], "1")
    for key in values:
        if key.endswith(("_SESSION_ID", "_CONVERSATION_ID", "_THREAD_ID")):
            values[key] = session
        if key in ("MORU_PROJECT_ROOT", "CLAUDE_PROJECT_DIR"):
            values[key] = str(project)
    if "MORU_HARNESS_MODE" in values:
        values["MORU_HARNESS_MODE"] = "injected"
        if name.startswith("agy-"):
            values["MORU_AGY_HARNESS_PROMPT"] = "fixture"
    return values
