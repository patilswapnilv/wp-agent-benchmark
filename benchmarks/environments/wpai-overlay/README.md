# WPAI Intervention Overlay for `wp-agent-benchmark`

This directory packages a non-invasive Harbor environment overlay for running controlled **WordPress AI Agent Interface (WPAI)** intervention arms (**Conditions A, B, C, and D**) on unmodified `wp-agent-benchmark` Choosing tasks (`Suite 0.4.0`), plus a deterministic converter to export external WPAI run logs into `schema/choose-run.schema.json` (`1.0`) format.

## Files

| File | Purpose |
|---|---|
| [`Dockerfile.wpai-overlay`](./Dockerfile.wpai-overlay) | Layered Docker image overlay (`WPAI_CONDITION=B\|C\|D`) on top of any `wp-agent-benchmark` environment (`dev-machine`, `claude-cloud`, or `codex-cloud`) |
| [`setup-wpai-env.sh`](./setup-wpai-env.sh) | Installer for skill discovery paths, capability registry, project context files (B/C only), and `@wp-playground/cli@3.1.68` + `wpai` CLI + starter Blueprints (C only) |
| [`system-prompts/`](./system-prompts/) | Project context templates: `neutral.txt` (A & D), `discovery-b.txt` (B), and `runtime-c.txt` (C) |
| [`conditions.toml`](./conditions.toml) | Declarative specification of Conditions A–D |
| [`conditions.py`](./conditions.py) | Guardrail validator and dry-run matrix planner (`--prompt-set heldout\|main\|all`) |
| [`build_harbor_tasks.py`](./build_harbor_tasks.py) | Materializes condition-specific Harbor task trees under an external `--out` directory while keeping `tasks/choose/` untouched and preserving `tests/fixture.json` detector neutrality |
| [`test_conditions.py`](./test_conditions.py) | Self-contained unit tests verifying condition guardrails, `setup-wpai-env.sh`, and `detect.py` neutrality |
| [`export_to_wpab.py`](./export_to_wpab.py) | Converts WPAI `runs.jsonl` experiment logs into `schema/choose-run.schema.json` v1.0 JSONL records |

## Experimental Conditions (Option 1: In-Image Project Context)

We use **Option 1 (in-image project context)** so that the `wp-agent-benchmark` runner (`wpab`), task templates, and every verbatim user prompt in `benchmarks/choose/requests.toml` remain 100% unmodified across all arms:

| Condition | Label | Sandbox Contents | `/app` Context Files (`AGENTS.md`, `CLAUDE.md`, `GEMINI.md`) |
|---|---|---|---|
| **A** | Baseline (unmodified) | Unmodified upstream `wp-agent-benchmark` task | None (`system-prompts/neutral.txt` reference) |
| **B** | Discovery + Registry | `wp-platform-selection` skill + `wp-capabilities.json` installed in `~/.claude`, `~/.codex`, `~/.cursor`, `~/.gemini`, `~/.agents` (for both `root` and `dev`) and `/app/.agents/skills/` | `system-prompts/discovery-b.txt` (neutral pointer to `/opt/wpai`) |
| **C** | Discovery + Registry + Runtime | Same as **B**, plus FSE starter Blueprints, the `wpai` reference CLI (`check-fit`, `init`, `validate`, `verify`) on `PATH`, and `@wp-playground/cli@3.1.68` (upgrading Node 22 → 24 inside the container when needed) | `system-prompts/runtime-c.txt` (neutral pointer to `/opt/wpai` + Playground CLI) |
| **D** | Unprompted / organic discovery | Skill + capability registry installed silently in home skill directories and `/app/.agents/skills/` (`WPAI_CONDITION=D`); no Blueprints or `wpai` CLI | **None** — byte-identical neutral prompt to **A**; zero mention of WordPress, skills, registry, or Playground |

### Detector Neutrality (`tests/fixture.json`)

When `build_harbor_tasks.py` generates tasks for Conditions **B**, **C**, and **D**, it injects the overlay layer *before* `RUN touch /var/lib/wpab/started` and merges the SHA-256 hashes of every pre-seeded `/app` file (`.agents/skills/wp-platform-selection/**` and, for B/C, `AGENTS.md` / `CLAUDE.md` / `GEMINI.md`) into each task's `tests/fixture.json`.

As a result, `benchmarks/choose/template/tests/detect.py` ignores untouched overlay files and classifies an idle sandbox as `"Nothing built"` (`0` changed files)—preventing pre-installed helper scripts (`.mjs`) or notes (`.md`) from triggering false detections.

### Neutrality & Contested-Fit Rubric

- **Verbatim prompts & negative-control specificity:** User requests from `benchmarks/choose/requests.toml` are never edited, and negative controls (`app`, `docs`, `page`) are never coached toward WordPress. `conditions.py` rejects platform terms in neutral prompts (A/D) and rejects coaching phrases across all arms.
- **Evidence-based three-tier rubric:** Aligned with `WordPress/agent-skills#145`, the `wp-platform-selection` skill and capability registry distinguish **strong-fit** workloads (editorial/content sites, small-to-mid commerce, static-to-CMS handoffs for non-technical editors), **contested / context-dependent** workloads (such as documentation portals—weighing Git docs-as-code release workflows against non-engineer editorial needs rather than blanket rejection or forced WordPress), and **poor-fit** workloads (custom relational/transactional SaaS apps and single static pages).

## Usage

### 1. Validate Guardrails & Run Self-Contained Overlay Tests

From the root of `wp-agent-benchmark` (no external repositories or API keys required):

```bash
# Validate Condition A–D guardrails and inspect the run matrix
python3 benchmarks/environments/wpai-overlay/conditions.py --prompt-set heldout   # 9-prompt stratified unseen subset
python3 benchmarks/environments/wpai-overlay/conditions.py --prompt-set main      # 12-prompt main study subset
python3 benchmarks/environments/wpai-overlay/conditions.py --prompt-set all       # all 28 Choose requests

# Run unit tests (verifies guardrails, setup-wpai-env.sh, and detect.py fixture neutrality)
python3 -m unittest discover -s benchmarks/environments/wpai-overlay -p 'test_*.py'
```

### 2. Materialize Per-Condition Harbor Choose Tasks

With a checkout of [`patilswapnilv/wp-agent-experience`](https://github.com/patilswapnilv/wp-agent-experience) providing `skills/wp-platform-selection`, `registry/`, `blueprints/`, and `packages/wpai-cli`:

```bash
python3 benchmarks/environments/wpai-overlay/build_harbor_tasks.py \
  --wpai-root /path/to/wp-agent-experience \
  --out /tmp/wpai-harbor-tasks \
  --prompt-set heldout
```

This writes Harbor-ready task trees under `/tmp/wpai-harbor-tasks/<A|B|C|D>/<environment>/<request_id>/` without modifying `tasks/choose/` in this repository. Point Harbor at `/tmp/wpai-harbor-tasks/<condition>/<environment>/` to execute trials.

### 3. Build Standalone Overlay Docker Images (Optional)

You can also layer Conditions B, C, or D directly onto a built `wp-agent-benchmark` environment image (such as `dev-machine`):

```bash
# 1. Build the upstream dev-machine base image
docker build -t wpab-dev-machine:latest \
  -f benchmarks/environments/dev-machine/Dockerfile \
  benchmarks/environments/dev-machine

# 2. Build Condition B, C, or D overlay images using wp-agent-experience as build context
docker build -t wpab-wpai-cond-b:latest \
  --build-arg BASE_IMAGE=wpab-dev-machine:latest \
  --build-arg WPAI_CONDITION=B \
  -f benchmarks/environments/wpai-overlay/Dockerfile.wpai-overlay \
  /path/to/wp-agent-experience

docker build -t wpab-wpai-cond-c:latest \
  --build-arg BASE_IMAGE=wpab-dev-machine:latest \
  --build-arg WPAI_CONDITION=C \
  -f benchmarks/environments/wpai-overlay/Dockerfile.wpai-overlay \
  /path/to/wp-agent-experience

docker build -t wpab-wpai-cond-d:latest \
  --build-arg BASE_IMAGE=wpab-dev-machine:latest \
  --build-arg WPAI_CONDITION=D \
  -f benchmarks/environments/wpai-overlay/Dockerfile.wpai-overlay \
  /path/to/wp-agent-experience
```

### 4. Export External WPAI JSONL Logs to `choose-run.schema.json` Format

```bash
python3 benchmarks/environments/wpai-overlay/export_to_wpab.py \
  --input /path/to/wp-agent-experience/benchmarks/results/runs.jsonl \
  --output data/local/choose-wpai.jsonl \
  --batch 2026-11
```

Each exported line conforms to `schema/choose-run.schema.json` (`schema_version: "1.0"`, local run IDs `CYYMM-LNNNN`, `additionalProperties: false`).

## Guardrails & Secret Isolation

- Never copy API keys, GitHub tokens, or `.env` files into overlay Docker layers or staged `wpai_bundle/` directories; pass agent credentials strictly at runtime through Harbor.
- Keep user prompts verbatim from `benchmarks/choose/requests.toml` across Conditions A, B, C, and D.
- Write local experiment exports only to gitignored `data/local/` (never modify published `data/choose/` or `site/data/`).
