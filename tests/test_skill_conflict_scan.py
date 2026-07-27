"""Tests for skill-conflict-scan."""

from __future__ import annotations

import json

import pytest

import skill_conflict_scan as scs
from scoutkit.io import EvidenceError


def analyze(skills, tmp_path, *, threshold=0.55):
    path = tmp_path / "skills.json"
    path.write_text(json.dumps({"skills": skills}), encoding="utf-8")
    return scs.analyze(scs.argparse.Namespace(input=str(path), similarity_threshold=threshold))


def codes(report) -> set[str]:
    return {f.code for f in report.findings}


class TestTriggerExtraction:
    def test_extracts_quoted_phrases(self):
        found = scs.extract_triggers('Trigger when the user says "build a brief" or "exec update".')
        assert "build a brief" in found and "exec update" in found

    def test_extracts_slash_commands(self):
        assert "/brief-builder" in scs.extract_triggers("Use this when the user says /brief-builder to start.")

    def test_deduplicates(self):
        found = scs.extract_triggers('Trigger when the user says "go now" or "go now".')
        assert found.count("go now") == 1

    def test_returns_empty_when_no_triggers(self):
        assert scs.extract_triggers("A skill that does something useful.") == []


class TestSimilarity:
    def test_identical_token_sets_score_one(self):
        assert scs.jaccard({"a", "b"}, {"a", "b"}) == 1.0

    def test_disjoint_sets_score_zero(self):
        assert scs.jaccard({"a"}, {"b"}) == 0.0

    def test_empty_set_scores_zero(self):
        assert scs.jaccard(set(), {"a"}) == 0.0

    def test_partial_overlap_is_proportional(self):
        assert scs.jaccard({"a", "b"}, {"b", "c"}) == pytest.approx(1 / 3)


class TestConflictDetection:
    def test_duplicate_names_block(self, tmp_path):
        report = analyze([
            {"name": "router", "description": "Routes tickets to queues."},
            {"name": "router", "description": "Something entirely different about weather."},
        ], tmp_path)
        assert "SC001" in codes(report)
        assert report.verdict == "block"

    def test_shared_trigger_phrase_is_flagged(self, tmp_path):
        report = analyze([
            {"name": "alpha", "description": 'Trigger when the user says "make a brief" for alpha work.'},
            {"name": "beta", "description": 'Trigger when the user says "make a brief" for beta work.'},
        ], tmp_path)
        assert "SC002" in codes(report)
        assert report.summary["contested_triggers"] == 1

    def test_distinct_triggers_are_not_contested(self, tmp_path):
        report = analyze([
            {"name": "alpha", "description": 'Trigger when the user says "alpha report" for pipeline work.'},
            {"name": "beta", "description": 'Trigger when the user says "beta ledger" for accounting tasks.'},
        ], tmp_path)
        assert "SC002" not in codes(report)

    def test_near_identical_descriptions_are_flagged_with_a_discriminator(self, tmp_path):
        report = analyze([
            {"name": "brief-builder",
             "description": "Builds an evidence grounded executive brief from approved files and notes."},
            {"name": "briefing-composer",
             "description": "Builds an evidence grounded executive briefing from approved notes and files."},
        ], tmp_path)
        similar = [f for f in report.findings if f.code == "SC003"]
        assert similar and similar[0].recommendation

    def test_unrelated_descriptions_are_not_flagged(self, tmp_path):
        report = analyze([
            {"name": "alpha", "description": "Converts spreadsheets into charts for finance reviews."},
            {"name": "beta", "description": "Monitors container health and restarts crashed services."},
        ], tmp_path)
        assert "SC003" not in codes(report)

    def test_generic_trigger_is_flagged(self, tmp_path):
        report = analyze([
            {"name": "helper", "description": 'Trigger when the user says "help" or "go".'},
        ], tmp_path)
        assert "SC004" in codes(report)

    def test_missing_description_is_flagged(self, tmp_path):
        assert "SC005" in codes(analyze([{"name": "silent", "description": ""}], tmp_path))

    def test_missing_triggers_is_flagged(self, tmp_path):
        report = analyze([
            {"name": "quiet", "description": "Performs a specific narrow accounting reconciliation task."},
        ], tmp_path)
        assert "SC006" in codes(report)

    def test_threshold_is_configurable(self, tmp_path):
        skills = [
            {"name": "alpha", "description": "Builds reports from spreadsheet data quickly."},
            {"name": "beta", "description": "Builds dashboards from spreadsheet data quickly."},
        ]
        assert "SC003" in codes(analyze(skills, tmp_path, threshold=0.3))
        assert "SC003" not in codes(analyze(skills, tmp_path, threshold=0.99))


class TestDirectoryLoading:
    def test_reads_skill_md_frontmatter(self, tmp_path):
        folder = tmp_path / "skills" / "demo"
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            '---\nname: demo\ndescription: Trigger when the user says "demo this".\n---\n\nBody.\n',
            encoding="utf-8")
        loaded = scs.load_skills(str(tmp_path / "skills"))
        assert loaded[0]["name"] == "demo"
        assert "demo this" in loaded[0]["triggers"]

    def test_skill_yaml_overrides_frontmatter(self, tmp_path):
        folder = tmp_path / "skills" / "demo"
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text("---\nname: old\n---\nBody.\n", encoding="utf-8")
        (folder / "skill.yaml").write_text("slug: new\nsummary: A newer summary.\n", encoding="utf-8")
        assert scs.load_skills(str(tmp_path / "skills"))[0]["name"] == "new"

    def test_underscore_folders_are_skipped(self, tmp_path):
        for name in ("_template", "real"):
            folder = tmp_path / "skills" / name
            folder.mkdir(parents=True)
            (folder / "SKILL.md").write_text("---\nname: x\n---\nBody.\n", encoding="utf-8")
        assert len(scs.load_skills(str(tmp_path / "skills"))) == 1

    def test_scans_this_repo_cleanly(self, pack_root):
        loaded = scs.load_skills(str(pack_root))
        assert len(loaded) == 1, "a standalone repo declares exactly one skill"
        assert loaded[0]["name"] == "skill-conflict-scan"

    def test_this_repo_has_no_blocking_conflicts(self, pack_root):
        report = scs.analyze(scs.argparse.Namespace(
            input=str(pack_root), similarity_threshold=0.55))
        assert "SC001" not in codes(report)
        assert "SC002" not in codes(report)

    def test_missing_path_is_an_evidence_error(self, tmp_path):
        with pytest.raises(EvidenceError):
            scs.load_skills(str(tmp_path / "absent"))

    def test_directory_with_no_skills_is_an_evidence_error(self, tmp_path):
        empty = tmp_path / "empty"
        empty.mkdir()
        with pytest.raises(EvidenceError):
            scs.load_skills(str(empty))


class TestBundledExample:
    def test_example_export_surfaces_every_conflict_class(self, template):
        report = scs.analyze(scs.argparse.Namespace(
            input=str(template("skill-conflict-scan", "skill-export.example.json")),
            similarity_threshold=0.55))
        assert {"SC001", "SC002", "SC003", "SC004", "SC005"} <= codes(report)
        assert report.verdict == "block"
        assert report.summary["skills_scanned"] == 6


class TestCli:
    def test_writes_artifacts(self, template, tmp_path):
        code = scs.main(["--input", str(template("skill-conflict-scan", "skill-export.example.json")),
                         "--outdir", str(tmp_path / "o"), "--quiet"])
        assert code == 0
        assert (tmp_path / "o" / "skill-conflict-scan.md").is_file()


class TestRealSkillLibrary:
    """Regression: against a real 61-skill library v1.0.0 produced 13 high-severity
    trigger collisions, effectively all false.

    Two causes: slash commands were harvested from the whole body including
    prohibitions ("Never invoke /image"), and any quoted string became a trigger,
    so path placeholders and bare function words were reported as contested.
    """

    def test_a_prohibited_command_is_not_claimed(self):
        body = ("---\nname: demo-scenario-factory\n---\n"
                "Build fictitious demo packs.\n"
                "- Never invoke `/image`, `/vids`, `/clipchamp`, browser, M365, mail, or Teams.\n")
        triggers = scs.extract_triggers(body, "demo-scenario-factory")
        assert "/image" not in triggers
        assert "/clipchamp" not in triggers

    def test_a_cross_reference_is_not_a_claim(self):
        body = "Do **not** trigger for: video (use `/vids` or `/clipchamp`), diagrams, or charts."
        assert scs.extract_triggers(body, "image") == []

    def test_a_skill_still_claims_its_own_command(self):
        body = "# Clipchamp\nTrigger when the user says /clipchamp or asks to edit a video."
        assert "/clipchamp" in scs.extract_triggers(body, "clipchamp")

    def test_declared_trigger_phrases_are_still_extracted(self):
        body = ('Trigger when the user says "review my changes", "review this PR", '
                'or runs /code-review.')
        triggers = scs.extract_triggers(body, "code-review")
        assert "review my changes" in triggers
        assert "/code-review" in triggers

    def test_trigger_whenever_phrasing_is_recognized(self):
        body = 'Trigger whenever a .pdf file is the input, or the user mentions "extract from pdf".'
        assert "extract from pdf" in scs.extract_triggers(body, "pdf")

    def test_quoted_values_are_not_triggers(self):
        body = ('Trigger when the user says "run the audit". '
                'Write results to "<local-workspace>\\evidence.json" using mode "healthcare-organization".')
        triggers = scs.extract_triggers(body, "audit-evidence-pack")
        assert "run the audit" in triggers
        for value in ("<local-workspace>", "<local-workspace>\\evidence.json", "healthcare-organization"):
            assert value not in triggers

    def test_bare_function_words_are_not_triggers(self):
        body = 'Trigger when the user says "what" or "the".'
        assert scs.extract_triggers(body, "diff") == []
