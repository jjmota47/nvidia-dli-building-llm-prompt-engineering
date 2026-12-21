#!/usr/bin/env python3
"""Project every learner notebook from one serialized localization graph."""

import argparse
import copy
import fcntl
import fnmatch
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path


def _source(text):
    lines = text.split("\n")
    return [line + "\n" if index < len(lines) - 1 else line for index, line in enumerate(lines)]


def _cell_id(value):
    return value if re.fullmatch(r"[a-zA-Z0-9-_]{1,64}", value) else hashlib.sha256(value.encode()).hexdigest()[:16]


def _cell(cell_type, text, definition):
    cell = {
        "cell_type": cell_type,
        "metadata": copy.deepcopy(definition.get("metadata", {})),
        "source": _source(text),
    }
    if definition.get("id"):
        cell["id"] = _cell_id(definition["id"])
    if cell_type == "code":
        cell.update(execution_count=None, outputs=[])
    return cell


def _project(entry, language, notebook, mode="exercises"):
    definitions = entry["cells"]
    ids = {definition.get("id"): index for index, definition in enumerate(definitions)}
    existing = {cell.get("id"): cell for cell in notebook.get("cells", []) if cell.get("id")}
    positional_match = (
        len(notebook.get("cells", [])) == len(definitions)
        and all(cell.get("cell_type") == definition.get("cell_type")
                for cell, definition in zip(notebook.get("cells", []), definitions))
    )
    extras = {}
    for extra in entry.get("lang_extras", {}).get(language, []):
        if "after_id" in extra:
            after = -1 if extra["after_id"] is None else ids.get(extra["after_id"])
            if after is None:
                raise ValueError(f"unknown extra anchor {extra['after_id']!r}")
        else:
            after = extra["after_cell"]
        extras.setdefault(after, []).append(extra)

    cells = [_cell(extra["cell_type"], extra["content"], extra) for extra in extras.get(-1, [])]
    for index, definition in enumerate(definitions):
        if language not in definition.get("exclude_languages", []):
            content = definition.get("solution", definition["content"]) if mode == "solutions" and entry.get("role") != "assessment" else definition["content"]
            has_solution = mode == "solutions" and entry.get("role") != "assessment" and "solution" in definition
            same_mode = notebook.get("metadata", {}).get("course_mode", "exercises") == mode
            if (definition.get("preserve_source") or entry.get("role") == "assessment" and definition.get("cell_type") == "code") and not has_solution and (same_mode or entry.get("role") == "assessment" or definition.get("id") == "course-language-switch"):
                current = existing.get(_cell_id(definition["id"])) or existing.get(definition["id"])
                if current is None and positional_match:
                    candidate = notebook["cells"][index]
                    if candidate.get("cell_type") == definition.get("cell_type"):
                        current = candidate
                if current is None:
                    raise ValueError(f"missing preserved cell {definition.get('id')!r}")
                text = "".join(current.get("source", []))
            else:
                text = content[language] if isinstance(content, dict) else content
            if definition.get("id") == "course-language-switch":
                # Keep Run All in the selected mode after a CLI or notebook switch.
                text = re.sub(r'(?m)^MODE\s*=.*$', f'MODE = "{mode}"  # exercises, solutions', text)
            cells.append(_cell(definition["cell_type"], text, definition))
        cells.extend(_cell(extra["cell_type"], extra["content"], extra) for extra in extras.get(index, []))

    projected = copy.deepcopy(notebook)
    projected["cells"] = cells
    projected["nbformat"] = 4
    projected["nbformat_minor"] = max(5, int(projected.get("nbformat_minor", 5)))
    if entry.get("role") != "assessment":
        projected.setdefault("metadata", {})["course_mode"] = mode
        projected["metadata"]["course_language"] = language
    return projected


def _switch_language(language, notebook_dir=".", graph_path="composer/translation_web.json", mode=None, preserve_extra_notebooks=False):
    notebook_dir = Path(notebook_dir)
    graph_path = Path(graph_path)
    if not graph_path.is_file():
        print(f"Error: {graph_path} not found")
        return False
    graph = json.loads(graph_path.read_text(encoding="utf-8"))

    if mode is not None and mode not in ("exercises", "solutions"):
        print("Error: mode must be exercises or solutions")
        return False

    languages = graph.get("languages")
    if not isinstance(languages, list) or not languages or len(languages) != len(set(languages)):
        print("Error: translation graph has invalid 'languages' metadata")
        return False
    if language not in languages:
        print(f"Error: unknown language '{language}'. Choose from: {', '.join(languages)}")
        return False

    notebooks = graph.get("notebooks")
    if not isinstance(notebooks, dict) or not notebooks:
        print("Error: translation graph has invalid 'notebooks' metadata")
        return False
    patterns = graph.get("notebook_globs", ["*.ipynb"])
    ignored_patterns = graph.get("ignored_notebook_globs", [])
    if (
        not isinstance(ignored_patterns, list)
        or any(not isinstance(pattern, str) or not pattern for pattern in ignored_patterns)
    ):
        print("Error: translation graph has invalid 'ignored_notebook_globs' metadata")
        return False
    discovered = {
        path.relative_to(notebook_dir).as_posix()
        for pattern in patterns
        for path in notebook_dir.glob(pattern)
        if path.is_file()
    }
    expected = set(notebooks)
    ignored = {
        relative
        for relative in discovered
        if any(fnmatch.fnmatch(relative.lower(), pattern.lower()) for pattern in ignored_patterns)
    }
    hidden = expected & ignored
    if hidden:
        print(f"Error: ignored notebook pattern matches canonical notebook(s): {', '.join(sorted(hidden))}")
        return False
    discovered -= ignored
    if expected - discovered or (discovered - expected and not preserve_extra_notebooks):
        print(
            "Error: translation graph and learner notebooks differ: "
            f"missing={', '.join(sorted(expected - discovered)) or 'none'}; "
            f"unexpected={', '.join(sorted(discovered - expected)) or 'none'}"
        )
        return False

    projected = {}
    try:
        current = {relative: json.loads((notebook_dir / relative).read_text(encoding="utf-8")) for relative in notebooks}
        if mode is None:
            modes = {notebook.get("metadata", {}).get("course_mode", "exercises") for relative, notebook in current.items() if notebooks[relative].get("role") != "assessment"}
            if len(modes) != 1 or not modes.issubset({"exercises", "solutions"}):
                raise ValueError("mixed notebook modes; choose --mode exercises or --mode solutions")
            mode = modes.pop()
        for relative, entry in notebooks.items():
            if "assessment" in relative.lower() and entry.get("role") != "assessment":
                raise ValueError(f"{relative}: assessment notebook requires the assessment role")
            for index, definition in enumerate(entry.get("cells", [])):
                solution = definition.get("solution")
                if solution is not None:
                    if entry.get("role") == "assessment":
                        raise ValueError(f"{relative}: assessment cannot define solution-mode content")
                    if definition.get("cell_type") == "code" and not isinstance(solution, str):
                        raise ValueError(f"{relative} cell {index}: solution code must be shared across languages")
                    if not isinstance(solution, (str, dict)) or isinstance(solution, dict) and set(solution) != set(languages):
                        raise ValueError(f"{relative} cell {index}: incomplete solution languages")
                if definition.get("cell_type") == "code" and isinstance(definition.get("content"), dict):
                    raise ValueError(f"{relative} cell {index} has localized executable code")
                content = definition.get("content")
                if language not in definition.get("exclude_languages", []) and isinstance(content, dict) and language not in content:
                    raise ValueError(f"{relative} cell {index} has no content for '{language}'")
            for extra in entry.get("lang_extras", {}).get(language, []):
                if extra.get("cell_type") == "code":
                    raise ValueError(f"{relative} has locale-only executable code for '{language}'")
            notebook = current[relative]
            projected[relative] = _project(entry, language, notebook, mode)
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
        print(f"Error: {error}")
        return False

    temporary = []
    try:
        for relative, notebook in projected.items():
            target = notebook_dir / relative
            descriptor, name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(notebook, stream, ensure_ascii=False, indent=1)
                stream.write("\n")
            os.chmod(name, target.stat().st_mode & 0o777)
            temporary.append((Path(name), target))
        for source, target in temporary:
            os.replace(source, target)
    finally:
        for source, _ in temporary:
            source.unlink(missing_ok=True)

    print(f"Done! Switched {len(projected)} notebooks to {graph.get('lang_names', {}).get(language, language)} ({mode}). Assessment exercises are unchanged by mode.")
    return True



def switch_language(language, notebook_dir=".", graph_path="composer/translation_web.json", mode=None, preserve_extra_notebooks=False):
    with (Path(notebook_dir) / ".course-mode.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _switch_language(language, notebook_dir, graph_path, mode, preserve_extra_notebooks)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("language")
    parser.add_argument("--mode", choices=("exercises", "solutions"), help="Keep the current mode when omitted")
    parser.add_argument("--preserve-extra-notebooks", action="store_true", help="Keep learner-created notebooks outside the authored graph unchanged")
    args = parser.parse_args()
    raise SystemExit(0 if switch_language(args.language.lower().strip(), mode=args.mode, preserve_extra_notebooks=args.preserve_extra_notebooks) else 1)
