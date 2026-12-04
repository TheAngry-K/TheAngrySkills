#!/usr/bin/env python3
"""Build the reviewed Cursor skill mirror from a pinned, local source snapshot.

The committed source and per-skill overlays are the authority. Refresh compares a
new upstream checkout without accepting additions or changing published skills.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "sources" / "cursor-plugins" / "snapshot"
LEDGER = ROOT / "sources" / "cursor-plugins" / "manifest.json"
OVERLAYS = ROOT / "sources" / "cursor-plugins" / "overlays"
DEST = ROOT / "skills" / "mirrors-cursor"
STATE = ROOT / "sources" / "cursor-plugins" / "skills-state.json"
MARKETPLACE = ROOT / ".claude-plugin" / "marketplace.json"
MARKETPLACE_FAMILY = "mirrors-cursor"
SKILL_PATTERN = re.compile(r"^---\r?\n([\s\S]*?)\r?\n---\r?\n")
NAME_PATTERN = re.compile(r"^name:\s*[^\r\n]+$", re.MULTILINE)
MARKDOWN_LINK = re.compile(r"\]\(([^)]+)\)")


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def dump(value: object) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def load(path: Path) -> dict:
    return json.loads(path.read_text())


def files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file() and not p.is_symlink())


def safe_relative(value: str) -> Path:
    rel = Path(value)
    if rel.is_absolute() or ".." in rel.parts or not rel.parts:
        raise ValueError(f"unsafe path: {value}")
    return rel


def physical_skills(root: Path) -> set[str]:
    return {
        p.relative_to(root).as_posix()
        for p in root.rglob("SKILL.md")
        if "skills" in p.relative_to(root).parts and not p.is_symlink()
    }


def validate_manifest(manifest: dict) -> list[dict]:
    if manifest.get("schema_version") != 1:
        raise ValueError("unknown manifest schema")
    if not isinstance(manifest.get("upstream_commit"), str) or not re.fullmatch(
        r"[0-9a-f]{40}", manifest["upstream_commit"]
    ):
        raise ValueError("invalid default upstream commit")
    pstack_commit = manifest.get("pstack_upstream_commit")
    if pstack_commit is not None and (
        not isinstance(pstack_commit, str) or not re.fullmatch(r"[0-9a-f]{40}", pstack_commit)
    ):
        raise ValueError("invalid pstack upstream commit")
    entries = manifest.get("skills")
    if not isinstance(entries, list) or not entries:
        raise ValueError("empty skill ledger")
    paths = [e["path"] for e in entries]
    names = [e["published_name"] for e in entries]
    if len(set(paths)) != len(paths) or len(set(names)) != len(names):
        raise ValueError("duplicate source path or published name")
    for entry in entries:
        safe_relative(entry["path"])
        source_commit = entry.get("source_commit")
        if source_commit is not None and (
            not isinstance(source_commit, str) or not re.fullmatch(r"[0-9a-f]{40}", source_commit)
        ):
            raise ValueError(f"invalid per-skill source commit: {entry['published_name']}")
        if entry.get("excluded_from_mirror"):
            if entry["publish"] or not entry.get("exclusion_reason", "").strip():
                raise ValueError(f"excluded source cannot be published: {entry['published_name']}")
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", entry["published_name"]):
            raise ValueError(f"invalid published name: {entry['published_name']}")
        if not entry["path"].endswith("/SKILL.md"):
            raise ValueError(f"invalid skill path: {entry['path']}")
    return entries


def verify_snapshot(manifest: dict) -> None:
    entries = validate_manifest(manifest)
    symlinks = sorted(p.relative_to(SOURCE).as_posix() for p in SOURCE.rglob("*") if p.is_symlink())
    if symlinks:
        raise ValueError(f"snapshot contains untracked symlinks: {symlinks}")
    actual = physical_skills(SOURCE)
    expected = {e["path"] for e in entries}
    if actual != expected:
        raise ValueError(f"snapshot inventory drift: missing={sorted(expected-actual)}, new={sorted(actual-expected)}")
    for entry in entries:
        source_dir = SOURCE / Path(entry["path"]).parent
        actual_files = {
            p.relative_to(source_dir).as_posix(): sha(p)
            for p in files(source_dir)
        }
        if actual_files != entry["files"]:
            raise ValueError(f"snapshot file drift: {entry['path']}")
        license_path = entry.get("license_path")
        if license_path and sha(SOURCE / safe_relative(license_path)) != entry["license_sha256"]:
            raise ValueError(f"license drift: {license_path}")
    support = manifest.get("support_files")
    if not isinstance(support, dict):
        raise ValueError("missing plugin-level support ledger")
    skill_families = {entry["published_name"]: entry["family"] for entry in entries}
    expected_support = {}
    for path, record in support.items():
        rel = safe_relative(path)
        if len(rel.parts) < 3 or (rel.parts[1] not in {"agents", "hooks", "rules"} and not rel.as_posix().startswith("pstack/automations/benny/")):
            raise ValueError(f"invalid plugin-level support path: {path}")
        related = record.get("related_skills")
        if (not isinstance(related, list) or not related
                or any(skill_families.get(name) != rel.parts[0] for name in related)):
            raise ValueError(f"invalid plugin-level support relationship: {path}")
        expected_support[path] = record["sha256"]
    actual_support = {}
    for path in files(SOURCE):
        rel = path.relative_to(SOURCE)
        if len(rel.parts) >= 3 and (rel.parts[1] in {"agents", "hooks", "rules"} or rel.as_posix().startswith("pstack/automations/benny/")):
            actual_support[rel.as_posix()] = sha(path)
    if actual_support != expected_support:
        raise ValueError("plugin-level support inventory or hash drift")
    documents = manifest.get("documentation_files", {})
    for relative, record in documents.items():
        path = safe_relative(relative)
        if relative != "pstack/README.md" and not relative.startswith("pstack/docs/"):
            raise ValueError(f"invalid upstream documentation path: {relative}")
        source = SOURCE / path
        if not source.is_file() or source.is_symlink() or sha(source) != record["sha256"]:
            raise ValueError(f"upstream documentation drift: {relative}")
    observed_documents = {p.relative_to(SOURCE).as_posix() for p in files(SOURCE / "pstack/docs")}
    if (SOURCE / "pstack/README.md").is_file() and not (SOURCE / "pstack/README.md").is_symlink():
        observed_documents.add("pstack/README.md")
    if observed_documents != set(documents):
        raise ValueError("upstream documentation inventory drift")
    native_support = manifest.get("native_support_files", {})
    if not isinstance(native_support, dict):
        raise ValueError("invalid native support ledger")
    for path, record in native_support.items():
        rel = safe_relative(path)
        if rel.parts[0] != "scripts" or len(rel.parts) != 2:
            raise ValueError(f"invalid native support path: {path}")
        source = ROOT / rel
        if not source.is_file() or source.is_symlink() or sha(source) != record.get("sha256"):
            raise ValueError(f"native support file drift: {path}")
        related = record.get("related_skills")
        if (not isinstance(related, list) or not related
                or any(name not in skill_families for name in related)):
            raise ValueError(f"invalid native support relationship: {path}")


def replace_exact(text: str, before: str, after: str, owner: str) -> str:
    count = text.count(before)
    if count != 1:
        raise ValueError(f"overlay anchor count {count}, expected 1: {owner}: {before[:80]!r}")
    return text.replace(before, after, 1)


def normalize_description(frontmatter: str) -> str:
    """Keep upstream trigger wording while making common YAML forms parser-safe."""

    lines = frontmatter.splitlines()
    result = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.startswith("description: >") or line.startswith("description: |"):
            parts = []
            index += 1
            while index < len(lines) and (lines[index].startswith("  ") or not lines[index]):
                parts.append(lines[index].strip())
                index += 1
            result.append("description: " + json.dumps(" ".join(part for part in parts if part), ensure_ascii=False))
            continue
        if line.startswith("description: ") and ": " in line[len("description: "):]:
            value = line[len("description: "):]
            if not value.startswith(("'", '"')):
                line = "description: " + json.dumps(value, ensure_ascii=False)
        result.append(line)
        index += 1
    return "\n".join(result)


def codex_invocation_policy(frontmatter: str, target: Path) -> str:
    """Translate Cursor's explicit-only flag to Codex skill metadata."""

    flag = re.compile(r"^disable-model-invocation:[ \t]*true[ \t]*$", re.MULTILINE)
    matches = flag.findall(frontmatter)
    if not matches:
        return frontmatter
    if len(matches) != 1:
        raise ValueError(f"duplicate explicit-only flag: {target}")
    policy = target / "agents" / "openai.yaml"
    if policy.exists():
        raise ValueError(f"explicit-only policy collision: {policy}")
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_text("policy:\n  allow_implicit_invocation: false\n")
    return re.sub(r"\n^disable-model-invocation:[ \t]*true[ \t]*$", "", frontmatter,
                  count=1, flags=re.MULTILINE)


def rewrite_sibling_links(source_file: Path, output_file: Path, text: str,
                          source_to_entry: dict[Path, dict], staging: Path,
                          commit: str, default_commit: str) -> str:
    def replace(match: re.Match[str]) -> str:
        value = match.group(1)
        if ":" in value or value.startswith("/"):
            return match.group(0)
        path_value, sep, fragment = value.partition("#")
        source_target = (source_file.parent / path_value).resolve()
        sibling = source_to_entry.get(source_target)
        if not sibling:
            return match.group(0)
        if sibling["publish"]:
            output_target = staging / sibling["published_name"] / "SKILL.md"
            link = os.path.relpath(output_target, output_file.parent).replace(os.sep, "/")
        else:
            sibling_commit = sibling.get("source_commit", default_commit)
            link = f"https://github.com/cursor/plugins/blob/{sibling_commit}/{sibling['path']}"
        return f"]({link}{sep}{fragment})"

    return MARKDOWN_LINK.sub(replace, text)


def render_skill(entry: dict, staging: Path, default_commit: str,
                 source_to_entry: dict[Path, dict]) -> dict[str, str]:
    commit = entry.get("source_commit", default_commit)
    name = entry["published_name"]
    source_dir = SOURCE / Path(entry["path"]).parent
    target = staging / name
    overlay_path = OVERLAYS / f"{name}.json"
    overlay = load(overlay_path)
    if overlay.get("source_path") != entry["path"] or overlay.get("source_sha256") != entry["files"]["SKILL.md"]:
        raise ValueError(f"overlay source mismatch: {name}")
    retained = overlay.get("retained_source_files")
    if retained is None:
        shutil.copytree(source_dir, target)
    else:
        if (not isinstance(retained, list) or not retained
                or any(not isinstance(path, str) for path in retained)):
            raise ValueError(f"invalid retained source files: {name}")
        retained_paths = [safe_relative(path) for path in retained]
        retained_names = [path.as_posix() for path in retained_paths]
        if len(set(retained_names)) != len(retained_names) or "SKILL.md" not in retained_names:
            raise ValueError(f"retained source files must uniquely include SKILL.md: {name}")
        if any(path not in entry["files"] for path in retained_names):
            raise ValueError(f"retained source file is not inventoried: {name}")
        target.mkdir()
        for relative in retained_paths:
            source_file = source_dir / relative
            if not source_file.is_file() or source_file.is_symlink():
                raise ValueError(f"retained source file is unsafe: {name}/{relative}")
            output = target / relative
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_file, output)
    skill_file = target / "SKILL.md"
    text = skill_file.read_text()
    match = SKILL_PATTERN.match(text)
    if not match:
        raise ValueError(f"missing frontmatter: {entry['path']}")
    frontmatter = match.group(1)
    if len(NAME_PATTERN.findall(frontmatter)) != 1:
        raise ValueError(f"name count invalid: {entry['path']}")
    original_name = NAME_PATTERN.search(frontmatter).group(0)
    frontmatter = replace_exact(frontmatter, original_name, f"name: {name}", name)
    text = text[:match.start(1)] + frontmatter + text[match.end(1):]
    skill_file.write_text(text)
    for op in overlay.get("replacements", []):
        relative = safe_relative(op["file"])
        target_file = target / relative
        if not target_file.is_file() or relative.as_posix() not in entry["files"]:
            raise ValueError(f"overlay target is not a source skill file: {name}/{relative}")
        contents = target_file.read_text()
        contents = replace_exact(contents, op["before"], op["after"], f"{name}/{relative}")
        target_file.write_text(contents)
    support_manifest = load(LEDGER)
    support_ledger = {**support_manifest.get("support_files", {}),
                      **support_manifest.get("documentation_files", {})}
    for bundle in overlay.get("bundled_support_files", []):
        source_rel = safe_relative(bundle["source_path"])
        output_rel = safe_relative(bundle["target_path"])
        record = support_ledger.get(source_rel.as_posix())
        if not record or name not in record["related_skills"]:
            raise ValueError(f"unreviewed plugin-level support dependency: {name}/{source_rel}")
        output = target / output_rel
        if output.exists():
            raise ValueError(f"plugin-level support output collision: {name}/{output_rel}")
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SOURCE / source_rel, output)
        for op in bundle.get("replacements", []):
            output.write_text(replace_exact(
                output.read_text(), op["before"], op["after"],
                f"{name}/{output_rel}",
            ))
    native_ledger = load(LEDGER).get("native_support_files", {})
    for bundle in overlay.get("bundled_native_files", []):
        source_rel = safe_relative(bundle["source_path"])
        output_rel = safe_relative(bundle["target_path"])
        record = native_ledger.get(source_rel.as_posix())
        if not record or name not in record["related_skills"]:
            raise ValueError(f"unreviewed native support dependency: {name}/{source_rel}")
        output = target / output_rel
        if output.exists():
            raise ValueError(f"native support output collision: {name}/{output_rel}")
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / source_rel, output)
    text = skill_file.read_text()
    marker = SKILL_PATTERN.match(text)
    normalized = codex_invocation_policy(normalize_description(marker.group(1)), target)
    text = text[:marker.start(1)] + normalized + text[marker.end(1):]
    native_body = overlay.get("codex_native_body")
    if native_body is not None:
        if not isinstance(native_body, str) or not native_body.strip():
            raise ValueError(f"invalid Codex-native body: {name}")
        marker = SKILL_PATTERN.match(text)
        text = text[:marker.end()] + "\n" + native_body.strip() + "\n"
    elif overlay.get("codex_note"):
        marker = SKILL_PATTERN.match(text)
        text = text[:marker.end()] + "\n" + overlay["codex_note"].rstrip() + "\n" + text[marker.end():]
    skill_file.write_text(text)
    for output_file in files(target):
        if output_file.suffix.lower() not in {".md", ".mdx"}:
            continue
        source_file = source_dir / output_file.relative_to(target)
        if not source_file.is_file():
            continue
        original = output_file.read_text()
        rewritten = rewrite_sibling_links(
            source_file, output_file, original, source_to_entry, staging, commit, default_commit
        )
        if rewritten != original:
            output_file.write_text(rewritten)
    runtime_path = LEDGER.parent / "runtime-adapters" / "compatibility.json"
    if runtime_path.exists() and entry["publish"] and not entry.get("excluded_from_mirror"):
        spec = importlib.util.spec_from_file_location("cursor_runtime_contracts", ROOT / "scripts/cursor_runtime_contracts.py")
        runtime = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runtime)
        contracts = runtime.load_contracts(runtime_path, load(LEDGER)["skills"])
        runtime.render_runtime_package(target, entry, skill_file.read_text(), contracts)
    if entry.get("license_path"):
        shutil.copy2(SOURCE / entry["license_path"], target / "LICENSE.upstream")
    note = [
        "# Cursor skill mirror", "",
        f"Source: {manifest_repository()}",
        f"Commit: {commit}",
        f"Physical source path: {entry['path']}",
        f"Upstream family README: {manifest_repository().removesuffix('.git')}/blob/{commit}/{entry['family']}/README.md",
        f"Source SHA-256: {entry['files']['SKILL.md']}",
        f"Published name: {name}",
        f"Decision class: {entry['decision_classification']}",
        f"Availability: {entry['availability']}",
        f"License evidence: {entry.get('license_path') or 'not established at this path'}", "",
        "The raw source is in `sources/cursor-plugins/snapshot/`. This directory is",
        "generated from that source and its exact per-skill overlay. External",
        "products, connectors, credentials and automation runtimes remain external.",
        "The decision class does not establish runtime availability.", "",
    ]
    (target / "MIRROR.md").write_text("\n".join(note))
    detached = overlay.get("detached_pack_directory")
    if detached is not None:
        pack = target / safe_relative(detached)
        if not pack.is_dir() or pack.is_symlink():
            raise ValueError(f"missing detached pack directory: {name}/{detached}")
        for filename in ("LICENSE.upstream", "MIRROR.md"):
            source = target / filename
            destination = pack / filename
            if not source.is_file() or destination.exists():
                raise ValueError(f"detached pack notice missing or colliding: {name}/{filename}")
            shutil.copy2(source, destination)
    return {p.relative_to(target).as_posix(): sha(p) for p in files(target)}


def manifest_repository() -> str:
    return load(LEDGER)["upstream_repository"]


def compare_trees(expected: Path, actual: Path) -> list[str]:
    a = {p.relative_to(expected).as_posix(): sha(p) for p in files(expected)}
    b = {p.relative_to(actual).as_posix(): sha(p) for p in files(actual)} if actual.exists() else {}
    return [k for k in sorted(a.keys() | b.keys()) if a.get(k) != b.get(k)]


def render_marketplace(active: list[dict]) -> str:
    marketplace = load(MARKETPLACE)
    plugins = marketplace.get("plugins")
    if not isinstance(plugins, list):
        raise ValueError("invalid marketplace plugins list")
    matches = [index for index, plugin in enumerate(plugins)
               if plugin.get("name") == MARKETPLACE_FAMILY]
    if len(matches) > 1:
        raise ValueError("duplicate Cursor marketplace family")
    cursor_family = {
        "name": MARKETPLACE_FAMILY,
        "skills": [f"./skills/{MARKETPLACE_FAMILY}/{entry['published_name']}"
                   for entry in sorted(active, key=lambda item: item["published_name"])],
    }
    if matches:
        plugins[matches[0]] = cursor_family
    else:
        plugins.append(cursor_family)
    return json.dumps(marketplace, indent=2, ensure_ascii=False) + "\n"


def build(check: bool) -> None:
    manifest = load(LEDGER)
    verify_snapshot(manifest)
    entries = validate_manifest(manifest)
    active = [e for e in entries if e["publish"] and not e.get("excluded_from_mirror")]
    marketplace_text = render_marketplace(active)
    source_to_entry = {(SOURCE / e["path"]).resolve(): e for e in entries}
    previous = load(STATE) if STATE.exists() else None
    if not check and previous:
        recorded = previous.get("generated_files", {})
        actual = {p.relative_to(DEST).as_posix(): sha(p) for p in files(DEST)} if DEST.exists() else {}
        if actual != recorded:
            raise ValueError("published tree has local modifications; preserve and review them before rebuild")
    DEST.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".cursor-mirror-build-", dir=DEST.parent) as tmp:
        staged = Path(tmp) / "mirrors-cursor"
        staged.mkdir()
        for entry in active:
            render_skill(entry, staged, manifest["upstream_commit"], source_to_entry)
        changed = compare_trees(staged, DEST)
        generated = {p.relative_to(staged).as_posix(): sha(p) for p in files(staged)}
        source_commit_overrides = {
            entry["published_name"]: entry["source_commit"]
            for entry in entries
            if entry.get("source_commit") and entry["source_commit"] != manifest["upstream_commit"]
        }
        state = {
            "schema_version": 1,
            "upstream_commit": manifest["upstream_commit"],
            "source_commit_overrides": source_commit_overrides,
            "physical_skills": len(entries),
            "published_skills": len(active),
            "source_dormant_skills": sum(not e["declared_for_distribution"] for e in entries),
            "operator_excluded_skills": sum(bool(e.get("excluded_from_mirror")) for e in entries),
            "candidate_not_published": sum(e["declared_for_distribution"] and not e["publish"] and not e.get("excluded_from_mirror") for e in entries),
            "generated_files": generated,
        }
        if check:
            state_drift = not STATE.exists() or load(STATE) != state
            marketplace_drift = MARKETPLACE.read_text() != marketplace_text
            if changed or state_drift or marketplace_drift:
                raise ValueError(
                    f"generated mirror differs: {len(changed)} files, "
                    f"state={state_drift}, marketplace={marketplace_drift}"
                )
            print(f"mirror check passed: {len(entries)} physical, {len(active)} published, {len(generated)} output files")
            return
        backup = Path(tmp) / "prior-mirrors-cursor"
        state_file = Path(tmp) / "state.json"
        state_file.write_text(dump(state))
        marketplace_file = Path(tmp) / "marketplace.json"
        marketplace_file.write_text(marketplace_text)
        previous_state = STATE.read_bytes() if STATE.exists() else None
        previous_marketplace = MARKETPLACE.read_bytes()
        STATE.parent.mkdir(parents=True, exist_ok=True)
        moved_prior = False
        try:
            if DEST.exists():
                DEST.rename(backup)
                moved_prior = True
            staged.rename(DEST)
            state_file.replace(STATE)
            marketplace_file.replace(MARKETPLACE)
        except OSError:
            if DEST.exists():
                shutil.rmtree(DEST)
            if moved_prior:
                backup.rename(DEST)
            if previous_state is None:
                STATE.unlink(missing_ok=True)
            else:
                STATE.write_bytes(previous_state)
            MARKETPLACE.write_bytes(previous_marketplace)
            raise
        print(f"built {len(active)} skills, {len(generated)} files; changed={len(changed)}")


def preview_candidates(destination: Path) -> None:
    """Render every active skill, including held candidates, without indexing."""

    manifest = load(LEDGER)
    verify_snapshot(manifest)
    entries = validate_manifest(manifest)
    candidates = [e for e in entries if (e["declared_for_distribution"] or e["publish"]) and not e.get("excluded_from_mirror")]
    if destination.exists():
        raise ValueError(f"candidate preview destination already exists: {destination}")
    source_to_entry = {
        (SOURCE / e["path"]).resolve(): {**e, "publish": (e["declared_for_distribution"] or e["publish"]) and not e.get("excluded_from_mirror")}
        for e in entries
    }
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".cursor-candidate-preview-", dir=destination.parent) as tmp:
        staged = Path(tmp) / "candidates"
        staged.mkdir()
        for entry in candidates:
            render_skill(entry, staged, manifest["upstream_commit"], source_to_entry)
        staged.rename(destination)
    print(f"rendered {len(candidates)} active skills, including held candidates, at {destination}")


def refresh(upstream: Path) -> None:
    manifest = load(LEDGER)
    entries = validate_manifest(manifest)
    existing = {e["path"]: e for e in entries}
    current = physical_skills(upstream)
    pinned = set(existing)
    changed = []
    changed_licenses = []
    for path in sorted(pinned & current):
        item = existing[path]
        root = upstream / Path(path).parent
        hashes = {p.relative_to(root).as_posix(): sha(p) for p in files(root)}
        if hashes != item["files"]:
            changed.append(path)
    for license_path, expected_sha in sorted({
        (e["license_path"], e["license_sha256"]) for e in entries if e.get("license_path")
    }):
        live = upstream / license_path
        if not live.is_file() or sha(live) != expected_sha:
            changed_licenses.append(license_path)
    support = manifest.get("support_files", {})
    observed_support = set()
    for path in upstream.rglob("*"):
        if not (path.is_file() or path.is_symlink()):
            continue
        rel = path.relative_to(upstream)
        if len(rel.parts) >= 3 and rel.parts[0] != ".git" and (rel.parts[1] in {"agents", "hooks", "rules"}
                                  or rel.as_posix().startswith("pstack/automations/benny/")):
            observed_support.add(rel.as_posix())
    changed_support = observed_support ^ set(support)
    for path, record in support.items():
        live = upstream / safe_relative(path)
        if not live.is_file() or live.is_symlink() or sha(live) != record["sha256"]:
            changed_support.add(path)
    changed_support = sorted(changed_support)
    documents = manifest.get("documentation_files", {})
    observed_documents = {p.relative_to(upstream).as_posix()
                          for p in (upstream / "pstack/docs").rglob("*")
                          if p.is_file() and not p.is_symlink()}
    if (upstream / "pstack/README.md").is_file() and not (upstream / "pstack/README.md").is_symlink():
        observed_documents.add("pstack/README.md")
    changed_documents = set(observed_documents) ^ set(documents)
    for path, record in documents.items():
        live = upstream / safe_relative(path)
        if not live.is_file() or live.is_symlink() or sha(live) != record["sha256"]:
            changed_documents.add(path)
    changed_documents = sorted(changed_documents)
    head = subprocess.check_output(["git", "-C", str(upstream), "rev-parse", "HEAD"], text=True).strip()
    report = {"upstream_commit": head, "pinned_commit": manifest["upstream_commit"],
              "source_commit_overrides": {
                  entry["published_name"]: entry["source_commit"]
                  for entry in entries if entry.get("source_commit")
              },
              "new_skills": sorted(current-pinned), "removed_skills": sorted(pinned-current),
              "changed_skills": changed, "changed_licenses": changed_licenses,
              "changed_support_files": changed_support,
              "changed_documentation_files": changed_documents}
    print(dump(report), end="")
    if report["new_skills"] or report["removed_skills"] or changed or changed_licenses or changed_support or changed_documents:
        raise ValueError("upstream changes require explicit per-skill review and overlay rebase")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="verify committed build without writing")
    parser.add_argument("--compare-upstream", type=Path, help="report upstream changes; never import automatically")
    parser.add_argument("--preview-candidates", type=Path,
                        help="render held active skills for review without indexing them")
    args = parser.parse_args()
    if args.compare_upstream:
        refresh(args.compare_upstream.resolve())
    elif args.preview_candidates:
        preview_candidates(args.preview_candidates.resolve())
    else:
        build(args.check)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f"cursor mirror: {error}", file=sys.stderr)
        sys.exit(1)
