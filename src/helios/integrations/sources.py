"""Which workflow ran: its files, and the commit they belong to."""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Iterable, Sequence
from pathlib import Path
from urllib.parse import unquote, urlsplit, urlunsplit

from helios.core.audit_record import WorkflowInfo
from helios.core.persist import hash_files

_SECRET_OPTION = re.compile(r"(token|password|passwd|secret|credential|api[-_]?key)", re.IGNORECASE)
_URL = re.compile(r"[a-z][a-z0-9+.-]*://[^\s'\"]+", re.IGNORECASE)
# A folder in an address that is a key: three parts joined by dots, the last two long and random,
# as in a JWT. Ferrum hands Nextflow such links, because they have to end in the file's name.
_KEY_IN_PATH = re.compile(r"/[\w-]+\.[\w-]{20,}\.[\w-]{20,}(?=/)")
MASK = "***"


def clean_url(url: str) -> str:
    """Drop user, password, query, fragment and a key in the path.

    A signed link in a report would be a key.
    """
    parts = urlsplit(url)
    if not parts.scheme or not parts.netloc:
        return url
    path = _KEY_IN_PATH.sub(f"/{MASK}", parts.path)
    return urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1], path, "", ""))


def clean_text(text: str) -> str:
    """The same for every address inside a longer text."""
    return _URL.sub(lambda match: clean_url(match.group(0)), text)


def clean_command(command: Sequence[str]) -> list[str]:
    """A command line without secrets: options that name one, and addresses that carry one."""
    cleaned: list[str] = []
    hide_next = False
    for word in command:
        if hide_next and not word.startswith("-"):
            cleaned.append(MASK)
            hide_next = False
            continue
        hide_next = False
        name, equals, _ = word.partition("=")
        if _SECRET_OPTION.search(name) and (word.startswith("-") or equals):
            cleaned.append(f"{name}={MASK}" if equals else word)
            hide_next = not equals
            continue
        cleaned.append(clean_text(word))
    return cleaned


def clean_value(value: object, name: str = "") -> object:
    """The same for parameters of any depth."""
    if isinstance(value, dict):
        return {str(key): clean_value(item, str(key)) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [clean_value(item, name) for item in value]
    if isinstance(value, str):
        return MASK if value and _SECRET_OPTION.search(name) else clean_text(value)
    return value


def strings(value: object) -> list[str]:
    """Every text in a JSON value."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in strings(item)]
    if isinstance(value, list):
        return [text for item in value for text in strings(item)]
    return []


def local_path(address: str, base: Path) -> Path | None:
    """The path behind an address or a relative name, or None if it lies on another machine."""
    parts = urlsplit(address)
    if parts.scheme == "file":
        return Path(unquote(parts.path))
    if parts.scheme:
        return None
    return base / address


def linked_files(main: Path, link: re.Pattern[str]) -> list[Path]:
    """A workflow file and the files it names, directly or through another one."""
    found: dict[Path, None] = {}
    waiting = [main.resolve()]
    while waiting:
        file = waiting.pop(0)
        if file in found or not file.is_file():
            continue
        found[file] = None
        text = file.read_text(encoding="utf-8", errors="replace")
        for name in link.findall(text):
            target = local_path(name, file.parent)
            if target is not None:
                waiting.append(target.resolve())
    return list(found)


def source_files(
    root: Path,
    suffixes: Iterable[str],
    names: Iterable[str] = (),
    folders: Iterable[str] = (),
    skip: Iterable[Path] = (),
) -> list[Path]:
    """Files of a workflow below ``root``, without results, scratch and hidden trees.

    A file counts by its suffix, by its name, or because it lies in one of ``folders``
    (``bin``, ``scripts``), directly or deeper.
    """
    wanted_suffixes, wanted_names, wanted_folders = set(suffixes), set(names), set(folders)
    skipped = {path.resolve() for path in skip} - {root.resolve()}
    found: list[Path] = []
    for folder, subfolders, filenames in os.walk(root):
        here = Path(folder)
        subfolders[:] = sorted(
            name
            for name in subfolders
            if not name.startswith(".") and (here / name).resolve() not in skipped
        )
        inside = bool(wanted_folders & set(here.relative_to(root).parts))
        found.extend(
            here / name
            for name in sorted(filenames)
            if not name.startswith(".")
            and (inside or name in wanted_names or Path(name).suffix in wanted_suffixes)
        )
    return found


def _git(folder: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(
            ["git", "-C", str(folder), *args],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def describe_workflow(
    root: Path,
    files: Sequence[Path],
    main_file: Path | None = None,
    name: str | None = None,
    version: str | None = None,
    source: str | None = None,
) -> WorkflowInfo:
    """Hash the files and add commit and origin, if ``root`` belongs to a git repository."""
    commit = modified = None
    if files and _git(root, "ls-files", "--error-unmatch", "--", str(files[0].resolve())):
        # Only then the commit says something about these files, not about a folder above them.
        commit = _git(root, "rev-parse", "HEAD")
        status = _git(root, "status", "--porcelain", "--", *(str(f.resolve()) for f in files))
        modified = None if status is None else bool(status)
        source = source or _git(root, "remote", "get-url", "origin")
    return WorkflowInfo(
        name=name,
        version=version,
        source=clean_url(source) if source else None,
        commit=commit,
        modified=modified,
        main_file=str(main_file) if main_file else None,
        files=hash_files(files),
    )
