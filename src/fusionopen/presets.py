"""Built-in command templates for official agent CLIs.

Each preset runs the vendor's own CLI, signed in with the vendor's own login,
inside a per-profile config folder. FusionOpen never reads or forwards the
tokens those CLIs store: it only hands them whole tasks. That is what keeps
subscription use within Anthropic's and Google's terms (see README).

Placeholders: {prompt} {model} {profile_dir}. `acp_command` starts the CLI's
Agent Client Protocol server for workers with `transport: acp`; presets without
it (Claude Code, Codex) only run in print mode. Flags drift between CLI
releases, so every field can be overridden per worker in config.yaml.
"""

from __future__ import annotations

PRESETS: dict[str, dict] = {
    "claude": {
        "binary": "claude",
        "command": ["claude", "-p", "{prompt}", "--output-format", "json",
                    "--permission-mode", "acceptEdits"],
        "readonly_command": ["claude", "-p", "{prompt}", "--output-format", "json",
                             "--permission-mode", "plan"],
        "login": ["claude", "auth", "login"],
        "profile_env": "CLAUDE_CONFIG_DIR",
        "output": "claude-json",
    },
    "codex": {
        "binary": "codex",
        "command": ["codex", "exec", "--sandbox", "workspace-write", "--skip-git-repo-check", "{prompt}"],
        "readonly_command": ["codex", "exec", "--sandbox", "read-only",
                             "--skip-git-repo-check", "{prompt}"],
        "login": ["codex", "login"],
        "profile_env": "CODEX_HOME",
        "output": "text",
    },
    "agy": {
        # Google allows running the unmodified Antigravity CLI headless and as a
        # subagent; it forbids reusing its tokens or using it as a raw model proxy.
        # So FusionOpen only ever gives it whole tasks.
        "binary": "agy",
        "command": ["agy", "-p", "{prompt}"],
        "readonly_command": ["agy", "-p", "{prompt}"],
        "login": ["agy"],
        "profile_env": None,
        "output": "text",
        "acp_command": ["agy", "acp"],
    },
    "gemini": {
        "binary": "gemini",
        "command": ["gemini", "-p", "{prompt}", "--yolo"],
        "readonly_command": ["gemini", "-p", "{prompt}"],
        "login": ["gemini"],
        "profile_env": None,
        "output": "text",
        "acp_command": ["gemini", "--acp"],
    },
    "copilot": {
        "binary": "copilot",
        "command": ["copilot", "-p", "{prompt}", "--allow-all-tools"],
        "readonly_command": ["copilot", "-p", "{prompt}"],
        "login": ["copilot"],
        "profile_env": None,
        "output": "text",
        "acp_command": ["copilot", "--acp"],
    },
    "opencode": {
        # OpenCode turns any API-key or local model into a file-editing agent.
        "binary": "opencode",
        "command": ["opencode", "run", "-m", "{model}", "{prompt}"],
        "readonly_command": ["opencode", "run", "-m", "{model}", "{prompt}"],
        "login": ["opencode", "auth", "login"],
        "profile_env": "XDG_DATA_HOME",
        "output": "text",
        "acp_command": ["opencode", "acp"],
    },
}

# Phrases that mean a subscription window or rate limit is exhausted.
LIMIT_MARKERS = (
    "usage limit", "rate limit", "rate_limit", "quota", "limit reached",
    "too many requests", "429", "try again in", "resets at",
)
