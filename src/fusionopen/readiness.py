"""On-demand project discovery, questionnaire, preview and owner approval."""
from __future__ import annotations

from collections import Counter
import json
import os
from pathlib import Path
import stat
import threading

import yaml

from . import config, project_guide as guide

# Only literal commands owned by FusionOpen can be suggested. Never copy script
# bodies, configuration values, environment variables or project test strings.
STACKS = {
    "project.godot": ("Godot", "godot --headless --import", "godot --headless --quit-after 2"),
    "pyproject.toml": ("Python", "python -m build", "python -m pytest"),
    "requirements.txt": ("Python", "", "python -m pytest"),
    "pytest.ini": ("pytest", "", "python -m pytest"),
    "package.json": ("Node.js", "", ""),
    "Cargo.toml": ("Rust", "cargo build", "cargo test"),
    "go.mod": ("Go", "go build ./...", "go test ./..."),
    "CMakeLists.txt": ("CMake", "cmake --build build", "ctest --test-dir build"),
    "pom.xml": ("Maven", "mvn package", "mvn test"),
    "build.gradle": ("Gradle", "gradle build", "gradle test"),
    "build.gradle.kts": ("Gradle", "gradle build", "gradle test"),
    "Package.swift": ("Swift", "swift build", "swift test"),
    "pubspec.yaml": ("Dart", "", "dart test"),
    "Makefile": ("Make", "make", ""),
}
LANGS = {"gd": "GDScript", "gdshader": "Godot Shader", "py": "Python", "cs": "C#",
         "cpp": "C++", "c": "C", "rs": "Rust", "js": "JavaScript", "jsx": "JavaScript",
         "ts": "TypeScript", "tsx": "TypeScript", "go": "Go", "java": "Java", "kt": "Kotlin",
         "swift": "Swift", "dart": "Dart", "rb": "Ruby", "html": "HTML", "php": "PHP"}
IGNORE = {"node_modules", "vendor", "dist", "build", "target", "bin", "obj", "__pycache__", "venv", "coverage"}
SETTINGS = (".claude/settings.json", ".claude/settings.local.json", ".codex/config.toml",
            ".github/copilot-instructions.md", ".cursorrules", "GEMINI.md", "AGENTS.override.md")
_LOCK = threading.Lock()


def project_for(name):
    if not isinstance(name, str) or name not in (projects := config.load_projects()):
        raise ValueError("choose a registered project")
    project = projects[name]
    if not project.path.is_absolute() or not project.path.is_dir():
        raise ValueError("registered project needs an accessible absolute directory")
    return project


def _nodes(data):
    try:
        doc = json.loads(data)
        scripts = doc.get("scripts") or {}
        stack = ["Node.js"]
        deps = {**doc.get("dependencies", {}), **doc.get("devDependencies", {})}
        for package, label in (("react", "React"), ("vue", "Vue"), ("next", "Next.js"), ("vite", "Vite")):
            if package in deps:
                stack.append(label)
        return (" + ".join(stack), "npm run build" if "build" in scripts else "",
                "npm test" if "test" in scripts else "")
    except (TypeError, ValueError, AttributeError, RecursionError):
        return STACKS["package.json"]


def _scan(root):
    languages, manifests, stacks, notes = Counter(), {}, {}, []
    queue = [(root, 0)]
    remaining = 4000
    while queue and remaining > 0:
        folder, depth = queue.pop(0)
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    remaining -= 1
                    if remaining < 0:
                        break
                    name = entry.name
                    if name.startswith(".") or name in IGNORE:
                        continue
                    info = entry.stat(follow_symlinks=False)
                    if guide.linked(info):
                        continue
                    if stat.S_ISDIR(info.st_mode) and depth < 3:
                        queue.append((Path(entry.path), depth + 1))
                    if not stat.S_ISREG(info.st_mode):
                        continue
                    ext = name.rsplit(".", 1)[-1].lower()
                    if ext in LANGS:
                        languages[LANGS[ext]] += 1
                    if name not in STACKS and ext != "csproj":
                        continue
                    if len(manifests) >= 32:
                        remaining = -1
                        break
                    rel = Path(entry.path).relative_to(root).as_posix()
                    stack = STACKS.get(name, (".NET", "dotnet build", "dotnet test"))
                    try:
                        data = guide.read(root, rel, 262144)
                        manifests[rel] = guide.digest(data)
                        if name == "package.json":
                            stack = _nodes(data)
                    except ValueError:
                        manifests[rel] = [info.st_size, info.st_mtime_ns]
                        notes.append(f"Skipped manifest contents at {rel}")
                    stacks[rel] = stack
        except OSError:
            notes.append("Some metadata was inaccessible")
    if remaining < 0 or queue:
        notes.append("Scan limit reached. Check the detected stack manually.")
    return languages, manifests, stacks, list(dict.fromkeys(notes))


def _settings(root):
    found = {}
    for name in SETTINGS:
        path = root / name
        try:
            if path.parent != root and guide.linked(path.parent.lstat()):
                continue
            info = path.lstat()
            if stat.S_ISREG(info.st_mode) and not guide.linked(info):
                found[name] = [info.st_size, info.st_mtime_ns]
        except FileNotFoundError:
            pass
    return found


def _defaults(languages, stacks):
    tools = sorted({v[0] for v in stacks.values()})
    godot = "Godot" in tools
    tools += sorted(set(languages) - set(tools))
    def suggestions(index):
        return " · ".join(sorted({v[index] for k, v in stacks.items() if v[index] and "/" not in k}))[:300]
    return dict(purpose="Develop and verify the game" if godot else "Maintain this project",
                platform="Desktop" if godot else "Current project targets",
                stack=", ".join(tools)[:300] or "Confirm with the owner",
                architecture="Godot scenes, scripts and shaders" if godot else "Follow existing module boundaries",
                inference="Use only owner-approved routes",
                render="GPU workstation for visual checks" if godot else "No dedicated renderer requested",
                build=suggestions(1) or "Confirm build steps with the owner",
                verify=suggestions(2) or "Confirm the verification procedure with the owner",
                preserve="Gameplay, frame pacing and visual fidelity" if godot else "Existing behavior and public interfaces",
                quality="Check fixed replays, captures and p95/p99 frame times" if godot else "No failing checks or regressions",
                boundaries="Work within the assignment. Ask before publishing, installing tools or changing access.",
                protected=["exports/**"] if godot else [],
                rules={"*.gdshader": "Compare matched captures and frame times on the same renderer."} if godot else {})


def _plan(project, answers=None):
    p = project_for(project)
    root = p.path.resolve()
    if config.home().resolve().is_relative_to(root):
        raise ValueError("keep the FusionOpen owner directory outside the project")
    languages, manifests, stacks, notes = _scan(root)
    previous = guide.receipt(p)
    settings = _settings(root)
    workers = config.load().enabled_workers(p) if (config.home() / "config.yaml").is_file() else {}
    capabilities = Counter(w.preset or w.type for w in workers.values())
    fingerprint = guide.digest([manifests, settings, p.test, p.workers, p.isolation, p.policy, capabilities])
    defaults = _defaults(languages, stacks)
    if previous:
        defaults = previous["answers"]
    if answers is not None and not isinstance(answers, dict):
        raise ValueError("expected questionnaire answers")
    answers = guide.validate({**defaults, **(answers or {})})
    files, updates, outputs, observed, conflicts = [], [], {}, {}, []
    for name, text in guide.render(answers).items():
        new = text.encode()
        owned = (previous or {}).get("outputs", {}).get(name)
        try:
            old = guide.read(root, name)
        except (ValueError, OSError):
            conflicts.append(name)
            files.append(dict(path=name, action="blocked"))
            continue
        observed[name] = guide.digest(old)
        if name in guide.ADAPTERS and old is not None and not owned:
            files.append(dict(path=name, action="preserve", bytes=len(old)))
            if len(old) > 8192:
                notes.append(f"Long instructions in {name}. Consider moving details into scoped rules.")
            continue
        if old is not None and old != new and guide.digest(old) != owned:
            conflicts.append(name)
            files.append(dict(path=name, action="conflict"))
            continue
        action = "create" if old is None else "unchanged" if old == new else "update"
        if old != new:
            updates.append((name, old, new))
        outputs[name] = guide.digest(new)
        files.append(dict(path=name, action=action, content=text))
    if conflicts:
        notes.append("Resolve conflicting, oversized or unsafe files before approving.")
    if settings:
        notes.append("Review existing agent settings for conflicts. Their contents remain private.")
    if not p.test:
        notes.append("No registered verification command. Suggestions never become executable checks.")
    if not any(w.type == "cli" for w in workers.values()):
        notes.append("No enabled CLI editor for this project. Review the worker allow-list.")
    if p.isolation != "worktree" or not (root / ".git").exists():
        notes.append("Git worktree isolation unavailable. Review the registration before assigning edits.")
    if not stacks:
        notes.append("No recognized manifest. Confirm the stack and verification steps.")
    if not previous:
        notes.append("No local approval on this machine.")
    if previous and previous["fingerprint"] != fingerprint:
        notes.append("Manifest, agent settings or registration changed. Review the questionnaire again.")
    preserved = {f["path"]: observed[f["path"]] for f in files if f["action"] == "preserve"}
    if previous and previous["preserved"] != preserved:
        notes.append("Existing agent instructions changed. Review them alongside the shared guide.")
    if len(preserved) == 2 and len(set(preserved.values())) > 1:
        notes.append("AGENTS.md and CLAUDE.md differ. Check them for contradictory guidance.")
    row = dict(schema=1, answers=answers, fingerprint=fingerprint, outputs=outputs, preserved=preserved)
    status = ("blocked" if conflicts else "unconfigured" if not previous else
              "drift" if updates or row != previous else "current")
    token = guide.digest([guide.receipt_path(p).name, previous, row, observed]) if not conflicts else None
    report = dict(project=p.name, state=status, approved=bool(previous), dispatch=False, gaps=notes,
                  languages=dict(sorted(languages.items())), manifests=sorted(manifests),
                  frameworks=sorted({s[0] for s in stacks.values()}), settings=sorted(settings),
                  registered_test=bool(p.test), files=files, answers=answers, approval=token,
                  conflicts=conflicts, agents=guide.AGENTS, configured=dict(capabilities))
    return report, (p, updates, previous, row)


def audit(project):
    report, _ = _plan(project)
    report.pop("approval")
    for item in report["files"]:
        item.pop("content", None)
    return report


def preview(project, answers=None):
    return _plan(project, answers)[0]


def apply(project, approval, answers=None):
    with _LOCK:
        report, plan = _plan(project, answers)
        if not approval or approval != report["approval"]:
            raise ValueError("missing, blocked or stale approval. Review a fresh preview.")
        guide.publish(*plan)
        return dict(project=project, approved=True, written=[u[0] for u in plan[1]], dispatch=False)


def suggestions(project):
    """An explicit owner lookup, separate from discovery. Never update the guide automatically."""
    from . import learning
    project_for(project)
    info = learning.recall(project)
    return dict(report=info["report"], comparable=info["comparable"], suggestions=[
        f"Check {lesson['metric']} ({lesson['direction']} {lesson['limit']} {lesson['unit']})"
        f" after {lesson['regressions']} measured regressions."
        for lesson in info["lessons"] if lesson["regressions"]][:8], dispatch=False)


def commands(sub):
    def invoke(a):
        if a.op == "context":
            result = guide.context(project_for(a.project), a.file, a.agent)
        elif a.op in ("preview", "apply"):
            answers = None
            if a.answers:
                path = Path(a.answers)
                raw = guide.read(path.parent, path.name)
                if not raw:
                    raise ValueError("expected a non-empty answers file")
                try:
                    answers = yaml.safe_load(raw) if path.suffix in (".yaml", ".yml") else json.loads(raw)
                except (yaml.YAMLError, RecursionError) as e:
                    raise ValueError("invalid questionnaire file") from e
                if not isinstance(answers, dict) or answers.pop("schema", 1) != 1:
                    raise ValueError("expected questionnaire schema 1")
            result = preview(a.project, answers) if a.op == "preview" else apply(a.project, a.approve, answers)
        else:
            result = (suggestions if a.op == "suggestions" else audit)(a.project)
        print(json.dumps(result, indent=2))

    parser = sub.add_parser("readiness", help="inspect a project and onboard agents with owner approval")
    actions = parser.add_subparsers(dest="op", required=True)
    for op in ("audit", "preview", "apply", "context", "suggestions"):
        cmd = actions.add_parser(op)
        cmd.set_defaults(fn=invoke)
        cmd.add_argument("project")
        if op in ("preview", "apply"):
            cmd.add_argument("--answers", help="owner JSON overrides or a reviewed project.yaml")
        if op == "apply":
            cmd.add_argument("--approve", required=True, help="exact digest from preview")
        if op == "context":
            cmd.add_argument("--agent", choices=guide.AGENTS, default="local")
            cmd.add_argument("--file", action="append", default=[])
