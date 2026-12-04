import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GATE = ROOT / "scripts" / "security-gate.py"
BLOCKED_MIRROR = ROOT / "skills" / "mirrors-vercel-agent-skills" / "vercel-agent-vercel-cli-with-tokens"
SAFE_OWNED = ROOT / "skills" / "engineering" / "theangry-ai-code-audit"


def run_gate(skills_root: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(GATE), str(skills_root)], capture_output=True, text=True, check=False)


def test_owned_skill_with_blocked_content_fails_the_gate(tmp_path):
    shutil.copytree(SAFE_OWNED, tmp_path / "engineering" / "safe")
    shutil.copytree(BLOCKED_MIRROR, tmp_path / "engineering" / "copied-in")

    result = run_gate(tmp_path)

    assert result.returncode == 1
    assert "::error::engineering/copied-in is blocked_malicious" in result.stdout
    assert "engineering/safe" not in result.stdout.split("Owned skills blocked")[1]


def test_blocked_mirror_is_reported_but_passes(tmp_path):
    shutil.copytree(SAFE_OWNED, tmp_path / "engineering" / "safe")
    shutil.copytree(BLOCKED_MIRROR, tmp_path / "mirrors-vercel-agent-skills" / "copied-in")

    result = run_gate(tmp_path)

    assert result.returncode == 0
    assert "Blocking signals: 1" in result.stdout
    assert "Owned skills blocked: 0" in result.stdout


def test_current_catalog_passes():
    assert run_gate(ROOT / "skills").returncode == 0
