"""Behavioral guards for the pinned Cursor skill mirror build."""

import json
import importlib.util
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPO = Path(__file__).resolve().parent.parent
_SYNC_SPEC = importlib.util.spec_from_file_location(
    "sync_cursor_plugin_skills", REPO / "scripts/sync-cursor-plugin-skills.py"
)
_SYNC = importlib.util.module_from_spec(_SYNC_SPEC)
assert _SYNC_SPEC.loader is not None
_SYNC_SPEC.loader.exec_module(_SYNC)


def published_count(root: Path = REPO) -> int:
    manifest = json.loads((root / "sources/cursor-plugins/manifest.json").read_text())
    return sum(entry["publish"] for entry in manifest["skills"])


class CursorMirrorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="cursor-mirror-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for relative in (
            "scripts/sync-cursor-plugin-skills.py",
            "scripts/cursor_runtime_contracts.py",
            "scripts/cursor_native_hook_adapters.py",
            "scripts/cursor_canvas_adapters.py",
            "scripts/cursor_plugin_submission_audit.py",
            "scripts/cursor_plugin_scaffold_fixture.py",
            "scripts/cursor_plugin_scanner_adapters.py",
            "scripts/cursor_sdk_native_adapter.py",
            "scripts/cursor_orchestrate_adapters.py",
            "scripts/cursor_bot_ui_adapters.py",
            "scripts/cursor_worktree_audit.py",
            "sources/cursor-plugins",
            "skills/mirrors-cursor",
            "skills/core/model-capability-router/assets/agents",
            ".claude-plugin/marketplace.json",
        ):
            source = REPO / relative
            target = self.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if source.is_dir():
                shutil.copytree(source, target)
            else:
                shutil.copy2(source, target)

        manifest = json.loads((self.root / "sources/cursor-plugins/manifest.json").read_text())
        for relative in manifest.get("native_support_files", {}):
            source = REPO / relative
            target = self.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                shutil.copy2(source, target)

    def run_build(self, *args):
        return subprocess.run(
            [sys.executable, str(self.root / "scripts/sync-cursor-plugin-skills.py"), *args],
            cwd=self.root,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_committed_tree_is_reproducible(self):
        result = self.run_build("--check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"114 physical, {published_count()} published", result.stdout)

    def test_refreshed_baseline_pins_every_adapter_and_keeps_holds(self):
        manifest = json.loads((REPO / "sources/cursor-plugins/manifest.json").read_text())
        state = json.loads((REPO / "sources/cursor-plugins/skills-state.json").read_text())
        pin = "8ecfb19f844b67a4bc7af7f66c366d57bc7b6d2b"
        self.assertEqual(manifest["upstream_commit"], pin)
        pstack_pin = "e1cc03121a0e71129a4fb730d7c5528a0a3e43c8"
        self.assertEqual(manifest["pstack_upstream_commit"], pstack_pin)
        self.assertEqual(state["source_commit_overrides"], {
            entry["published_name"]: pstack_pin for entry in manifest["skills"]
            if entry["family"] == "pstack"
        })
        for entry in manifest["skills"]:
            name = entry["published_name"]
            source_pin = pstack_pin if entry["family"] == "pstack" else pin
            self.assertEqual(entry["source_commit"], source_pin)
            overlay = json.loads((REPO / "sources/cursor-plugins/overlays" / f"{name}.json").read_text())
            mirror_root = REPO / ("skills/mirrors-cursor" if entry["publish"] else "sources/cursor-plugins/adapted-held")
            mirror = (mirror_root / name / "MIRROR.md").read_text()
            self.assertEqual(overlay["source_sha256"], entry["files"]["SKILL.md"])
            self.assertIn(f"Commit: {source_pin}\n", mirror)
            self.assertIn(f"blob/{source_pin}/{entry['family']}/README.md", mirror)

    def test_held_sibling_links_use_the_siblings_reviewed_source_commit(self):
        baseline = "c1c0a32802223f4be824112dd83d33ad29a8b26c"
        reported = "e43c7ee26e0038c6c1fa8380dd34ce86ff94cb2a"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "upstream"
            source_file = root / "pstack/skills/publisher/SKILL.md"
            output_file = Path(temporary) / "staging/publisher/SKILL.md"
            held_path = root / "pstack/skills/held/SKILL.md"
            baseline_path = root / "pstack/skills/baseline/SKILL.md"
            source_to_entry = {
                held_path.resolve(): {
                    "path": "pstack/skills/held/SKILL.md",
                    "publish": False,
                    "source_commit": reported,
                },
                baseline_path.resolve(): {
                    "path": "pstack/skills/baseline/SKILL.md",
                    "publish": False,
                },
            }
            text = "[held](../held/SKILL.md) [baseline](../baseline/SKILL.md)"
            result = _SYNC.rewrite_sibling_links(
                source_file,
                output_file,
                text,
                source_to_entry,
                Path(temporary) / "staging",
                reported,
                baseline,
            )
            self.assertIn(f"blob/{reported}/pstack/skills/held/SKILL.md", result)
            self.assertIn(f"blob/{baseline}/pstack/skills/baseline/SKILL.md", result)

    def test_cursor_explicit_only_policy_is_native_and_complete(self):
        manifest = json.loads((REPO / "sources/cursor-plugins/manifest.json").read_text())
        for entry in manifest["skills"]:
            if not entry["publish"]:
                continue
            source = (REPO / "sources/cursor-plugins/snapshot" / entry["path"]).read_text()
            name = entry["published_name"]
            output = REPO / "skills/mirrors-cursor" / name
            explicit = bool(re.search(r"^disable-model-invocation:[ \t]*true[ \t]*$", source, re.MULTILINE))
            overlay = json.loads((REPO / "sources/cursor-plugins/overlays" / f"{name}.json").read_text())
            adapted_explicit = overlay.get("codex_contract", {}).get("invocation_policy") == "explicit_only"
            if adapted_explicit:
                self.assertTrue(
                    any("disable-model-invocation: true" in op["after"] for op in overlay.get("replacements", [])),
                    name,
                )
            policy = output / "agents/openai.yaml"
            codex_source = output / "references/runtime/original-codex.txt"
            native_text = codex_source.read_text() if codex_source.exists() else (output / "SKILL.md").read_text()
            frontmatter = re.match(r"\A---\n(.*?)\n---", native_text, re.DOTALL)
            self.assertIsNotNone(frontmatter, name)
            self.assertNotIn("disable-model-invocation:", frontmatter.group(1), name)
            if codex_source.exists() and (explicit or adapted_explicit):
                self.assertIn("disable-model-invocation: true", (output / "SKILL.md").read_text().split("---", 2)[1])
            if explicit or adapted_explicit:
                self.assertEqual(policy.read_text(), "policy:\n  allow_implicit_invocation: false\n", name)
            else:
                self.assertFalse(policy.exists(), name)

    def test_held_preview_preserves_explicit_only_policy(self):
        preview = self.root / "native-preview"
        result = self.run_build("--preview-candidates", str(preview))
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = json.loads((REPO / "sources/cursor-plugins/manifest.json").read_text())
        for entry in manifest["skills"]:
            if not entry["declared_for_distribution"] or entry["publish"] or entry.get("excluded_from_mirror"):
                continue
            source = (REPO / "sources/cursor-plugins/snapshot" / entry["path"]).read_text()
            if not re.search(r"^disable-model-invocation:[ \t]*true[ \t]*$", source, re.MULTILINE):
                continue
            output = preview / entry["published_name"]
            self.assertEqual(
                (output / "agents/openai.yaml").read_text(),
                "policy:\n  allow_implicit_invocation: false\n",
            )
            frontmatter = re.match(r"\A---\n(.*?)\n---", (output / "SKILL.md").read_text(), re.DOTALL)
            self.assertIsNotNone(frontmatter, entry["published_name"])
            self.assertNotIn("disable-model-invocation:", frontmatter.group(1))

    def test_operator_exclusion_is_not_rendered_or_promotable(self):
        manifest_path = self.root / "sources/cursor-plugins/manifest.json"
        manifest = json.loads(manifest_path.read_text())
        excluded_names = {
            "cursor-make-bot-ui", "cursor-add-dictation", "cursor-add-read-aloud",
            "cursor-add-voice", "cursor-debug-voice", "cursor-statechart",
        }
        excluded = [e for e in manifest["skills"] if e.get("excluded_from_mirror")]
        self.assertEqual({e["published_name"] for e in excluded}, excluded_names)
        for entry in excluded:
            self.assertFalse(entry["publish"])
            self.assertTrue((self.root / "sources/cursor-plugins/snapshot" / entry["path"]).is_file())
        state = json.loads((self.root / "sources/cursor-plugins/skills-state.json").read_text())
        self.assertEqual(state["candidate_not_published"], 0)
        self.assertEqual(state["operator_excluded_skills"], 6)
        preview = self.root / "native-preview"
        result = self.run_build("--preview-candidates", str(preview))
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in excluded_names:
            self.assertFalse((preview / name).exists())
            self.assertFalse((self.root / "skills/mirrors-cursor" / name).exists())
        excluded[0]["publish"] = True
        manifest_path.write_text(json.dumps(manifest))
        rejected = self.run_build("--check")
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("excluded source cannot be published", rejected.stderr)

    def test_benny_pack_is_portable_without_source_checkout(self):
        output = self.root / "skills/mirrors-cursor"
        for name in ("cursor-setup-benny", "cursor-triage-issue-reports",
                     "cursor-reproduce-and-fix-issues"):
            self.assertTrue((output / name / "SKILL.md").is_file(), name)
            self.assertEqual((output / name / "agents/openai.yaml").read_text(),
                             "policy:\n  allow_implicit_invocation: false\n")
        project = self.root / "independent-target/.agents/automations/benny"
        shutil.copytree(output / "cursor-setup-benny/references/benny", project)
        self.assertEqual((project / "LICENSE.upstream").read_bytes(),
                         (self.root / "sources/cursor-plugins/snapshot/pstack/LICENSE").read_bytes())
        provenance = (project / "MIRROR.md").read_text()
        self.assertIn("https://github.com/cursor/plugins.git", provenance)
        self.assertIn("Commit: e1cc03121a0e71129a4fb730d7c5528a0a3e43c8", provenance)
        # The installed pack, detached from the source checkout, owns its complete links.
        for file in project.rglob("*.md"):
            for target in re.findall(r"\]\(([^)]+)\)", file.read_text()):
                target = target.split("#", 1)[0]
                if target and ":" not in target:
                    self.assertTrue((file.parent / target).resolve().is_file(),
                                    f"{file.relative_to(project)}: {target}")
        for name in ("setup-benny", "triage-issue-reports", "reproduce-and-fix-issues"):
            self.assertTrue((project / "skills" / name / "instructions.md").is_file())
        self.assertTrue((project / "templates/configuration.example.yaml").is_file())
        self.assertTrue((project / "templates/triage-automation-prompt.md").is_file())
        self.assertTrue((project / "templates/reproduce-automation-prompt.md").is_file())

    def test_local_skill_edit_is_preserved_on_rebuild(self):
        skill = self.root / "skills/mirrors-cursor/cursor-cli-for-agents/SKILL.md"
        skill.write_text(skill.read_text() + "\nLocal operator change.\n")
        result = self.run_build()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("local modifications", result.stderr)
        self.assertIn("Local operator change.", skill.read_text())

    def test_source_edit_requires_explicit_review(self):
        skill = self.root / "sources/cursor-plugins/snapshot/cli-for-agent/skills/cli-for-agents/SKILL.md"
        skill.write_text(skill.read_text() + "\nChanged upstream.\n")
        result = self.run_build("--check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("snapshot file drift", result.stderr)

    def test_plugin_level_agent_is_pinned_and_transitively_mapped(self):
        manifest = json.loads((self.root / "sources/cursor-plugins/manifest.json").read_text())
        support = manifest["support_files"]
        self.assertEqual(len(support), 40)
        self.assertIn(
            "cursor-no-comments",
            support["pstack/agents/comment-sicko.md"]["related_skills"],
        )
        self.assertIn(
            "cursor-poteto-mode",
            support["pstack/agents/poteto-agent.md"]["related_skills"],
        )
        self.assertIn(
            "cursor-continual-learning",
            support["continual-learning/hooks/continual-learning-stop.ts"]["related_skills"],
        )

    def test_plugin_level_support_drift_is_rejected(self):
        agent = self.root / "sources/cursor-plugins/snapshot/pstack/agents/comment-sicko.md"
        agent.write_text(agent.read_text() + "\nChanged outside a skill directory.\n")
        result = self.run_build("--check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("plugin-level support inventory or hash drift", result.stderr)

    def test_compatibility_adapter_repairs_frontmatter_without_unsafe_upstream_roles(self):
        candidate = self.root / "skills/mirrors-cursor/cursor-check-agent-compatibility"
        skill = (candidate / "SKILL.md").read_text()
        self.assertIn('description: "Run the full repository compatibility pass:', skill)
        self.assertIn("local_codex_compatibility_score", skill)
        self.assertEqual(
            (candidate / "scripts/cursor_plugin_scanner_adapters.py").read_bytes(),
            (self.root / "scripts/cursor_plugin_scanner_adapters.py").read_bytes(),
        )
        self.assertEqual(
            (candidate / "scripts/cursor_plugin_submission_audit.py").read_bytes(),
            (self.root / "scripts/cursor_plugin_submission_audit.py").read_bytes(),
        )
        for name in ("compatibility-scan-review", "startup-review",
                     "validation-review", "docs-reliability-review"):
            self.assertFalse((candidate / "references" / f"{name}.md").exists())

    def test_submission_auditor_is_pinned_in_published_adapter(self):
        source = self.root / "scripts/cursor_plugin_submission_audit.py"
        bundled = self.root / "skills/mirrors-cursor/cursor-review-plugin-submission/scripts/cursor_plugin_submission_audit.py"
        self.assertEqual(bundled.read_bytes(), source.read_bytes())
        skill = bundled.parent.parent / "SKILL.md"
        self.assertIn("STRUCTURAL_PASS", skill.read_text())

    def test_scaffold_fixture_and_role_references_are_bounded(self):
        candidate = self.root / "skills/mirrors-cursor/cursor-create-plugin-scaffold"
        source = self.root / "scripts/cursor_plugin_scaffold_fixture.py"
        bundled = candidate / "scripts/cursor_plugin_scaffold_fixture.py"
        self.assertEqual(bundled.read_bytes(), source.read_bytes())
        role = (candidate / "references/plugin-architect.md").read_text()
        rule = (candidate / "references/plugin-quality-gates.md").read_text()
        self.assertNotIn("model: inherit", role)
        self.assertNotIn("readonly: true", role)
        self.assertNotIn("alwaysApply: true", rule)
        self.assertIn("explicit disposable project-local destination", role)
        self.assertIn("explicit disposable project-local destination", rule)
        self.assertNotIn("~/.cursor/plugins/local", (candidate / "SKILL.md").read_text())

    def test_native_collaboration_adaptations_do_not_bundle_obsolete_hook_runtime(self):
        preview = self.root / "skills/mirrors-cursor"
        for name in ("cursor-ralph-loop", "cursor-cancel-ralph", "cursor-advisor",
                     "cursor-continual-learning"):
            bundled = preview / name / "scripts/cursor_native_hook_adapters.py"
            self.assertFalse(bundled.exists(), name)
        ralph = (preview / "cursor-ralph-loop/SKILL.md").read_text()
        cancel = (preview / "cursor-cancel-ralph/SKILL.md").read_text()
        self.assertIn("native follow-up", ralph)
        self.assertIn("does not install or claim an automatic Stop hook", ralph)
        self.assertNotIn(".cursor/ralph/", ralph)
        self.assertNotIn("rm -rf", cancel)
        self.assertIn("previous status", cancel)
        advisor_role = (preview / "cursor-advisor/references/advisor-subagent.md").read_text()
        self.assertIn("authorized current-task transcript", advisor_role)
        self.assertNotIn("model: grok", advisor_role)
        self.assertNotIn("readonly: true", advisor_role)
        self.assertFalse((preview / "cursor-no-comments/scripts/cursor_native_hook_adapters.py").exists())

        for name in (
            "cursor-workflow-from-chats",
            "cursor-docs-canvas",
            "cursor-pr-review-canvas-pr-review-canvas",
        ):
            bundled = preview / name / "scripts/cursor_canvas_adapters.py"
            self.assertEqual(
                bundled.read_bytes(),
                (self.root / "scripts/cursor_canvas_adapters.py").read_bytes(),
            )
        self.assertFalse((preview / "cursor-no-comments/scripts/cursor_canvas_adapters.py").exists())

        adapter = self.root / "scripts/cursor_plugin_scanner_adapters.py"
        adapter.write_text(adapter.read_text() + "\nUnexpected local edit.\n")
        drift = self.run_build("--check")
        self.assertNotEqual(drift.returncode, 0)
        self.assertIn("native support file drift", drift.stderr)

    def test_technical_writing_requires_published_unslop(self):
        skill = (
            self.root / "skills/mirrors-cursor/cursor-technical-writing/SKILL.md"
        ).read_text()
        self.assertIn("Apply the **cursor-unslop** skill to every doc", skill)
        self.assertNotIn("propose a new offender", skill.lower())
        self.assertNotIn("optional unslop/style reference", skill)
        self.assertTrue(
            (self.root / "skills/mirrors-cursor/cursor-unslop/SKILL.md").is_file()
        )

    def test_typescript_references_published_principles_and_patterns(self):
        root = self.root / "skills/mirrors-cursor/cursor-typescript-best-practices"
        skill = (root / "SKILL.md").read_text()
        self.assertIn("cursor-principle-type-system-discipline", skill)
        self.assertIn("cursor-principle-boundary-discipline", skill)
        self.assertIn("references/patterns.md", skill)
        self.assertTrue((root / "references/patterns.md").is_file())
        for name in (
            "cursor-principle-type-system-discipline",
            "cursor-principle-boundary-discipline",
        ):
            self.assertTrue((self.root / "skills/mirrors-cursor" / name / "SKILL.md").is_file())

    def assert_native_agent_preview(self, preview):
        skill = (preview / "cursor-no-comments/SKILL.md").read_text()
        self.assertFalse(
            (preview / "cursor-no-comments/references/comment-sicko-agent.md").exists()
        )
        agent = (
            self.root
            / "skills/core/model-capability-router/assets/agents/comment-sicko.toml"
        ).read_text()
        self.assertIn("trace the named symbol", agent)
        self.assertNotIn("cursor-how", agent)
        self.assertNotIn("`Task`", skill)
        self.assertIn('agent_type: "comment-sicko"', skill)
        self.assertIn("collaboration.spawn_agent", skill)
        self.assertIn("Inspect its report and diff.", skill)

        poteto = (preview / "cursor-poteto-mode/SKILL.md").read_text()
        plan = (preview / "cursor-poteto-mode/playbooks/multi-phase-plan.md").read_text()
        self.assertIn("named native `poteto-agent`", poteto)
        self.assertIn("native asynchronous delegation", poteto)
        self.assertIn("The plan is the deliverable. Do not implement.", plan)
        self.assertIn("operator's explicit go", plan)
        self.assertIn("routed workflows such as `cursor-swarm` choose their own role", poteto)

    def assert_thermos_preview(self, preview):
        root = preview / "cursor-thermos"
        skill = (root / "SKILL.md").read_text()
        bug = (root / "references/bug-security-reviewer.md").read_text()
        quality = (root / "references/code-quality-reviewer.md").read_text()
        self.assertIn("bug/security role", skill)
        self.assertIn("code-quality role", skill)
        self.assertIn("cursor-thermo-nuclear-review", bug)
        self.assertIn("cursor-thermos-thermo-nuclear-code-quality-review", quality)
        self.assertIn("only added/modified code", bug)
        self.assertIn("code-judo / 1k-line / spaghetti rules", quality)

    def test_untracked_snapshot_symlink_is_rejected(self):
        skill_dir = self.root / "sources/cursor-plugins/snapshot/cli-for-agent/skills/cli-for-agents"
        (skill_dir / "external").symlink_to(self.root, target_is_directory=True)
        result = self.run_build("--check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("untracked symlinks", result.stderr)

    def test_missing_cursor_marketplace_entry_is_rejected(self):
        marketplace = self.root / ".claude-plugin/marketplace.json"
        data = json.loads(marketplace.read_text())
        data["plugins"] = [plugin for plugin in data["plugins"] if plugin["name"] != "mirrors-cursor"]
        marketplace.write_text(json.dumps(data, indent=2) + "\n")
        result = self.run_build("--check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("generated mirror differs", result.stderr)

    def test_marketplace_follows_reviewed_promotion_set(self):
        manifest = self.root / "sources/cursor-plugins/manifest.json"
        data = json.loads(manifest.read_text())
        entry = next(item for item in data["skills"] if item["published_name"] == "cursor-cli-for-agents")
        entry["publish"] = False
        manifest.write_text(json.dumps(data, indent=2) + "\n")
        result = self.run_build()
        self.assertEqual(result.returncode, 0, result.stderr)
        marketplace = json.loads((self.root / ".claude-plugin/marketplace.json").read_text())
        cursor_family = next(plugin for plugin in marketplace["plugins"] if plugin["name"] == "mirrors-cursor")
        self.assertEqual(len(cursor_family["skills"]), published_count() - 1)
        self.assertNotIn("./skills/mirrors-cursor/cursor-cli-for-agents", cursor_family["skills"])

    def test_published_relative_markdown_links_resolve(self):
        root = self.root / "skills/mirrors-cursor"
        links = 0
        for file in root.rglob("*.md"):
            for match in re.finditer(r"\]\(([^)]+)\)", file.read_text()):
                target = match.group(1).split("#", 1)[0]
                if not target or "://" in target or target.startswith(("/", "mailto:")):
                    continue
                links += 1
                self.assertTrue((file.parent / target).exists(), (file, target))
        self.assertGreater(links, 0)

    def test_published_frontmatter_parses_without_pyyaml(self):
        auditor = REPO / "skills/core/skill-catalog-curator/scripts/audit_skill_frontmatter.py"
        result = subprocess.run(
            [sys.executable, "-S", str(auditor),
             str(self.root / "skills/mirrors-cursor"), "--profile", "shared", "--json"],
            cwd=self.root,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        results = json.loads(result.stdout)["results"]
        self.assertEqual(len(results), published_count())
        for item in results:
            self.assertEqual(item["counts"]["error"], 0, item)

    def test_all_active_candidates_preview_without_publishing(self):
        marketplace = self.root / ".claude-plugin/marketplace.json"
        before = marketplace.read_bytes()
        preview = self.root / "candidate-preview"
        result = self.run_build("--preview-candidates", str(preview))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(list(preview.glob("*/SKILL.md"))), published_count())
        with self.subTest("native agent profiles"):
            self.assert_native_agent_preview(preview)
        with self.subTest("Thermos review lenses"):
            self.assert_thermos_preview(preview)
        self.assertTrue((preview / "cursor-setup-benny").exists())
        self.assertFalse((preview / "cursor-make-bot-ui").exists())
        self.assertEqual(marketplace.read_bytes(), before)
        self.assertEqual(self.run_build("--check").returncode, 0)
        auditor = REPO / "skills/core/skill-catalog-curator/scripts/audit_skill_frontmatter.py"
        audit = subprocess.run(
            [sys.executable, "-S", str(auditor), str(preview),
             "--profile", "shared", "--json"],
            text=True, capture_output=True, check=False,
        )
        self.assertEqual(audit.returncode, 0, audit.stderr)
        results = json.loads(audit.stdout)["results"]
        self.assertEqual(len(results), published_count())
        self.assertTrue(all(item["counts"]["error"] == 0 for item in results))
        missing = []
        for file in preview.rglob("*.md"):
            for match in re.finditer(r"\]\(([^)]+)\)", file.read_text()):
                target = match.group(1).split("#", 1)[0]
                if not target or ":" in target or target.startswith("/"):
                    continue
                if target == "url" and file.name == "synthesizer-prompt.md":
                    continue  # Upstream prompt placeholder, not a file link.
                if not (file.parent / target).exists():
                    missing.append((str(file.relative_to(preview)), target))
        self.assertEqual(missing, [])
        repeated = self.run_build("--preview-candidates", str(preview))
        self.assertNotEqual(repeated.returncode, 0)
        self.assertIn("already exists", repeated.stderr)

    def test_published_skills_do_not_reference_repo_only_proof_harness(self):
        root = self.root / "skills/mirrors-cursor"
        for skill in root.glob("*/SKILL.md"):
            self.assertNotIn("scripts/cursor_functional_adapters.py", skill.read_text(), skill)

    def test_codex_native_bodies_replace_incompatible_upstream_workflows(self):
        names = {
            "cursor-advisor", "cursor-check-agent-compatibility",
            "cursor-continual-learning", "cursor-create-plugin-scaffold",
            "cursor-review-plugin-submission", "cursor-ralph-loop",
            "cursor-cancel-ralph", "cursor-cursor-sdk",
        }
        for name in names:
            overlay = json.loads(
                (self.root / "sources/cursor-plugins/overlays" / f"{name}.json").read_text()
            )
            rendered = (
                self.root / "skills/mirrors-cursor" / name / "SKILL.md"
            ).read_text()
            retained = self.root / "skills/mirrors-cursor" / name / "references/runtime/original-codex.txt"
            if retained.exists():
                original = retained.read_text()
                body = re.match(r"\A---\n[\s\S]*?\n---\n([\s\S]*)\Z", original)
                self.assertIsNotNone(body, name)
                self.assertTrue(rendered.endswith(body.group(1)), name)
                rendered = original
            match = re.match(r"\A---\n[\s\S]*?\n---\n([\s\S]*)\Z", rendered)
            self.assertIsNotNone(match, name)
            self.assertEqual(match.group(1).strip(), overlay["codex_native_body"].strip(), name)
        scaffold = (
            self.root / "skills/mirrors-cursor/cursor-create-plugin-scaffold/SKILL.md"
        ).read_text()
        self.assertNotIn("~/.cursor/plugins/local", scaffold)

        sdk = self.root / "skills/mirrors-cursor/cursor-cursor-sdk"
        self.assertEqual({p.name for p in (sdk / "references").iterdir()}, {"runtime"})
        self.assertTrue((sdk / "scripts/cursor_sdk_native_adapter.py").is_file())

    def test_retained_source_files_reject_uninventoried_paths(self):
        overlay_path = self.root / "sources/cursor-plugins/overlays/cursor-cursor-sdk.json"
        overlay = json.loads(overlay_path.read_text())
        overlay["retained_source_files"].append("references/not-in-source.md")
        overlay_path.write_text(json.dumps(overlay))
        result = self.run_build("--check")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("retained source file is not inventoried", result.stderr)

    def test_pack_support_only_upstream_drift_requires_review(self):
        upstream = self.root / "external-upstream"
        shutil.copytree(self.root / "sources/cursor-plugins/snapshot", upstream)
        subprocess.run(["git", "init", "-q", str(upstream)], check=True)
        subprocess.run(["git", "-C", str(upstream), "-c", "user.name=Test",
                        "-c", "user.email=test@example.invalid", "commit", "--allow-empty",
                        "-qm", "fixture"], check=True)
        unchanged = self.run_build("--compare-upstream", str(upstream))
        self.assertEqual(unchanged.returncode, 0, unchanged.stderr)
        cases = (
            ("pstack/automations/benny/templates/triage-automation-prompt.md", "changed_support_files"),
            ("pstack/docs/guide/02-poteto-mode.md", "changed_documentation_files"),
        )
        for relative, report_key in cases:
            template = upstream / relative
            original = template.read_bytes()
            for content in (original + b"\nChanged workflow instruction.\n", None):
                with self.subTest(path=relative, removed=content is None):
                    if content is None:
                        template.unlink()
                    else:
                        template.write_bytes(content)
                    result = self.run_build("--compare-upstream", str(upstream))
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                    report = json.loads(result.stdout)
                    self.assertEqual(report[report_key], [relative])
                    self.assertEqual(report["changed_skills"], [])
                    self.assertEqual(report["changed_licenses"], [])
            template.write_bytes(original)
            self.assertEqual((self.root / "sources/cursor-plugins/snapshot" / relative).read_bytes(), original)
        for relative, key in (
            ("pstack/docs/guide/new-topic.md", "changed_documentation_files"),
            ("pstack/automations/benny/templates/new-template.md", "changed_support_files"),
        ):
            with self.subTest(added=relative):
                new_file = upstream / relative
                new_file.write_text("New upstream workflow guidance")
                result = self.run_build("--compare-upstream", str(upstream))
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(json.loads(result.stdout)[key], [relative])
                self.assertFalse((self.root / "sources/cursor-plugins/snapshot" / relative).exists())
                new_file.unlink()

    def test_new_upstream_skill_is_reported_without_import(self):
        upstream = self.root / "sources/cursor-plugins/snapshot"
        subprocess.run(["git", "init", "-q", str(upstream)], check=True)
        subprocess.run(["git", "-C", str(upstream), "-c", "user.name=Test",
                        "-c", "user.email=test@example.invalid", "commit", "--allow-empty",
                        "-qm", "fixture"], check=True)
        candidate = upstream / "new-family/skills/new-skill/SKILL.md"
        candidate.parent.mkdir(parents=True)
        candidate.write_text("---\nname: new-skill\ndescription: Fixture\n---\n")
        result = self.run_build("--compare-upstream", str(upstream))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("new-family/skills/new-skill/SKILL.md", result.stdout)
        self.assertFalse((self.root / "skills/mirrors-cursor/cursor-new-skill").exists())


if __name__ == "__main__":
    unittest.main()


def test_quarantined_statechart_is_preserved_but_not_published():
    manifest = json.loads((REPO / "sources/cursor-plugins/manifest.json").read_text())
    entry = next(item for item in manifest["skills"] if item["published_name"] == "cursor-statechart")
    assert entry["excluded_from_mirror"] is True
    assert entry["publish"] is False
    assert "quarantine" in entry["exclusion_reason"]
    assert (REPO / "sources/cursor-plugins/adapted-held/cursor-statechart/SKILL.md").is_file()
    assert not (REPO / "skills/mirrors-cursor/cursor-statechart").exists()
    marketplace = json.loads((REPO / ".claude-plugin/marketplace.json").read_text())
    assert "./skills/mirrors-cursor/cursor-statechart" not in {
        skill for plugin in marketplace["plugins"] for skill in plugin.get("skills", [])
    }
