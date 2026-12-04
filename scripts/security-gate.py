#!/usr/bin/env python3
import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIRROR_PREFIX = "mirrors-"
BLOCKING_VERDICTS = {"blocked_malicious", "quarantine"}
REVIEW_VERDICTS = {"needs_human_review", "needs_llm_review"}
SCANNED_VERDICTS = BLOCKING_VERDICTS | REVIEW_VERDICTS | {"safe_docs_only", "safe_to_install"}


def scan(skills_root: Path) -> tuple[dict, list[tuple[str, str]]]:
    directories = [skills_root]
    while directories:
        for path in directories.pop().iterdir():
            mode = path.lstat().st_mode
            if stat.S_ISDIR(mode):
                directories.append(path)
            elif stat.S_ISLNK(mode) and stat.S_ISDIR(path.stat().st_mode):
                raise ValueError("unscannable directory link")

    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as output:
        result = subprocess.run(
            ["node", str(ROOT / "scripts" / "theangry-skills.mjs"), "security", "scan-root", str(skills_root), "--json"],
            stdout=output,
            check=False,
        )
        output.seek(0)
        report = json.load(output)

    root = report["root"]
    skills = report["skills"]
    if (
        report["schema_version"] != 1
        or report["report_type"] != "skill_root_scan"
        or Path(root["path"]) != skills_root
        or not isinstance(skills, list)
        or not skills
        or root["skill_count"] != len(skills)
    ):
        raise ValueError("unexpected catalog report")

    verdicts = {}
    for skill in skills:
        relative = Path(skill["path"]).resolve().relative_to(skills_root)
        verdict = skill["verdict"]
        if not relative.parts or relative in verdicts or verdict not in SCANNED_VERDICTS:
            raise ValueError("unexpected or unscannable skill result")
        verdicts[relative] = verdict

    blocking = sum(verdict in BLOCKING_VERDICTS for verdict in verdicts.values())
    review = sum(verdict in REVIEW_VERDICTS for verdict in verdicts.values())
    summary = report["summary"]
    if (
        report["verdict"] not in verdicts.values()
        or summary["blocking_skill_count"] != blocking
        or summary["review_skill_count"] != review
        or result.returncode != int(blocking > 0)
    ):
        raise ValueError("inconsistent catalog report")

    owned_blocked = sorted(
        (str(relative), verdict) for relative, verdict in verdicts.items()
        if verdict in BLOCKING_VERDICTS and not relative.parts[0].startswith(MIRROR_PREFIX)
    )
    return report, owned_blocked


def main() -> int:
    skills_root = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "skills").resolve()
    try:
        report, owned_blocked = scan(skills_root)
    except (KeyError, OSError, TypeError, ValueError):
        print("::error::Skill catalog scan is empty, incomplete, or unscannable. Check the skills root and run the security scan again.")
        return 1
    summary = report["summary"]
    lines = [
        "## Skill safety signals",
        "",
        f"- Verdict: {report['verdict']}",
        f"- Blocking signals: {summary['blocking_skill_count']}",
        f"- Review signals: {summary['review_skill_count']}",
        f"- Owned skills blocked: {len(owned_blocked)}",
        "",
        "Mirror families (`skills/mirrors-*`) are reported, not gated: they stay one-to-one with upstream.",
    ]
    print("\n".join(lines))
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    for skill, verdict in owned_blocked:
        print(
            f"::error::{skill} is {verdict}. Run `scripts/theangry-skills.mjs security scan-root skills` "
            "to see its findings, then remove the flagged instruction or script, or move the skill out of the owned catalog."
        )
    return 1 if owned_blocked else 0


if __name__ == "__main__":
    sys.exit(main())
