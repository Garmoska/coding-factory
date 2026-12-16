"""Deterministic repository analysis for ``CODE_FACTORY.md`` generation.

Only filenames and well-known manifest names are inspected. File contents are
never copied into the profile, so secrets cannot leak into the committed
snapshot. The output is sorted and bounded so INIT is reproducible.
"""

from __future__ import annotations

import os
from collections import Counter
from dataclasses import dataclass
from datetime import date
from pathlib import Path

EXCLUDED_DIRECTORIES = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".idea",
        ".vscode",
        ".venv",
        "venv",
        "env",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".tox",
        "dist",
        "build",
        "target",
        "out",
        "bin",
        "obj",
        "coverage",
        "htmlcov",
        ".next",
        ".nuxt",
        ".cache",
    }
)

LANGUAGE_BY_SUFFIX = {
    ".py": "Python",
    ".pyi": "Python",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".java": "Java",
    ".kt": "Kotlin",
    ".kts": "Kotlin",
    ".go": "Go",
    ".rs": "Rust",
    ".cs": "C#",
    ".c": "C",
    ".h": "C/C++ header",
    ".cc": "C++",
    ".cpp": "C++",
    ".hpp": "C++",
    ".rb": "Ruby",
    ".php": "PHP",
    ".swift": "Swift",
    ".scala": "Scala",
    ".sql": "SQL",
    ".sh": "Shell",
    ".ps1": "PowerShell",
    ".html": "HTML",
    ".css": "CSS",
    ".scss": "CSS",
    ".vue": "Vue",
    ".svelte": "Svelte",
    ".md": "Markdown",
    ".json": "JSON",
    ".yaml": "YAML",
    ".yml": "YAML",
    ".toml": "TOML",
    ".xml": "XML",
}

MANIFEST_NAMES = frozenset(
    {
        "pyproject.toml",
        "requirements.txt",
        "setup.py",
        "setup.cfg",
        "package.json",
        "pnpm-lock.yaml",
        "yarn.lock",
        "package-lock.json",
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
        "settings.gradle",
        "settings.gradle.kts",
        "go.mod",
        "Cargo.toml",
        "Makefile",
        "Dockerfile",
        "docker-compose.yml",
        "docker-compose.yaml",
        "composer.json",
        "Gemfile",
        "CMakeLists.txt",
    }
)

MANIFEST_SUFFIXES = (".csproj", ".sln", ".fsproj", ".vbproj")

COMMANDS_BY_MANIFEST = {
    "pyproject.toml": ("uv run pytest", "uv run ruff check ."),
    "requirements.txt": ("python -m pytest",),
    "package.json": ("npm test", "npm run build"),
    "pom.xml": ("mvn test",),
    "build.gradle": ("./gradlew test",),
    "build.gradle.kts": ("./gradlew test",),
    "go.mod": ("go test ./...",),
    "Cargo.toml": ("cargo test",),
    "Makefile": ("make test",),
    "composer.json": ("composer test",),
    "Gemfile": ("bundle exec rspec",),
}

MAX_FILES_SCANNED = 20_000
MAX_MANIFESTS_LISTED = 25
MAX_TOP_LEVEL_LISTED = 40
MAX_COMMANDS_LISTED = 12


@dataclass(frozen=True)
class RepositoryAnalysis:
    files_scanned: int
    truncated: bool
    languages: tuple[tuple[str, int], ...]
    top_level: tuple[tuple[str, int], ...]
    manifests: tuple[str, ...]
    suggested_commands: tuple[str, ...]
    docs: tuple[str, ...]


def _is_manifest(name: str) -> bool:
    return name in MANIFEST_NAMES or name.endswith(MANIFEST_SUFFIXES)


def scan_repository(workspace_path: Path | str) -> RepositoryAnalysis:
    """Scan a Workspace with bounded depth and no symlink traversal."""
    root = Path(workspace_path).resolve()
    if not root.is_dir():
        raise FileNotFoundError("The Workspace directory does not exist.")

    files_scanned = 0
    truncated = False
    language_counts: Counter[str] = Counter()
    top_level_counts: Counter[str] = Counter()
    manifests: list[str] = []
    docs: set[str] = set()

    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        current = Path(dirpath)
        dirnames[:] = sorted(
            name
            for name in dirnames
            if name not in EXCLUDED_DIRECTORIES and not (current / name).is_symlink()
        )
        for filename in sorted(filenames):
            relative = (current / filename).relative_to(root)
            if relative.parts and relative.parts[0] in EXCLUDED_DIRECTORIES:
                continue
            file_path = current / filename
            if file_path.is_symlink():
                continue
            if files_scanned >= MAX_FILES_SCANNED:
                truncated = True
                break
            files_scanned += 1

            suffix = file_path.suffix.lower()
            language = LANGUAGE_BY_SUFFIX.get(suffix)
            if language:
                language_counts[language] += 1

            top = relative.parts[0] if len(relative.parts) > 1 else "(root files)"
            top_level_counts[top] += 1

            if _is_manifest(filename):
                manifests.append(relative.as_posix())
            if (
                filename in {"README", "README.md", "README.rst", "README.txt"}
                or relative.parts[0] == "docs"
            ):
                docs.add(relative.parts[0] if len(relative.parts) > 1 else filename)
        if truncated:
            break

    commands: list[str] = []
    for manifest in sorted(manifests):
        commands.extend(COMMANDS_BY_MANIFEST.get(Path(manifest).name, ()))
    unique_commands = tuple(dict.fromkeys(commands))[:MAX_COMMANDS_LISTED]

    languages = tuple(sorted(language_counts.items(), key=lambda item: (-item[1], item[0])))
    top_level = tuple(sorted(top_level_counts.items(), key=lambda item: (-item[1], item[0])))[
        :MAX_TOP_LEVEL_LISTED
    ]

    return RepositoryAnalysis(
        files_scanned=files_scanned,
        truncated=truncated,
        languages=languages,
        top_level=top_level,
        manifests=tuple(sorted(manifests))[:MAX_MANIFESTS_LISTED],
        suggested_commands=unique_commands,
        docs=tuple(sorted(docs)),
    )


def render_profile(
    analysis: RepositoryAnalysis,
    *,
    repository_full_name: str,
    issue_key: str,
    default_branch: str,
    task_branch: str,
    branch_created: bool,
    convention_description: str,
    convention_source: str,
    updated: date,
) -> str:
    """Render a deterministic ``CODE_FACTORY.md`` snapshot."""
    lines = [
        "# Code Factory Repository Profile",
        "",
        f"Last Updated: {updated.isoformat()}",
        "",
        "## Repository",
        f"- Repository: {repository_full_name}",
        f"- Jira issue: {issue_key.upper()}",
        f"- Default branch: {default_branch}",
        f"- Task branch: {task_branch}",
        f"- Branch created by INIT: {'yes' if branch_created else 'no'}",
        "",
        "## Languages",
    ]
    if analysis.languages:
        lines.extend(f"- {name}: {count} files" for name, count in analysis.languages)
    else:
        lines.append("- No recognized source files found.")
    lines.extend(["", "## Structure"])
    if analysis.top_level:
        for name, count in analysis.top_level:
            if name == "(root files)":
                lines.append(f"- Root files: {count}")
            else:
                lines.append(f"- `{name}/`: {count} files")
    else:
        lines.append("- No files found.")
    lines.extend(["", "## Build and Test", "- Detected manifests:"])
    if analysis.manifests:
        lines.extend(f"  - `{path}`" for path in analysis.manifests)
    else:
        lines.append("  - None detected.")
    if analysis.suggested_commands:
        lines.append("- Suggested commands (not executed or verified):")
        lines.extend(f"  - `{command}`" for command in analysis.suggested_commands)
    lines.extend(
        [
            "",
            "## Branch Conventions",
            f"- Detected convention: {convention_description}",
            f"- Convention source: {convention_source}",
            "",
            "## Scan Summary",
            f"- Files scanned: {analysis.files_scanned}",
            f"- Scan truncated: {'yes' if analysis.truncated else 'no'}",
        ]
    )
    if analysis.docs:
        lines.append(f"- Documentation entries: {', '.join(f'`{item}`' for item in analysis.docs)}")
    lines.extend(
        [
            "",
            "## Notes",
            "- Generated deterministically by Code Factory INIT from file names and manifests.",
            "- This profile is a regenerable snapshot; INIT replaces manual edits.",
            "",
        ]
    )
    return "\n".join(lines)


def analyze_repository(
    workspace_path: Path | str,
    *,
    repository_full_name: str,
    issue_key: str,
    default_branch: str,
    task_branch: str,
    branch_created: bool,
    convention_description: str,
    convention_source: str,
    updated: date,
) -> str:
    """Scan the Workspace and return a validated-format profile body."""
    analysis = scan_repository(workspace_path)
    return render_profile(
        analysis,
        repository_full_name=repository_full_name,
        issue_key=issue_key,
        default_branch=default_branch,
        task_branch=task_branch,
        branch_created=branch_created,
        convention_description=convention_description,
        convention_source=convention_source,
        updated=updated,
    )
