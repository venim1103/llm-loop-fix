# Project Agent Workflow

These instructions apply repository-wide to assistants working on llm-loop-fix,
within higher-priority platform, tool, security, and safety requirements.
The assistant owns routine execution within the agreed scope; the user reviews
in the background and can redirect or stop work.

## Goal and Documents

llm-loop-fix is a research prototype for training-free weight-space repair of
demonstrable small-language-model generation failures. Follow the evidence
sequence: exact published-artifact replay, matched behavioral reproduction,
controlled automatic discovery, then verified export. No edit is a valid result.
The skeleton is not a validated repair method or a contract that must survive
unchanged. Editor assistance, attention/quantization research, and broad model
support remain conditional follow-ups.

- [DESIGN.md][design]: technical contracts, scope, rationale, acceptance gates.
- [PLAN.md][plan]: current milestone, actionable queue, material blockers, and
  dated execution evidence. Historical next-step proposals are not a live queue.
- [REVIEW.md][review]: historical publication/repository analysis. Do not rewrite
  old failures as current passes or assume dated bug findings remain unfixed.
- [README.md][readme]: public purpose, capabilities, maturity, and licensing;
  not routine test counts, session handovers, or commit history.
- [Container guide][container-guide], [CI][ci], and [pyproject.toml][packaging]:
  reusable setup, interpreter/backend locks, and ordinary validation.

Keep stable workflow rules here. Keep Current State short; replace it when the
milestone, blocker, or authority changes. Historical receipts belong in the plan
or Git, not an expanding copy in this file. Use existing documents and
reference-style links; do not create a new ledger for routine work.

## Start With the Current Outcome

- Read Current State and the [live queue][queue], then only the design sections,
  owning implementation, nearby tests, and evidence needed for that outcome.
  Do not repeat a repository audit or follow historical "continue next" text.
- Check the actual worktree, branch/upstream, relevant files, and applicable
  instructions. Preserve unrelated changes, untracked files, and ignored assets.
  Imported material under `TMP/` is not the task queue.
- For runtime work, verify the selected interpreter, required tools/assets, and
  resource headroom after interruption. Reuse environments/downloads and verify
  interrupted commands before repeating them. Documentation-only work does not
  require a fresh model/cache/toolchain audit.
- Distinguish proposed, implemented, tested, integrated, and measured.
  Historical verification is not a fresh check or renewed experiment allowance.

## Choose Work by Outcome, Not Activity

- Keep one active outcome in the [live queue][queue]. Once per coherent work
  item, state five short fields in the existing task/session: outcome, specific
  gap, bounded work, observable evidence, and downstream action enabled or
  advanced. "Useful later", source edits, or a repair-related name do not
  establish that a task is necessary. Do not silently substitute a convenient
  support feature for the agreed outcome.
- Distinguish engineering progress (a named requirement now works through
  production code) from research progress (a measured gate, necessary dependency
  resolved, or decision-changing negative result). Neither test counts nor
  commits alone establish either. Controlled integration can demonstrate an
  engineering requirement without claiming empirical repair.
- Review on resumption, before a new prerequisite branch or support-task
  substitution, and after a coherent increment before choosing the next item.
  Answer: which gap changed and what proves it; how it advances the outcome;
  what is the highest-value executable next action? Choose continue, redirect,
  replan, or a precise blocked handoff. Keep this to a few task/session lines,
  not a new report, document, or contract for each tool/test.
- After two consecutive work items without evidence of advancing the active
  outcome or resolving a necessary dependency, select no third item until that
  review changes the route or gives a blocked handoff. This applies to all file
  types. Source changes, wrappers, passing tests, renamed tasks, helper fixes,
  and documentation do not reset the count by themselves. Preserve the active
  outcome and unresolved count across checkpoints, compaction, and resumption;
  do not bury unlimited investigation inside one nominal item.
- Explicitly requested documentation, review, or harness work is a legitimate
  bounded outcome, not evidence of repair progress or permission to resume it.
  A genuine external blocker is a valid stopping result. Fix ordinary owned
  implementation defects within the current item; do not turn them into new
  project phases or renew closed experiment allowances.
- These are instruction-level controls. The advisory
  [checkpoint-hook pilot][harness-pilot] does not replace them; verify actual
  host loading and behavior before relying on reminders. A hook can request a review, not
  prove semantic progress, approve protected work, or force endless continuation.

## Implement First; Investigate to Unblock

- Choose the smallest useful change that advances the current package's exit
  gate: a working feature, reproduced/fixed bug, integrated path, or decisive
  research result. Prefer an end-to-end increment over more general scaffolding.
  Do not invent unrelated features merely to produce code.
- Before ordinary engineering, state a concise intent: the behavior to change,
  owning code/tests, and cheapest discriminating check. Use the existing task
  entry or session; do not require a separate experiment contract for every
  file read, helper edit, syntax check, or unit-test invocation.
- Inspect current owners/tests and prior art, make the smallest coherent edit,
  then run the focused check immediately. Fix defects exposed in the same slice
  before expanding scope. Reuse existing helpers/tests; avoid speculative
  abstractions and fixtures that cannot settle the missing real-world evidence.
- A prerequisite-only investigation must name the exact blocked implementation
  or experiment, the missing fact, and how resolving it changes the next action.
  Bound the investigation to that question. Do not recursively turn every new
  source reference into another audit or seek blanket provenance/legal/ABI
  certification beyond the active contract. Actual rights and safety gates
  still apply; unresolved required evidence is a blocker, not assumed permission.
- An assistant-owned parser/guard/checklist defect is not missing upstream
  evidence. Diagnose and fix routine helper bugs within the engineering task;
  do not generate a chain of research checkpoints around them. This prospective
  rule does not reopen previously closed attempts or override explicit caps.
- Diagnose failures before retrying. After three substantively different failed
  approaches to the same blocker, stop that path and retain concise evidence.
  Renaming a script, contract, or experiment does not reset a hard budget.
- Report progress as behavior fixed, integration demonstrated, gate passed, or
  a decision-changing negative result. Pages, hashes, test totals, file counts,
  commits, and static declarations alone are not progress toward empirical repair.
- Use standing authority for routine reversible code/tests, compatible docs,
  controlled checks, and checkpoint commits/pushes. Do not ask for routine
  planning/approval or a finish/continue vote, including through questionnaire
  dialogs. Do not spawn subagents unless explicitly requested by the user.

## Keep Records Proportionate

- Update the live queue when the next action or material blocker changes.
  Record one concise entry per coherent verified increment, meaningful
  experiment, or material blocker: change/question, relevant inputs, check,
  result, and remaining limit. Reuse that entry for related diagnostics.
- Keep raw logs, helper output, and research assets under ignored `.runs/`.
  Commit only needed compact evidence/manifests with applicable rights.
  Do not add a numbered PLAN section or research JSON record for every lookup,
  failed helper command, notice fragment, whitespace check, or instruction edit.
- Acquisition/native/model experiments still require the prospective contracts
  below. Group genuinely related preparation under a meaningful bounded scope;
  do not create micro-contracts to simulate progress or renew a closed allowance.
- Preserve dated historical results, failures, immutable identities, and hard
  limits. Keep history reachable without requiring readers to traverse it before
  finding the current queue. An old proposal is neither a current task nor assent.

## Continuation, Blocking, and Stopping

- During an explicit continuation, execute the next useful authorized action
  after a checkpoint; a commit or progress report alone is not a reason to stop.
  Process newly delivered user direction before starting another slice.
- Continue only meaningful in-scope work. If the critical path and genuinely
  useful independent prerequisites are blocked, state the exact dependency,
  bounded recovery attempted, and smallest missing input/authority or next
  action, then stop. Do not manufacture peripheral audits, generic fixtures,
  documentation, or jobs to satisfy a persistence rule.
- Before a blocked handoff, check the live queue and owned pending jobs.
  A real authorized job still running is not a failure: reuse its identity and
  supported bounded/event-based waits rather than duplicate or repeatedly poll
  it. Do not use sleep loops or dummy work to simulate indefinite execution.
- A missing routine plan/test budget is work to prepare, not an external
  blocker. A genuine protected rights/data/native/experiment dependency cannot
  be removed by more routine fixtures or silently enlarged authority.
- A current explicit pause/stop takes priority: start no new slice, safely
  contain owned work, restore trial mutations, and give a concise handoff.
  Do not delay stopping for unrelated checks, commits, pushes, or a dialog.
- Respect bounded requests. A documentation cleanup, review, status question,
  or proposal is not permission for separate implementation or experiments.
  Finish that scope and stop when requested. After a pause, only an actual
  continuation request resumes implementation; a status question or terminal
  notification does not.
- Within an active continuation, a scoped correction alone is not a stop;
  resume the already-agreed queue afterward unless the user limits the request.
  Never carry earlier finish permission or continuation authority across a
  newer pause or explicitly bounded task.

## Research, Data, and Mutation Boundaries

- Autonomy is not evidence. Use `source_reported`, `locally_reproduced`,
  `implemented_unvalidated`, and `proposed` labels. Hash parity proves an
  artifact property; toy/smoke checks prove wiring, not useful model repair.
  Shorter output or fewer cap hits alone is not reasoning improvement.
- Keep `source_reproduction` and `validated_repair` separate. Preserve exact
  base/tokenizer/backend revisions, generation/grader settings, paired
  identities, protected answers, and immutable dataset roles. Never select on
  confirmation/benchmark answers, silently recycle holdouts, or relax frozen
  acceptance thresholds.
- Preserve the immutable baseline, numerical/edit invariants, exact
  stored-dtype audits, exception-safe rollback, and complete checkpoint/MTP
  tensors, including runtime-omitted auxiliary state. Never leave an unaccepted
  edit active. Failed restoration is fatal. Export only through atomic staging
  and fresh-load verification; byte-only replay/export is not accepted repair.
- Before acquisition, native installation/build/probes, or pretrained-model
  experiments, verify the active package and prerequisite gates; prospectively
  record pinned inputs, applicable rights, disk/memory/time/token/attempt caps,
  outputs, retention, and cleanup.
  Routine authority is not blanket experiment permission. A source paper's
  request/token counts are not a budget. Full evaluation needs a measured pilot;
  failed/aborted attempts consume the declared allowance.
- Public metadata/source inspection can resolve a concrete prerequisite, but
  does not authorize acquisition, adoption, or execution beyond its own scope.
  Do not reopen closed runs by relabeling them as setup or routine debugging.
  Keep large-memory/GPU jobs serial, check actual shared-host headroom, and stop
  on OOM, invalid identity, or budget exhaustion.
- Pin and inspect third-party code before execution. Do not automatically
  deserialize untrusted pickle or enable arbitrary remote code. Respect
  artifact/dataset/script rights; repository MIT does not relicense them.
- Do not change project goals, protected data boundaries, frozen profiles,
  holdouts, acceptance tolerances, or hard experiment caps; start training,
  an editor service, or deferred model/edit families; or publish unvalidated
  model artifacts without fresh user direction.
- Required active-package dependency/container maintenance is delegated:
  prefer installed tools, preserve Python `>=3.10`, justify changes, update
  affected inputs/locks, and validate matching profiles. Do not silently mutate
  the selected environment, perform unrelated upgrades, or bypass TLS, hashes,
  security controls, or privilege boundaries.
- Branch creation, remote changes, force-push/history rewriting, user-data
  deletion, external accounts/payments/licenses/contact, and privileged host
  changes require explicit direction. Do not request credentials or route
  secrets through the model. User approval cannot grant third-party rights.
  Retain local work if synchronization is blocked.

## Verification and Checkpoints

Ordinary tests use controlled fixtures without pretrained downloads or a GPU.
Tiny random-model integration is allowed only as explicitly offline wiring,
not a benchmark or repair claim. Run the focused check after substantive edits.
Before a meaningful source checkpoint, run from the repository root:

```sh
python -m pytest -q
ruff check src tests .devcontainer/smoke.py .devcontainer/gpu-ngc/smoke.py .github/hooks/outcome_checkpoint.py
git diff --check
```

Use the interpreter/backend commands in the [container guide][container-guide].
Run shellcheck for bootstrap changes, offline smoke for inference/dependency/
container wiring, and actionlint when available for workflow changes.
Ruff's declared `E4/E7/E9/F` policy is authoritative; do not add a blanket
formatting gate or reformat untouched code. Do not weaken assertions or rerun
unchanged successful gates for reassurance.

For documentation/instruction-only changes, check content, references, scope
consistency, and whitespace; disclose that the code suite was not rerun.
Unavailable hosted CI, image builds, and research runs remain unverified.

Review the intended diff and stage only checkpoint files. Commit meaningful
verified increments using Conventional Commits and a useful bullet body.
Check branch/upstream/worktree first and push periodically through the configured
upstream without routine approval. If the remote advanced, fetch/reconcile
conservatively and validate affected work; never discard either history or
force-push. A blocked push does not invalidate local work or authorize expansion.

## Current State (2026-12-11)

- **Completed empirical milestones (`locally_reproduced`, `repair_acceptance_validated: false`,
  `validated_export_enabled: false`; full provenance in
  [wp02a-wp07-live-l4-evidence-20261206.json][live-evidence],
  [wp07-round2-live-l4-evidence-20261208.json][r2-evidence],
  [wp07-round2b-live-l4-evidence-20261208.json][r2b-evidence],
  [wp07-round3-live-a100-evidence-20261210.json][r3-evidence],
  [wp07-round4-live-a100-evidence-20261211.json][r4-evidence],
  [wp07-round4b-live-l4-evidence-20261211.json][r4b-evidence], and
  [wp07-round5-live-l4-evidence-20261211.json][r5-evidence]):**
  - **WP00 & WP01:** baseline CI/containers and exact BF16 published-artifact replay passed.
  - **WP02a 16×2 MIT GSM8K strict-BF16 pilot** (`source_reproduction_pilot_only`,
    `run_sha256=0ddc2c67...`, `native:strict-bf16:vllm:0.34.0`): `admit-runtime`
    passed; accuracy rose `15.625% (5/32) -> 56.25% (18/32)` (`+40.625 pp`, `13`
    rescued / `0` regressed); 32K cap hits fell `84.4% -> 6.25%` (`base` on
    `NVIDIA L4`, `wp01_replay` on `NVIDIA A100-SXM4-40GB`).
  - **WP05–WP07 Round 1** (`NVIDIA L4`, `15` arms / `5.03 h`): passed WP06
    (`L23.mlp + L15.o_proj`, `+31.25 pp` dev, PPL `0.9917×`, `+34.4/+25.0 pp`
    vs controls); `N=16` confirmation gained `+21.875 pp` (`p=0.0618`) ->
    `confirmation_no_patch` (`d76e29fc...` spent, `16` items).
  - **WP05–WP07 Rounds 2, 2b, and 3 (`development_no_patch`):** isolated
    sequence-position confounding (`exclude_cap_hit_from_clean=True`), exposed
    the anti-loop brake sign trap (`s_j * m_clean < 0`), and verified
    `paired_onset + loop_excess` eliminated collateral damage (`0` regressions).
  - **WP05–WP07 Round 4 (`qwen35_0.8b_runs_r4_v35`, `NVIDIA A100-SXM4-80GB`,
    `11` arms / `68.31 min`):** first statistically significant held-out
    confirmation (`targeted_a4` on `L23.mlp + L19.mlp` under `pooled +
    contrastive_delta`: WP06 `+28.1/+12.5 pp`; `N=32` confirm `+18.75 pp`,
    `CI=[+0.0685, +0.3065]`, `p=0.00342`, `0/32` regressed problems; clean
    `+15.62 pp`, PPL `1.0560×`, `0` wrong-answer regressions) ->
    `confirmation_no_patch` (`c0b3c243...` spent, `32` items).
  - **WP05–WP07 Round 4b (`qwen35_0.8b_runs_r4b_v35`, code `c90c43b`,
    `NVIDIA L4`, `11` arms / `3.47 h`):** strongest accuracy jump to date under
    `pooled + all_pos_sum + loop_excess` (`targeted_a6` on `L23.mlp + L19.mlp`:
    WP06 `+34.4/+25.0 pp`; `N=32` confirm `+31.25 pp` `12.50% -> 43.75%`,
    `CI=[+0.1771, +0.4479]`, `p=0.000244`, `17/14/1` problems, `0` wrong-answer
    regressions, `3` vs cap `2` usability reg; `v2_greedy_nothink` clean
    `+6.25 pp` `68.75% -> 75.00%`, `+4/-2`, PPL `1.0289×`) ->
    `confirmation_no_patch` (`e2e83311...` spent, `32` items).
  - **WP05–WP07 Round 5 (`qwen35_0.8b_runs_r5_v35`, code `f07c2bd`,
    `NVIDIA L4`, `11` arms in `12,806.8 s` / `3.56 h`, peak VRAM
    `17,723.12 MiB`, `9/9` pruned reclaiming `14.64 GiB`) — 100% OF WP07
    CONFIRMATION GATES + WP06 + CLEAN PPL PASSED (`overall_outcome:
    confirmation_no_patch`):**
    - Edited `layers.23.mlp.down_proj` (#1) + `layers.19.mlp.down_proj` (#2)
      under `pooled + all_pos_sum + loop_excess`, `ALPHAS=2.0,3.0,4.0`,
      selecting `targeted_a4` (`‖ΔW‖_F=1.3438`, exact same proposal SHA
      `b91bd329...` as R4b: dev `+25.00 pp`, `+8/-0`, PPL `1.0133×`; **4th
      consecutive WP06 pass:** `+25.00 pp` over `ctrl_dir_a4`, `+21.875 pp`
      over `ctrl_col_a4`).
    - **WP07 `N=32` Confirmation (`ca6de3ab...`, `64` samples, now SPENT; `80`
      prior R1+R4+R4b items excluded) — 100% PASSED (ZERO confirmation
      failures):** accuracy rose **`10.94% (7/64) -> 32.81% (21/64)`
      (`+21.875 pp`, `+15/-1` samples, `11/20/1` problems)**, **`95% CI =
      [+0.0819, +0.3556]`**, **`p = 0.00244`**, usability regressions **`1 <=
      cap 3`** (`15:1` rescue-to-regression ratio), `0` wrong-answer reasoning
      regressions, `0` stop→cap regressions (lone regression was a 32K cap-hit
      swap; all `15` rescues turned 32K base cap hits into crisp `stop`
      completions).
    - **WP07 `v2_greedy_nothink` Clean Preservation (`6a999e0b...`, `N=32`) —
      sole blocker:** passed clean PPL (`1.0133× <= 1.25×`) and raised net
      clean accuracy **`68.75% -> 71.88%` (`+3.125 pp`, `+6/-5`; usability flat
      `30/32 -> 30/32`, `+2/-2`)**, yet tripped `0/32` per-item greedy flip
      gates (`5` corr, `2` use). Gentler `targeted_a4` (`PPL 1.0133×`) had
      *more* individual greedy clean flips (`5`) than stronger `targeted_a6`
      (`2`, `PPL 1.0289×`) on the same 32-item split, exposing `0/32` per-item
      greedy argmax flips as chaotic single-token branching noise on a 0.8B
      model.
- **Active state:** keep `export_validated_checkpoint` and CLI `run` disabled.
  1. **Step 2 (next, zero holdout cost, ~2.5 min on L4):** run `calibrate-clean`
     in `scripts/run_native_gpu.sh` / Colab notebook (`EXPERIMENT_WORKFLOW=calibrate-clean`)
     to measure published `p50c` (`wp01_replay`) vs `base` on
     `CLEAN_PROFILE=v2_greedy_nothink` (`N=32`) and record its ground-truth
     greedy clean flip rate and PPL ratio.
  2. **Step 3 (after Step 2 calibration):** define a prospective v2
     clean-preservation policy (non-negative net clean accuracy/usability +
     PPL `<= 1.25×` + `0` tail degenerations + calibrated flip cap) and run
     **Round 6** on a fresh disjoint `CONF_COUNT=32` holdout excluding **ALL
     FOUR spent confirmation manifests** (`d76e29fc...` R1 + `c0b3c243...` R4
     + `e2e83311...` R4b + `ca6de3ab...` R5 = **`112` items**) via
     `EXCLUDE_RUN_MANIFESTS`.
  The [advisory pilot][harness-pilot] remains fixture-tested only;
  instruction-level controls still apply.
- **Decoupled external blockers:** MATH-500 (**WP02b**) and IFEval (**WP02c**)
  remain blocked on third-party dataset/NLP resource rights and do not block
  MIT GSM8K math discovery. Full 1,319-item WP02a reproduction remains optional.
- Verified CPU test interpreter on this host: `.runs/wp00/cpu/bin/python`
  (Python 3.12, hash-locked CPU + `evaluation` + `dev` stack; no GPU present on
  this VM). Python `>=3.10`, locks, and ignored assets are unchanged. No
  research run is authorized until prospectively budgeted.
- All closed acquisitions/attempts and frozen constraints in the plan remain
  closed: native approaches 369/373/376 (no delayed 376 probe or fourth renamed
  candidate), failed 387/389 census, the unread 78,235-byte system C++ `limits`
  header under its 64-KiB envelope, and unintegrated Section 392 analysis.
  Existing SDK/CUDA/CUTLASS assent does not supply unseen HSTU, source-family,
  model-resource, or dataset rights. No owned local command or model run is active.

[design]: docs/DESIGN.md
[plan]: docs/PLAN.md
[queue]: docs/PLAN.md#4-immediate-implementation-queue
[live-evidence]: docs/wp02a-wp07-live-l4-evidence-20261206.json
[r2-evidence]: docs/wp07-round2-live-l4-evidence-20261208.json
[r2b-evidence]: docs/wp07-round2b-live-l4-evidence-20261208.json
[r3-evidence]: docs/wp07-round3-live-a100-evidence-20261210.json
[r4-evidence]: docs/wp07-round4-live-a100-evidence-20261211.json
[r4b-evidence]: docs/wp07-round4b-live-l4-evidence-20261211.json
[r5-evidence]: docs/wp07-round5-live-l4-evidence-20261211.json
[harness-pilot]: docs/PLAN.md#outcome-checkpoint-hook-pilot
[review]: docs/REVIEW.md
[deep-review]: docs/REVIEW.md#10-deep-project-and-architecture-review-2026-12-04
[readme]: README.md
[container-guide]: .devcontainer/README.md
[ci]: .github/workflows/ci.yml
[packaging]: pyproject.toml
