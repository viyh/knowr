"""Where an instruction file holds, when that's less than its whole project or every agent."""

from pathlib import PurePosixPath

OVERRIDE = "AGENTS.override.md"
"""What Codex reads in place of the AGENTS.md beside it."""
NEAREST = ("AGENTS.md", OVERRIDE, "CLAUDE.md", "CLAUDE.local.md", "GEMINI.md")
"""Instruction files that hold in the folder they're in."""


def limit(path: str | None, project: str | None) -> str:
    """The agent and folder a file only holds for, such as "for Codex and in web"; empty when it holds everywhere."""
    folder = _folder(path, project)
    return " and ".join([*(["for Codex"] if PurePosixPath(path or "").name == OVERRIDE else []), *([f"in {folder}"] if folder else [])])


def names(path: str | None, project: str | None) -> str:
    """The names in a file's limit, which a claim from it may use though no line has them."""
    folder = _folder(path, project)
    return f"{limit(path, project)} {PurePosixPath(project or '').name}/{folder}" if folder else limit(path, project)


def _folder(path: str | None, project: str | None) -> str:
    """The folder in its project that an instruction file holds in; empty for the project's own."""
    file = PurePosixPath(path or "")
    if not project or file.name not in NEAREST or not file.is_relative_to(project):
        return ""
    folder = file.parent.relative_to(project)
    return "" if not folder.parts or folder.parts[0].startswith(".") else str(folder)
