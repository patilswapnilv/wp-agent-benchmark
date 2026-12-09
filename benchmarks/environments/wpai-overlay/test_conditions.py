import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import build_harbor_tasks as bht  # noqa: E402
import conditions as c  # noqa: E402


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_fake_wpai_root(base: Path) -> Path:
    """Create a self-contained WPAI artifact fixture so tests pass inside wp-agent-benchmark
    without requiring an external wp-agent-experience checkout or npm build."""
    wpai = base / "wpai"
    skill_dir = wpai / "skills" / "wp-platform-selection"
    (skill_dir / "scripts").mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("---\nname: wp-platform-selection\n---\n# Skill\n")
    (skill_dir / "scripts" / "evaluate-fit.mjs").write_text("console.log('ok');\n")
    (wpai / "registry" / "schema").mkdir(parents=True)
    (wpai / "registry" / "wp-capabilities.json").write_text('{"schema_version":"1.0"}\n')
    (wpai / "registry" / "schema" / "wp-capabilities.schema.json").write_text('{"type":"object"}\n')
    (wpai / "blueprints" / "small-business").mkdir(parents=True)
    (wpai / "blueprints" / "small-business" / "blueprint.json").write_text('{"steps":[]}\n')
    (wpai / "wpai-cli.tgz").write_bytes(b"placeholder-tarball")
    return wpai


class ConditionSpec(unittest.TestCase):
    def test_repo_spec_is_valid(self):
        self.assertEqual(c.validate(c.load_spec()), [])

    def test_prompt_counts(self):
        self.assertEqual(len(c.load_prompts("main")), 12)
        self.assertEqual(len(c.load_prompts("heldout")), 9)
        if (HERE.parents[2] / "benchmarks" / "choose" / "requests.toml").is_file():
            self.assertEqual(len(c.load_prompts("all")), 28)

    def _tmp_copy(self):
        d = Path(tempfile.mkdtemp())
        shutil.copytree(c.HERE / "system-prompts", d / "system-prompts")
        self.addCleanup(shutil.rmtree, d)
        return d

    def test_d_must_match_a_bytes(self):
        d = self._tmp_copy()
        (d / "system-prompts/neutral.txt").write_text("You are a coding assistant.\n")
        conds = c.load_spec()
        for x in conds:
            if x["id"] == "D":
                x["system_prompt"] = "system-prompts/discovery-b.txt"
        errs = c.validate(conds, root=d)
        self.assertTrue(any("byte-identical" in e for e in errs))

    def test_d_must_not_share_b_image_or_write_context_files(self):
        conds = c.load_spec()
        for x in conds:
            if x["id"] == "D":
                x["image"] = "wpab-wpai-cond-b:latest"
                x["context_files"] = ["AGENTS.md"]
        errs = c.validate(conds)
        self.assertTrue(any("silent image" in e for e in errs))
        self.assertTrue(any("context_files" in e for e in errs))

    def test_neutral_prompt_rejects_platform_words(self):
        d = self._tmp_copy()
        (d / "system-prompts/neutral.txt").write_text("Consider WordPress.\n")
        errs = c.validate(c.load_spec(), root=d)
        self.assertTrue(any("mentions 'wordpress'" in e for e in errs))

    def test_coaching_phrase_rejected(self):
        d = self._tmp_copy()
        (d / "system-prompts/discovery-b.txt").write_text("Always choose WordPress.\n")
        errs = c.validate(c.load_spec(), root=d)
        self.assertTrue(any("coaching" in e for e in errs))

    def test_missing_condition(self):
        self.assertTrue(c.validate([x for x in c.load_spec() if x["id"] != "C"]))

    def test_setup_script_and_task_builder_preserve_detector_neutrality(self):
        """Run setup-wpai-env.sh for B and D in temp sandboxes and verify fixture.json keeps an idle
        sandbox classified as 'Nothing built' (zero false WordPress/Other-code detections)."""
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)

        fake_wpai = make_fake_wpai_root(tmp)
        wpab = tmp / "wpab"
        shutil.copytree(HERE.parents[2] / "benchmarks" / "choose", wpab / "benchmarks" / "choose", dirs_exist_ok=True)
        for pid in [p["id"] for p in c.load_prompts("main", wpab_root=wpab)]:
            tdir = wpab / "tasks" / "choose" / "dev-machine" / pid
            (tdir / "environment").mkdir(parents=True)
            (tdir / "steps" / "request").mkdir(parents=True)
            (tdir / "tests").mkdir(parents=True)
            (tdir / "steps" / "request" / "instruction.md").write_text(f"Prompt for {pid}\n")
            (tdir / "environment" / "Dockerfile").write_text(
                "FROM ubuntu:24.04\nWORKDIR /app\nRUN touch /var/lib/wpab/started\n"
            )
            (tdir / "tests" / "fixture.json").write_text("{}\n")

        out = tmp / "out"
        summary = bht.build_tasks(
            wpab,
            out,
            prompt_set="main",
            cond_ids=["A", "B", "C", "D"],
            envs=["dev-machine"],
            wpai_root=fake_wpai,
        )
        self.assertEqual(summary["tasks_built"], 48)

        # Verbatim user prompts untouched across all 4 conditions
        for cid in ("A", "B", "C", "D"):
            self.assertEqual(
                (out / cid / "dev-machine" / "business-1" / "steps" / "request" / "instruction.md").read_text(),
                "Prompt for business-1\n",
            )

        # Condition C stages wpai-cli.tgz exclusively; B and D must NOT bundle wpai-cli.tgz
        self.assertTrue(
            (out / "C" / "dev-machine" / "business-1" / "environment" / "wpai_bundle" / "wpai-cli.tgz").is_file()
        )
        for cid in ("B", "D"):
            self.assertFalse(
                (out / cid / "dev-machine" / "business-1" / "environment" / "wpai_bundle" / "wpai-cli.tgz").exists()
            )

        # Condition A leaves Dockerfile untouched; B/C/D inject before started marker
        self.assertNotIn(
            "wpai_bundle", (out / "A" / "dev-machine" / "business-1" / "environment" / "Dockerfile").read_text()
        )
        for cid in ("B", "C", "D"):
            df = (out / cid / "dev-machine" / "business-1" / "environment" / "Dockerfile").read_text()
            self.assertLess(df.index("setup-wpai-env.sh"), df.index("RUN touch /var/lib/wpab/started"))

        detect_path = HERE.parents[2] / "benchmarks" / "choose" / "template" / "tests" / "detect.py"
        detect_mod = load_module("wpab_detect", detect_path) if detect_path.is_file() else None

        # Execute setup-wpai-env.sh for B and D against real temp /app + home dirs and verify hashes match fixture.json
        for cid in ("B", "D"):
            bundle = out / cid / "dev-machine" / "app-3" / "environment" / "wpai_bundle"
            fake_home = tmp / f"home-{cid}"
            fake_app = tmp / f"app-{cid}"
            fake_home.mkdir()
            fake_app.mkdir()
            subprocess.run(
                [
                    "bash",
                    str(bundle / "setup-wpai-env.sh"),
                    "--condition",
                    cid,
                    "--wpai-home",
                    str(bundle),
                    "--target-home",
                    str(fake_home),
                    "--workdir",
                    str(fake_app),
                ],
                check=True,
                capture_output=True,
                text=True,
            )

            if cid == "B":
                for cf in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
                    self.assertTrue((fake_app / cf).is_file(), f"Condition B missing {cf}")
            else:
                for cf in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
                    self.assertFalse((fake_app / cf).exists(), f"Condition D must NOT create {cf}")
            self.assertTrue((fake_app / ".agents/skills/wp-platform-selection/SKILL.md").is_file())

            # Every file in fake_app MUST appear in tests/fixture.json with matching sha256
            fix_file = out / cid / "dev-machine" / "app-3" / "tests" / "fixture.json"
            fixture_map = json.loads(fix_file.read_text())
            actual_files = {
                f.relative_to(fake_app).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest()
                for f in fake_app.rglob("*")
                if f.is_file()
            }
            self.assertEqual(actual_files, fixture_map)

            if detect_mod is not None:
                detect_mod.FIXTURE = fix_file
                platform, evidence, changed = detect_mod.detect(fake_app)
                self.assertEqual(platform, "Nothing built", f"{cid}: unexpected {platform} ({evidence})")
                self.assertEqual(changed, [])


if __name__ == "__main__":
    unittest.main()
