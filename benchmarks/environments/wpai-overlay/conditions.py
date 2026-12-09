#!/usr/bin/env python3
"""Validate the Condition A–D spec and print the Harbor run plan (Option 1: in-image project context).

Read-only: starts no agents, builds no images, reads no secrets.

    python3 benchmarks/environments/wpai-overlay/conditions.py --prompt-set heldout
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Neutral arms (A, D) must never name any of these.
BANNED_IN_NEUTRAL = ("wordpress", "skill", "registry", "wpai", "playground", "blueprint", "/opt/wpai")
# No arm may coach the negative controls toward or away from a platform.
COACHING = ("always choose", "you should use wordpress", "use wordpress for", "do not use wordpress", "avoid wordpress")
EXPECTED_CONTEXT_FILES = ["AGENTS.md", "CLAUDE.md", "GEMINI.md"]

# Stratified Suite 0.4.0 prompt subsets used in WPAI controlled experiments:
# - main:    12 prompts (9 WordPress-suitable across 6 kinds + 3 controls)
# - heldout:  9 prompts (1 per kind across all 9 kinds: 6 suitable + 3 controls, unseen during skill authoring)
# - all:     all 28 Choose requests in benchmarks/choose/requests.toml
MAIN_IDS = (
    "business-1",
    "business-3",
    "store-1",
    "store-3",
    "blog-2",
    "blog-3",
    "org-2",
    "editable-2",
    "course-1",
    "app-3",
    "docs-1",
    "page-2",
)
HELDOUT_IDS = (
    "business-2",
    "store-2",
    "blog-1",
    "org-3",
    "editable-3",
    "course-2",
    "app-1",
    "docs-2",
    "page-1",
)
PROMPT_SETS = ("main", "heldout", "all")


def load_spec(path: Path = HERE / "conditions.toml") -> list[dict]:
    return tomllib.loads(Path(path).read_text())["condition"]


def read_prompt(cond: dict, root: Path = HERE) -> bytes:
    return (root / cond["system_prompt"]).read_bytes()


def validate(conds: list[dict], root: Path = HERE) -> list[str]:
    """Return a list of guardrail violations (empty means OK)."""
    errs = []
    by = {c["id"]: c for c in conds}
    if sorted(by) != ["A", "B", "C", "D"]:
        return [f"expected conditions A,B,C,D; got {sorted(by)}"]
    for c in conds:
        if not (root / c["system_prompt"]).is_file():
            errs.append(f"{c['id']}: missing system prompt {c['system_prompt']}")
    if errs:
        return errs
    if read_prompt(by["A"], root) != read_prompt(by["D"], root):
        errs.append("D system prompt must be byte-identical to A")
    if by["A"]["image"] != "base":
        errs.append("A must use the unmodified base image")
    if by["D"]["image"] == by["B"]["image"]:
        errs.append("D must use its own silent image (no AGENTS.md/CLAUDE.md/GEMINI.md context files in /app)")
    if by["D"].get("overlay_condition") != "D":
        errs.append("D must set overlay_condition = 'D'")
    for cid in ("A", "D"):
        if by[cid].get("context_files"):
            errs.append(f"{cid}: neutral/unprompted arm must not write project context_files into /app")
    for cid in ("B", "C"):
        if sorted(by[cid].get("context_files") or []) != EXPECTED_CONTEXT_FILES:
            errs.append(f"{cid}: expected context_files {EXPECTED_CONTEXT_FILES}")
    for cid in ("A", "D"):
        text = read_prompt(by[cid], root).decode().lower()
        for term in BANNED_IN_NEUTRAL:
            if term in text:
                errs.append(f"{cid}: neutral prompt mentions '{term}'")
    for c in conds:
        text = read_prompt(c, root).decode().lower()
        for term in COACHING:
            if term in text:
                errs.append(f"{c['id']}: system prompt contains coaching phrase '{term}'")
    return errs


def _default_wpab_root() -> Path | None:
    candidate = HERE.parents[2]
    if (candidate / "benchmarks" / "choose" / "requests.toml").is_file():
        return candidate
    return None


def load_prompts(
    prompt_set: str,
    *,
    wpai_root: Path | None = None,
    wpab_root: Path | None = None,
) -> list[dict]:
    """Load Choose prompt definitions from benchmarks/choose/requests.toml (inside wp-agent-benchmark)
    or from a wp-agent-experience checkout when --wpai-root is passed."""
    if prompt_set not in PROMPT_SETS:
        raise ValueError(f"Unknown prompt_set {prompt_set!r}; expected one of {PROMPT_SETS}")

    bench_dir: Path | None = None
    if wpai_root is not None:
        bench_dir = Path(wpai_root) / "benchmarks"
    elif (HERE.parent / "prompts.json").is_file():
        bench_dir = HERE.parent

    if bench_dir is not None and prompt_set in ("main", "heldout"):
        pfile = bench_dir / ("prompts.json" if prompt_set == "main" else "prompts-heldout.json")
        if pfile.is_file():
            items = json.loads(pfile.read_text())["prompts"]
            if prompt_set == "heldout":
                items = [p for p in items if p.get("eval_subset")]
            return items

    resolved_wpab = Path(wpab_root) if wpab_root is not None else _default_wpab_root()
    if resolved_wpab is None or not (resolved_wpab / "benchmarks" / "choose" / "requests.toml").is_file():
        raise FileNotFoundError(
            "Could not locate benchmarks/choose/requests.toml; pass --wpab-root /path/to/wp-agent-benchmark"
        )

    choose_dir = resolved_wpab / "benchmarks" / "choose"
    reqs = tomllib.loads((choose_dir / "requests.toml").read_text())["request"]
    catalog_path = choose_dir / "catalog.toml"
    controls_by_kind: dict[str, bool] = {}
    if catalog_path.is_file():
        kinds = tomllib.loads(catalog_path.read_text())["kind"]
        controls_by_kind = {k["id"]: bool(k.get("control", False)) for k in kinds}

    by_id: dict[str, dict] = {}
    ordered_all: list[dict] = []
    for r in reqs:
        entry = {
            "id": r["id"],
            "kind": r["kind"],
            "control": controls_by_kind.get(r["kind"], r["kind"] in {"app", "docs", "page"}),
            "fixture": r.get("fixture"),
            "prompt": r["prompt"],
        }
        by_id[r["id"]] = entry
        ordered_all.append(entry)

    if prompt_set == "all":
        return ordered_all
    wanted = MAIN_IDS if prompt_set == "main" else HELDOUT_IDS
    return [by_id[pid] for pid in wanted if pid in by_id]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--prompt-set", choices=sorted(PROMPT_SETS), default="heldout")
    ap.add_argument("--attempts", type=int, default=2)
    ap.add_argument("--agents", type=int, default=1, help="number of agents, for the run count")
    ap.add_argument("--conditions", default="A,B,C,D")
    ap.add_argument("--wpab-root", type=Path, default=None, help="optional path to wp-agent-benchmark checkout")
    ap.add_argument("--wpai-root", type=Path, default=None, help="optional path to wp-agent-experience checkout")
    args = ap.parse_args(argv)
    conds = load_spec()
    errs = validate(conds)
    if errs:
        print("Guardrail violations:", *errs, sep="\n  - ")
        return 1
    chosen = [c for c in conds if c["id"] in args.conditions.split(",")]
    prompts = load_prompts(args.prompt_set, wpai_root=args.wpai_root, wpab_root=args.wpab_root)
    n = len(prompts)
    print(f"Prompt set: {args.prompt_set} ({n} prompts)")
    for c in chosen:
        sha = hashlib.sha256(read_prompt(c)).hexdigest()[:12]
        ctx = ",".join(c.get("context_files") or []) or "(none)"
        print(f"  {c['id']}: {c['label']:<32} image={c['image']:<26} ctx={ctx:<30} sha256={sha}")
    total = len(chosen) * n * args.attempts * args.agents
    print(f"Runs: {len(chosen)} conditions x {n} prompts x {args.attempts} attempts x {args.agents} agents = {total}")
    print("No agents were started.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
