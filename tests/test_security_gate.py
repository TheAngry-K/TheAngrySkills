import json
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GATE = ROOT / "scripts" / "security-gate.py"


def run_gate(skills_root: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(GATE), str(skills_root)], capture_output=True, text=True, check=False)


def run_report(monkeypatch, root, skills, capsys, *, count=None, invalid_json=False, scanner_status=1):
    report = {
        "schema_version": 1,
        "report_type": "skill_root_scan",
        "root": {"path": str(root), "skill_count": len(skills) if count is None else count},
        "verdict": skills[0][1],
        "summary": {"blocking_skill_count": len(skills), "review_skill_count": 0},
        "skills": [{"path": str(root / path), "verdict": verdict} for path, verdict in skills],
    }

    def scanner(command, *, stdout, check):
        if invalid_json:
            stdout.write("{")
        else:
            json.dump(report, stdout)
        return subprocess.CompletedProcess(command, scanner_status)

    gate = runpy.run_path(str(GATE))
    with monkeypatch.context() as patch:
        patch.setattr(sys, "argv", [str(GATE), str(root)])
        patch.setattr(subprocess, "run", scanner)
        status = gate["main"]()
    return status, capsys.readouterr().out


@pytest.mark.parametrize("verdict", ["blocked_malicious", "quarantine"])
@pytest.mark.parametrize("subdir", ["engineering", "mirrors-fixture"])
def test_only_owned_blocking_verdict_fails_the_gate(tmp_path, monkeypatch, capsys, subdir, verdict):
    skill = f"{subdir}/sample"
    status, summary = run_report(monkeypatch, tmp_path, [(skill, verdict)], capsys)
    assert f"Verdict: {verdict}" in summary
    assert "Blocking signals: 1" in summary
    if subdir == "engineering":
        assert status == 1
        assert "Owned skills blocked: 1" in summary
        assert f"::error::{skill} is {verdict}." in summary
    else:
        assert status == 0
        assert "Owned skills blocked: 0" in summary
        assert "::error::" not in summary


@pytest.mark.parametrize("root_exists", [True, False])
def test_catalog_without_any_skill_fails_the_real_gate(tmp_path, root_exists):
    result = run_gate(tmp_path if root_exists else tmp_path / "missing")
    assert result.returncode == 1
    assert "::error::" in result.stdout


def test_catalog_with_unscannable_directory_link_fails(tmp_path):
    skill = tmp_path / "engineering" / "sample"
    assets = skill / "assets"
    assets.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: sample\ndescription: A plain fixture skill\n---\n", encoding="utf-8")
    (skill / "reference").symlink_to(assets, target_is_directory=True)

    result = run_gate(tmp_path)
    assert result.returncode == 1
    assert "::error::" in result.stdout


@pytest.mark.parametrize("incomplete", ["missing-result", "unscannable-result"])
def test_incomplete_catalog_with_a_mirror_finding_fails(tmp_path, monkeypatch, capsys, incomplete):
    skills = [("mirrors-fixture/sample", "blocked_malicious")]
    if incomplete == "unscannable-result":
        skills.append(("mirrors-fixture/unreadable", "blocked_unscannable"))
    status, summary = run_report(monkeypatch, tmp_path, skills, capsys, count=2)
    assert status == 1
    assert "::error::" in summary


@pytest.mark.parametrize("scanner_failure", ["partial-json", "unexpected-exit"])
def test_a_failed_scanner_run_is_not_accepted(tmp_path, monkeypatch, capsys, scanner_failure):
    status, summary = run_report(
        monkeypatch,
        tmp_path,
        [("mirrors-fixture/sample", "blocked_malicious")],
        capsys,
        invalid_json=scanner_failure == "partial-json",
        scanner_status=2 if scanner_failure == "unexpected-exit" else 1,
    )
    assert status == 1
    assert "::error::" in summary


def test_current_catalog_passes():
    assert run_gate(ROOT / "skills").returncode == 0
