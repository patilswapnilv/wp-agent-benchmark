#!/usr/bin/env python3
"""Materialize condition-specific Harbor Choose tasks using Option 1 (in-image project context).

Leaves the upstream/fork wp-agent-benchmark repo untouched: reads its pre-built
`tasks/choose/<env>/<request_id>` folders and emits overlay task directories under `--out`:

    <out>/<condition>/<env>/<request_id>/

What changes per condition:
- A: byte-identical copy of the upstream task (verbatim prompt, unmodified Dockerfile & fixture.json).
- B: appends the Condition B WPAI overlay layer (skill + registry + AGENTS.md/CLAUDE.md/GEMINI.md in /app)
     BEFORE `touch /var/lib/wpab/started`, and records pre-installed `/app` files in `tests/fixture.json`
     so `detect.py` never mistakes pre-seeded context or `.agents/skills/` files for agent output.
- C: same as B, with `--condition C` (adds starter blueprints + built `wpai-cli.tgz` (`wpai` on PATH) +
     `@wp-playground/cli@3.1.68` on Node 24).
- D: appends `--condition D` (skill + registry installed silently in home + `.agents/skills/`, ZERO
     `AGENTS.md`/`CLAUDE.md`/`GEMINI.md` files in `/app`; verbatim prompt identical to A), and records
     `.agents/skills/...` in `tests/fixture.json` for detector neutrality.

Starts NO agents, runs NO Docker builds, reads NO secrets.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import conditions as cond_mod  # noqa: E402

STARTED_MARKER = "RUN touch /var/lib/wpab/started"


def _default_wpab_root() -> Path | None:
    candidate = HERE.parents[2]
    if (candidate / "tasks" / "choose").is_dir():
        return candidate
    return None


def _default_wpai_root() -> Path | None:
    env_val = os.environ.get("WPAI_ROOT")
    if env_val:
        return Path(env_val)
    candidate = HERE.parents[1]
    if (candidate / "skills" / "wp-platform-selection").is_dir():
        return candidate
    return None


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pack_wpai_cli_tarball(wpai_root: Path) -> tuple[Path, bool]:
    """Return `(tarball_path, owns_temp_parent)` for `wpai-cli` in Condition C.

    Uses a pre-packed `<wpai_root>/wpai-cli.tgz` if present; otherwise builds and runs `npm pack`
    on `<wpai_root>/packages/wpai-cli` into a temporary folder.
    """
    prepacked = wpai_root / "wpai-cli.tgz"
    if prepacked.is_file():
        return prepacked, False

    pkg_dir = wpai_root / "packages" / "wpai-cli"
    if not (pkg_dir / "package.json").is_file():
        raise FileNotFoundError(
            f"Expected packages/wpai-cli/package.json (or wpai-cli.tgz) under --wpai-root {wpai_root}"
        )
    if not (wpai_root / "node_modules").is_dir():
        subprocess.run(
            ["npm", "ci", "--no-audit", "--no-fund"],
            cwd=wpai_root,
            check=True,
            capture_output=True,
            text=True,
        )
    subprocess.run(["npm", "run", "build"], cwd=pkg_dir, check=True, capture_output=True, text=True)
    pack_dir = Path(tempfile.mkdtemp(prefix="wpai-harbor-pack-"))
    tar_name = (
        subprocess.run(
            ["npm", "pack", "--pack-destination", str(pack_dir)],
            cwd=pkg_dir,
            check=True,
            capture_output=True,
            text=True,
        )
        .stdout.strip()
        .splitlines()[-1]
    )
    return pack_dir / tar_name, True


def stage_wpai_bundle(
    dest_env_dir: Path,
    cond: dict,
    *,
    wpai_root: Path,
    wpai_tgz: Path | None = None,
) -> dict[str, str]:
    """Copy public, credential-free WPAI assets into `<task>/environment/wpai_bundle/`
    and return the map of `/app`-relative file paths -> sha256 that `setup-wpai-env.sh` will place in `/app`."""
    bundle = dest_env_dir / "wpai_bundle"
    if bundle.exists():
        shutil.rmtree(bundle)
    bundle.mkdir(parents=True)

    skill_src = wpai_root / "skills" / "wp-platform-selection"
    shutil.copytree(skill_src, bundle / "skills" / "wp-platform-selection")

    (bundle / "registry" / "schema").mkdir(parents=True)
    shutil.copy2(wpai_root / "registry" / "wp-capabilities.json", bundle / "registry" / "wp-capabilities.json")
    shutil.copy2(
        wpai_root / "registry" / "schema" / "wp-capabilities.schema.json",
        bundle / "registry" / "schema" / "wp-capabilities.schema.json",
    )

    if cond["overlay_condition"] == "C":
        shutil.copytree(wpai_root / "blueprints", bundle / "blueprints")
        if wpai_tgz is not None:
            shutil.copy2(wpai_tgz, bundle / "wpai-cli.tgz")

    shutil.copytree(HERE / "system-prompts", bundle / "system-prompts")
    shutil.copy2(HERE / "setup-wpai-env.sh", bundle / "setup-wpai-env.sh")

    # Compute exact sha256 entries for every file setup-wpai-env.sh places inside /app
    app_hashes: dict[str, str] = {}
    for f in sorted(skill_src.rglob("*")):
        if f.is_file():
            rel = Path(".agents/skills/wp-platform-selection") / f.relative_to(skill_src)
            app_hashes[rel.as_posix()] = sha256_file(f)

    prompt_bytes_path = HERE / cond["system_prompt"]
    prompt_hash = sha256_file(prompt_bytes_path)
    for cf in cond.get("context_files") or []:
        app_hashes[cf] = prompt_hash

    return app_hashes


def inject_overlay_dockerfile(dockerfile_text: str, overlay_cond: str) -> str:
    snippet = (
        f"\n# WPAI Condition {overlay_cond} overlay (Option 1: project context + skill discovery; zero secrets).\n"
        "COPY wpai_bundle/ /opt/wpai/\n"
        f"RUN chmod +x /opt/wpai/setup-wpai-env.sh \\\n"
        f"    && /opt/wpai/setup-wpai-env.sh --condition {overlay_cond} --wpai-home /opt/wpai --workdir /app\n"
    )
    if STARTED_MARKER in dockerfile_text:
        return dockerfile_text.replace(STARTED_MARKER, snippet.lstrip("\n") + STARTED_MARKER, 1)
    return dockerfile_text.rstrip() + "\n" + snippet


def build_tasks(
    wpab_root: Path,
    out_dir: Path,
    prompt_set: str = "heldout",
    cond_ids: list[str] | None = None,
    envs: list[str] | None = None,
    wpai_root: Path | None = None,
) -> dict:
    conds = cond_mod.load_spec()
    errs = cond_mod.validate(conds)
    if errs:
        raise ValueError("Condition spec invalid: " + "; ".join(errs))

    by_id = {c["id"]: c for c in conds}
    selected_conds = [by_id[cid] for cid in (cond_ids or ["A", "B", "C", "D"])]
    resolved_wpai = Path(wpai_root) if wpai_root is not None else _default_wpai_root()
    if any(c["id"] != "A" for c in selected_conds):
        if resolved_wpai is None or not (resolved_wpai / "skills" / "wp-platform-selection").is_dir():
            raise FileNotFoundError(
                "WPAI artifacts not found; pass --wpai-root /path/to/wp-agent-experience "
                "(or set WPAI_ROOT) when building Conditions B, C, or D."
            )

    prompts = cond_mod.load_prompts(prompt_set, wpai_root=resolved_wpai, wpab_root=wpab_root)
    prompt_ids = [p["id"] for p in prompts]

    choose_root = wpab_root / "tasks" / "choose"
    if not choose_root.is_dir():
        raise FileNotFoundError(f"Expected tasks/choose under {wpab_root}")

    available_envs = sorted(d.name for d in choose_root.iterdir() if d.is_dir())
    selected_envs = envs or available_envs

    wpai_tgz: Path | None = None
    owns_tgz_dir = False
    if any(c.get("overlay_condition") == "C" for c in selected_conds):
        assert resolved_wpai is not None
        wpai_tgz, owns_tgz_dir = pack_wpai_cli_tarball(resolved_wpai)

    built = 0
    try:
        for cond in selected_conds:
            cid = cond["id"]
            for env_name in selected_envs:
                for pid in prompt_ids:
                    src_task = choose_root / env_name / pid
                    if not src_task.is_dir():
                        raise FileNotFoundError(f"Missing upstream Harbor task: {src_task}")
                    dst_task = out_dir / cid / env_name / pid
                    if dst_task.exists():
                        shutil.rmtree(dst_task)
                    dst_task.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copytree(src_task, dst_task)

                    if cid != "A":
                        assert resolved_wpai is not None
                        added_hashes = stage_wpai_bundle(
                            dst_task / "environment",
                            cond,
                            wpai_root=resolved_wpai,
                            wpai_tgz=wpai_tgz,
                        )
                        df_path = dst_task / "environment" / "Dockerfile"
                        df_path.write_text(inject_overlay_dockerfile(df_path.read_text(), cond["overlay_condition"]))

                        fix_path = dst_task / "tests" / "fixture.json"
                        fixture_map = json.loads(fix_path.read_text()) if fix_path.is_file() else {}
                        fixture_map.update(added_hashes)
                        fix_path.write_text(json.dumps(dict(sorted(fixture_map.items())), indent=2) + "\n")

                    built += 1
    finally:
        if owns_tgz_dir and wpai_tgz is not None and wpai_tgz.parent.exists():
            shutil.rmtree(wpai_tgz.parent, ignore_errors=True)

    return {
        "prompt_set": prompt_set,
        "prompts": prompt_ids,
        "conditions": [c["id"] for c in selected_conds],
        "environments": selected_envs,
        "tasks_built": built,
        "out_dir": str(out_dir),
    }


def main(argv: list[str] | None = None) -> int:
    default_wpab = _default_wpab_root()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--wpab-root",
        type=Path,
        default=default_wpab,
        required=default_wpab is None,
        help="Path to wp-agent-benchmark checkout (defaults to enclosing repo when present)",
    )
    ap.add_argument(
        "--wpai-root",
        type=Path,
        default=_default_wpai_root(),
        help="Path to wp-agent-experience checkout (required for Conditions B, C, and D)",
    )
    ap.add_argument("--out", type=Path, required=True, help="Output directory for condition-wired Harbor tasks")
    ap.add_argument("--prompt-set", choices=list(cond_mod.PROMPT_SETS), default="heldout")
    ap.add_argument("--conditions", default="A,B,C,D", help="Comma-separated condition IDs (default: A,B,C,D)")
    ap.add_argument("--environments", default="", help="Comma-separated env IDs (default: all in tasks/choose)")
    args = ap.parse_args(argv)

    cond_ids = [x.strip() for x in args.conditions.split(",") if x.strip()]
    envs = [x.strip() for x in args.environments.split(",") if x.strip()] or None
    summary = build_tasks(
        args.wpab_root,
        args.out,
        args.prompt_set,
        cond_ids,
        envs,
        wpai_root=args.wpai_root,
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
