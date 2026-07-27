---
name: skill-conflict-scan
description: Detect routing ambiguity across an installed skill library — duplicate names, trigger phrases claimed by more than one skill, near-identical descriptions, and triggers so generic they capture unrelated requests — and propose a discriminator for each conflict. Trigger when the user says "/skill-conflict-scan", "why did the wrong skill run", "do my skills overlap", "audit my skill library", "which skills compete", or after installing a batch of new skills.
---

# Skill Conflict Scan

Compares declared skill metadata to find the places where two skills are competing for
the same request.

## When to use this

After installing skills from a new source, after authoring a batch of your own, and
whenever the wrong skill fires on a request.

## Inputs

Either a skills directory containing `SKILL.md` packs (frontmatter and `skill.yaml` are
both read, with `skill.yaml` taking precedence), or a JSON export of the installed list
from `m_list_skills`. Folders beginning with `_` or `.` are skipped.

## How to run it

```
python scripts/skill_conflict_scan.py \
  --input <skills-dir-or-export.json> \
  --outdir out/skill-conflict-scan
```

Tighten or loosen description matching with `--similarity-threshold` (default 0.55,
Jaccard overlap on content words).

## What it flags

- `SC001` **duplicate skill name** — invocation becomes non-deterministic. Blocking.
- `SC002` a trigger phrase claimed by more than one skill.
- `SC003` near-identical descriptions, with a generated discriminator naming the
  vocabulary unique to each side so you can rewrite them apart.
- `SC004` overly generic triggers such as "help", "check", or "go".
- `SC005` a skill with no description, invocable only by exact name.
- `SC006` a skill declaring no trigger phrases at all.

## How to read the result

`summary.contested_triggers` is the headline number. `sections.inventory` lists every
skill with its extracted triggers, which is also the fastest way to see what a skill
*actually* claims versus what you thought it claimed.

Work top-down: fix `SC001` first, then `SC002`, then decide whether `SC003` pairs
should be merged or separated.

## Limits — state these when you report

- Overlap is measured on declared metadata, not on runtime routing behaviour. Two
  skills can read as distinct and still collide in practice.
- Trigger extraction finds quoted phrases and slash commands. A skill that describes
  its triggers in prose without quotes will look trigger-less.
- Similarity is lexical, not semantic. Two skills can do the same thing in different
  words and score low.

## Guardrails

Reads skill metadata only. Never loads or executes a skill. No network. No cloud writes.
