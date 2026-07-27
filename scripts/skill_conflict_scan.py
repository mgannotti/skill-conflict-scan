#!/usr/bin/env python3
"""skill-conflict-scan — find skills that compete for the same request.

Reads a skill library (a directory of SKILL.md / skill.yaml packs, or a JSON export
of the installed list) and reports where routing is ambiguous: duplicate names,
shared trigger phrases, near-identical descriptions, and triggers so generic they
will capture unrelated requests. Proposes a discriminator for each conflict.

Offline. Reads skill metadata only; never loads or executes a skill.
"""

from __future__ import annotations

import argparse
import re
import sys
from itertools import combinations
from pathlib import Path
from typing import Any, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))

from scoutkit import Finding, Report, Severity, mask_prohibitions, read_json, read_text  # noqa: E402
from scoutkit.cli import run  # noqa: E402
from scoutkit.io import EvidenceError  # noqa: E402

SKILL = "skill-conflict-scan"
TITLE = "Skill Conflict Scan — routing ambiguity report"

STOPWORDS = frozenset("""
a an and are as at be by for from has have in into is it its of on or that the to use used
uses using when with will you your this these those it's user users skill skills also any all
""".split())

# Phrases too generic to route on; a trigger consisting only of these is a magnet.
GENERIC_TRIGGERS = frozenset({
    "help", "do this", "run it", "go", "start", "make it", "fix it", "check", "review",
    "update", "create", "build", "analyze", "summarize", "report", "process", "handle it",
})

_TRIGGER_SENTENCE = re.compile(
    r"(?:trigger(?:s|ed)?\s*(?::|when(?:ever)?\b|include(?:s)?\b|on\b)"
    r"|use\s+(?:this\s+(?:skill\s+)?)?when(?:ever)?\b"
    r"|invoke\s+when(?:ever)?\b|applies\s+when(?:ever)?\b"
    r"|user\s+(?:says|mentions|asks|writes)\b"
    r"|run\s+it\s+with\b)"
    # The clause plus any wrapped continuation lines, stopping at a blank line.
    r"([^\n]*(?:\n(?!\s*\n)[^\n]*){0,4})",
    re.IGNORECASE,
)
_QUOTED = re.compile(r"[\"“”']([^\"“”']{3,60})[\"“”']")
_SLASH = re.compile(r"(?<![\w/])/([a-z][a-z0-9-]{2,50})\b")
_FRONTMATTER = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_YAML_SCALAR = re.compile(r"^(name|slug|title|description|summary)\s*:\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE)

# A quoted string is only a trigger if a user could plausibly type it. Anything
# carrying markup, punctuation structure, or a file extension is a quoted *value* —
# a path, a placeholder, a YAML key, a frontmatter fence — not a trigger phrase.
_TRIGGER_SHAPE = re.compile(r"^[a-z0-9][a-z0-9 \-'’,.?!]{2,59}$", re.IGNORECASE)
_FUNCTION_WORDS = frozenset({
    "what", "when", "where", "why", "how", "who", "which", "the", "and", "but", "for",
    "yes", "no", "none", "all", "any", "true", "false", "todo", "tbd", "n/a",
})


def _tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z][a-z0-9'-]{2,}", text.lower())
    return {w for w in words if w not in STOPWORDS}


def jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


_NEW_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")


def _trigger_clause(captured: str) -> str:
    """Trim a captured trigger clause at the first new sentence.

    The capture deliberately spans wrapped lines so multi-line trigger lists stay
    intact, but it must not run on into the next instruction — otherwise quoted
    *values* from the following sentence ("write results to ...") are harvested as
    trigger phrases.
    """
    return _NEW_SENTENCE.split(captured, maxsplit=1)[0]


def _plausible_trigger(phrase: str) -> bool:
    """Reject quoted strings that are values rather than things a user would type."""
    if not _TRIGGER_SHAPE.match(phrase):
        return False
    return phrase.lower() not in _FUNCTION_WORDS


def extract_triggers(description: str, own_slug: str = "") -> list[str]:
    """Pull the trigger phrases a skill *claims*: quoted phrases and /slash commands.

    Two things a naive scan gets wrong on a real library:

    - A skill that documents a prohibition ("Never invoke ``/image``") or a
      cross-reference ("``/storyboard`` may consume this output") is not claiming
      those commands. Only text under a prohibition is excluded, and a slash
      command is only treated as a claim when the skill declares it in a trigger
      context or it matches the skill's own slug.
    - Quoted *values* — path placeholders, filenames, flags, bare function words —
      are not trigger phrases, so they are filtered out.
    """
    commanded = mask_prohibitions(description)
    sentences = [_trigger_clause(s) for s in _TRIGGER_SENTENCE.findall(commanded)]

    found: list[str] = []
    for sentence in sentences:
        found.extend(m.strip().lower() for m in _QUOTED.findall(sentence) if _plausible_trigger(m.strip()))
        found.extend("/" + m.lower() for m in _SLASH.findall(sentence))

    # A skill always claims its own slash command, wherever it is written.
    if own_slug:
        own = "/" + own_slug.lower().lstrip("/")
        if own in ("/" + m.lower() for m in _SLASH.findall(commanded)):
            found.append(own)

    seen: list[str] = []
    for phrase in found:
        normalized = " ".join(phrase.split())
        if normalized and normalized not in seen:
            seen.append(normalized)
    return seen


def _parse_yaml_ish(text: str) -> dict[str, str]:
    """Extract the handful of scalar keys we need without a YAML dependency."""
    return {m.group(1).lower(): m.group(2).strip().strip("\"'") for m in _YAML_SCALAR.finditer(text)}


def load_from_directory(root: Path) -> list[dict[str, Any]]:
    """Load skills from a directory of packs.

    ``skill.yaml`` is the authoritative catalog record in this convention, so its
    slug and summary win over ``SKILL.md`` frontmatter when both are present.
    """
    skills: list[dict[str, Any]] = []
    for skill_md in sorted(root.rglob("SKILL.md")):
        folder = skill_md.parent
        if folder.name.startswith("_") or folder.name.startswith("."):
            continue
        text = read_text(skill_md)
        frontmatter_meta: dict[str, str] = {}
        frontmatter = _FRONTMATTER.match(text)
        if frontmatter:
            frontmatter_meta = _parse_yaml_ish(frontmatter.group(1))

        yaml_path = folder / "skill.yaml"
        yaml_meta = _parse_yaml_ish(read_text(yaml_path)) if yaml_path.is_file() else {}

        name = (yaml_meta.get("slug") or yaml_meta.get("name")
                or frontmatter_meta.get("name") or frontmatter_meta.get("slug") or folder.name)
        description = (yaml_meta.get("summary") or yaml_meta.get("description")
                       or frontmatter_meta.get("description") or frontmatter_meta.get("summary") or "")
        skills.append({"name": name, "description": description, "body": text, "source": str(folder)})
    return skills


def load_skills(path: str) -> list[dict[str, Any]]:
    p = Path(path)
    if not p.exists():
        raise EvidenceError(f"no such path: {p}")

    if p.is_dir():
        skills = load_from_directory(p)
    else:
        payload = read_json(p)
        if isinstance(payload, dict):
            payload = payload.get("skills") or [payload]
        if not isinstance(payload, list):
            raise EvidenceError("skill export must be a list of skill objects")
        skills = [{
            "name": str(item.get("name") or item.get("slug") or f"skill-{i}"),
            "description": str(item.get("description") or item.get("summary") or ""),
            "body": str(item.get("instructions") or item.get("description") or ""),
            "source": str(item.get("location") or item.get("id") or "export"),
        } for i, item in enumerate(payload, start=1) if isinstance(item, dict)]

    if not skills:
        raise EvidenceError(f"no skills found at {p}")

    for skill in skills:
        corpus = f"{skill['description']}\n{skill['body']}"
        skill["triggers"] = extract_triggers(corpus, skill.get("name", ""))
        skill["tokens"] = _tokens(skill["description"] or skill["body"][:2000])
    return skills


def _discriminator(left: dict[str, Any], right: dict[str, Any]) -> str:
    """Suggest the wording that would separate two overlapping skills."""
    unique_left = sorted(left["tokens"] - right["tokens"])[:4]
    unique_right = sorted(right["tokens"] - left["tokens"])[:4]
    if unique_left and unique_right:
        return (f"Lead '{left['name']}' with {', '.join(unique_left)} and "
                f"'{right['name']}' with {', '.join(unique_right)}, and say explicitly in each "
                "description when to prefer the other.")
    return (f"The two descriptions share almost all of their vocabulary. Merge them, or give "
            f"'{right['name']}' a distinct scope sentence naming what it does that "
            f"'{left['name']}' does not.")


def analyze(args: argparse.Namespace) -> Report:
    skills = load_skills(args.input)
    report = Report(skill=SKILL, subject=Path(args.input).name)

    def add(code: str, severity: str, title: str, detail: str, rec: str, locator: str) -> None:
        report.add(Finding(code=code, severity=severity, title=title, detail=detail,
                           locator=locator, recommendation=rec))

    # Duplicate names.
    by_name: dict[str, list[dict[str, Any]]] = {}
    for skill in skills:
        by_name.setdefault(skill["name"].strip().lower(), []).append(skill)
    for name, group in sorted(by_name.items()):
        if len(group) > 1:
            add("SC001", Severity.CRITICAL, "Duplicate skill name",
                f"{len(group)} skills share the name '{name}': {', '.join(s['source'] for s in group)}. "
                "Invocation is non-deterministic.",
                "Rename all but one. Two skills cannot answer to the same name.", name)

    # Shared explicit triggers.
    trigger_owners: dict[str, list[str]] = {}
    for skill in skills:
        for trigger in skill["triggers"]:
            trigger_owners.setdefault(trigger, []).append(skill["name"])
    for trigger, owners in sorted(trigger_owners.items()):
        unique = sorted(set(owners))
        if len(unique) > 1:
            add("SC002", Severity.HIGH, "Trigger phrase claimed by multiple skills",
                f"\"{trigger}\" is claimed by: {', '.join(unique)}.",
                "Give the phrase to exactly one skill and qualify the others with an extra word.", trigger)

    # Generic triggers.
    for skill in skills:
        generic = [t for t in skill["triggers"] if t.lstrip("/") in GENERIC_TRIGGERS]
        if generic:
            add("SC004", Severity.MEDIUM, "Overly generic trigger",
                f"'{skill['name']}' claims generic phrase(s): {', '.join(generic)}. "
                "These will capture unrelated requests.",
                "Qualify each with a noun that names the artifact or domain the skill acts on.", skill["name"])

    # Description similarity.
    for left, right in combinations(sorted(skills, key=lambda s: s["name"]), 2):
        score = jaccard(left["tokens"], right["tokens"])
        if score >= args.similarity_threshold:
            severity = Severity.HIGH if score >= args.similarity_threshold + 0.15 else Severity.MEDIUM
            add("SC003", severity, "Near-identical descriptions",
                f"'{left['name']}' and '{right['name']}' overlap at {score:.0%} of their description vocabulary.",
                _discriminator(left, right), f"{left['name']} ~ {right['name']}")

    # Hygiene.
    for skill in skills:
        if not skill["description"].strip():
            add("SC005", Severity.MEDIUM, "Skill has no description",
                f"'{skill['name']}' provides no description, so it can only ever be invoked by exact name.",
                "Write a description that names the trigger conditions and the produced artifact.", skill["name"])
        elif not skill["triggers"]:
            add("SC006", Severity.LOW, "No explicit trigger phrases",
                f"'{skill['name']}' declares no quoted trigger phrases or slash command.",
                "Add a 'Trigger when the user says ...' sentence with quoted phrases.", skill["name"])

    inventory = sorted(
        ({"name": s["name"], "source": s["source"], "triggers": s["triggers"],
          "description_words": len(s["tokens"])} for s in skills),
        key=lambda s: s["name"],
    )
    contested = sum(1 for owners in trigger_owners.values() if len(set(owners)) > 1)
    report.sections = {"inventory": inventory}
    report.summary = {
        "skills_scanned": len(skills),
        "distinct_triggers": len(trigger_owners),
        "contested_triggers": contested,
        "skills_without_triggers": sum(1 for s in skills if not s["triggers"]),
        "similarity_threshold": args.similarity_threshold,
    }
    report.note("Overlap is measured on declared metadata, not on runtime routing behaviour.")
    report.decide_verdict()
    return report


def _extend(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--similarity-threshold", type=float, default=0.55,
                        help="Jaccard overlap at which two descriptions are flagged (default: 0.55).")


def main(argv: list[str] | None = None) -> int:
    return run(argv, skill=SKILL, title=TITLE, analyze=analyze, extend=_extend,
               description="Detect overlapping trigger phrases and descriptions across installed skills.")


if __name__ == "__main__":
    raise SystemExit(main())
