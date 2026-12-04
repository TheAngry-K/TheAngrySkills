#!/usr/bin/env python3
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIRROR_PREFIX = "mirrors-"


def scan(skills_root: Path) -> dict:
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as report:
        subprocess.run(
            ["node", str(ROOT / "scripts" / "theangry-skills.mjs"), "security", "scan-root", str(skills_root), "--json"],
            stdout=report,
            check=False,
        )
        report.seek(0)
        return json.load(report)


def is_mirror(skill_path: str, skills_root: Path) -> bool:
    relative = Path(skill_path).resolve().relative_to(skills_root.resolve())
    return relative.parts[0].startswith(MIRROR_PREFIX)


def main() -> int:
    skills_root = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "skills")
    report = scan(skills_root)
    summary = report.get("summary", {})
    owned_blocked = sorted(
        str(Path(skill["path"]).resolve().relative_to(skills_root.resolve()))
        for skill in report.get("skills", [])
        if skill.get("verdict") == "blocked_malicious" and not is_mirror(skill["path"], skills_root)
    )
    lines = [
        "## Skill safety signals",
        "",
        f"- Verdict: {report.get('verdict')}",
        f"- Blocking signals: {summary.get('blocking_skill_count', 0)}",
        f"- Review signals: {summary.get('review_skill_count', 0)}",
        f"- Owned skills blocked: {len(owned_blocked)}",
        "",
        "Mirror families (`skills/mirrors-*`) are reported, not gated: they stay one-to-one with upstream.",
    ]
    print("\n".join(lines))
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    for skill in owned_blocked:
        print(
            f"::error::{skill} is blocked_malicious. Run `scripts/theangry-skills.mjs security scan-root skills` "
            "to see its findings, then remove the flagged instruction or script, or move the skill out of the owned catalog."
        )
    return 1 if owned_blocked else 0


if __name__ == "__main__":
    sys.exit(main())
