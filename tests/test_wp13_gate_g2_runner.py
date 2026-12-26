"""Offline unit and loopback E2E tests for scripts/run_wp13_gate_g2.sh."""

from __future__ import annotations

import ast
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import random
import re
import subprocess
import sys
import threading
from typing import Any

from llm_loop_fix.cvec_export import (
    CVEC_MANIFEST_FILENAME,
    validate_control_vector_export,
)
from llm_loop_fix.export import TRIAL_CHECKPOINT_SCHEMA, write_safetensors_pure
from llm_loop_fix.quant_eval import (
    QUANT_SURVIVAL_GATE_G2_SCHEMA,
    validate_quant_survival_gate_g2_report,
)
from llm_loop_fix.quant_patch import (
    GGML_NAME_TO_TYPE,
    GGUF_PATCH_RECEIPT_SCHEMA,
    GGUF_TYPE_STRING,
    GGUF_TYPE_UINT32,
    ggml_tensor_nbytes,
    quantize_ggml_2d,
    write_gguf_file,
)
from llm_loop_fix.records import (
    BatchLimits,
    DatasetManifest,
    EvaluationItem,
    EvaluationProfile,
    EvaluationRunIdentity,
    GenerationHealth,
    GenerationRecord,
    QualityObservation,
    SampleKey,
    ThinkingObservation,
)
from llm_loop_fix.selection import (
    CandidateSelectionSpec,
    ConfirmationPolicy,
    DevelopmentSelectionPolicy,
    evaluate_confirmation_gate,
    select_development_candidate,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "run_wp13_gate_g2.sh"
NOTEBOOK_PATH = REPO_ROOT / "notebooks" / "colab_l4_wp13_gate_g2.ipynb"


def _digest(obj: object) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _make_gaussian_matrix(rows: int, cols: int, *, seed: int = 1, std: float = 0.05) -> list[list[float]]:
    rng = random.Random(seed)
    return [[rng.gauss(0.0, std) for _ in range(cols)] for _ in range(rows)]


def _make_dense_unit_vector(rows: int, *, seed: int = 11) -> list[float]:
    rng = random.Random(seed)
    raw = [rng.uniform(0.6, 1.0) * (1.0 if i % 2 == 0 else -1.0) for i in range(rows)]
    norm = math.sqrt(sum(x * x for x in raw))
    vec = [x / norm for x in raw]
    assert max(abs(x) for x in vec) < 0.35
    return vec


def _apply_rank1_edit(mat: list[list[float]], u: list[float], cols: list[int], alpha: float) -> list[list[float]]:
    rows = len(mat)
    out = [list(r) for r in mat]
    for c in cols:
        proj = sum(u[r] * mat[r][c] for r in range(rows))
        scale = -alpha * proj
        for r in range(rows):
            out[r][c] = mat[r][c] + scale * u[r]
    return out


def _make_profile(
    *,
    backend: str,
    backend_version: str,
    dtype: str,
) -> EvaluationProfile:
    return EvaluationProfile(
        track="validated_repair",
        task="gsm8k",
        model_repo="Qwen/Qwen3.5-0.8B",
        model_revision="2fc06364715b967f1860aea9cf38778875588b17",
        tokenizer_repo="Qwen/Qwen3.5-0.8B",
        tokenizer_revision="2fc06364715b967f1860aea9cf38778875588b17",
        chat_template_sha256="273d8e0e683b885071fb17e08d71e5f2a5ddfb5309756181681de4f5a1822d80",
        backend=backend,
        backend_version=backend_version,
        dtype=dtype,
        grader="math-verify",
        grader_version="0.9.0",
        dependency_lock_sha256="a" * 64,
        eos_token_ids=(151645,),
        temperature=0.0,
        top_p=1.0,
        top_k=1,
        presence_penalty=0.0,
        max_new_tokens=64,
        max_model_len=256,
        samples_per_item=1,
    )


def _make_run_and_contexts(
    *,
    role: str,
    count: int,
    prefix: str,
    profile: EvaluationProfile,
    prompt_template: str,
) -> tuple[EvaluationRunIdentity, dict[str, tuple[tuple[int, ...], bool]]]:
    items = tuple(
        EvaluationItem(
            item_id=f"{prefix}-{idx:03d}",
            source="unit-test/synthetic-gsm8k",
            source_revision="1" * 40,
            role=role,  # type: ignore[arg-type]
            prompt=prompt_template.format(prefix=prefix, idx=idx, a=idx, b=idx + 1),
            reference_answer=str(2 * idx + 1),
            evaluator_id="math-verify",
        )
        for idx in range(count)
    )
    run = EvaluationRunIdentity(DatasetManifest(items), profile, "2" * 40)
    contexts = {
        item.item_id: ((100 + idx, 200 + idx, 300 + idx, 400 + idx), True)
        for idx, item in enumerate(items)
    }
    return run, contexts


def _make_graded_record(
    run: EvaluationRunIdentity,
    item: EvaluationItem,
    *,
    candidate_id: str,
    prompt_ids: tuple[int, ...],
    correct: bool,
) -> GenerationRecord:
    text = f"Step 1. </think> \\boxed{{{item.reference_answer if correct else '999999'}}}"
    thinking_obs = ThinkingObservation(
        required=run.profile.thinking,
        opening_from_prompt=True,
        open_delimiter_observed=False,
        close_delimiter_observed=True,
        closure_complete=True,
        malformed=False,
    )
    health = GenerationHealth(
        cap_hit=False,
        thinking=thinking_obs,
        repetition_detected=False,
        tail_degeneration_detected=False,
        observation_version="finish-thinking-v1",
    )
    quality = QualityObservation(
        extractor_id="math-boxed-v1",
        grader_id="math-verify:0.9.0",
        extracted_answer=item.reference_answer if correct else "999999",
        usability="usable",
        correctness=correct,
        grader_status="graded",
    )
    return GenerationRecord(
        experiment_id=run.sha256,
        candidate_id=candidate_id,
        profile_id=run.profile.sha256,
        key=SampleKey(item.item_id, 0, run.profile.sampling_seed),
        prompt_tokens=len(prompt_ids),
        generated_token_ids=(11, 22, 33, 151645),
        generated_text=text,
        finish_reason="stop",
        quality=quality,
        thinking_open_from_prompt=True,
        health=health,
        prompt_token_ids=prompt_ids,
        backend_request_id=f"{run.sha256[:12]}:{candidate_id}:{item.item_id}",
        backend_finish_reason="stop",
        backend_stop_reason=151645,
    )


def _build_confirmed_bf16_report(
    num_problems: int = 32,
    bf16_rescues: int = 8,
) -> tuple[dict[str, Any], EvaluationRunIdentity]:
    bf16_profile = _make_profile(backend="vllm", backend_version="0.20.1", dtype="bfloat16")
    dev_run, dev_ctx = _make_run_and_contexts(
        role="development",
        count=16,
        prefix="dev",
        profile=bf16_profile,
        prompt_template="Algebraic development drill #{idx}: evaluate {a} plus {b}.",
    )
    conf_run, conf_ctx = _make_run_and_contexts(
        role="confirmation",
        count=num_problems,
        prefix="bf16conf",
        profile=bf16_profile,
        prompt_template="Held-out BF16 orchard task {idx} ({prefix}): count {a} apples and {b} oranges.",
    )
    dev_base = [
        _make_graded_record(dev_run, item, candidate_id="bf16_base", prompt_ids=dev_ctx[item.item_id][0], correct=(idx >= 6))
        for idx, item in enumerate(dev_run.dataset.items)
    ]
    dev_cand = [
        _make_graded_record(dev_run, item, candidate_id="bf16_patch", prompt_ids=dev_ctx[item.item_id][0], correct=(idx >= 2))
        for idx, item in enumerate(dev_run.dataset.items)
    ]
    selection = select_development_candidate(
        dev_run,
        dev_base,
        baseline_candidate_id="bf16_base",
        candidates=[(CandidateSelectionSpec(candidate_id="bf16_patch", alpha=3.0, proposal_sha256="c" * 64), dev_cand)],
        policy=DevelopmentSelectionPolicy(min_net_accuracy_gain=0.05),
        expected_prompt_contexts=dev_ctx,
        limits=BatchLimits.for_run(dev_run),
    )
    assert selection.outcome == "selected"

    conf_base = [
        _make_graded_record(
            conf_run, item, candidate_id="bf16_base", prompt_ids=conf_ctx[item.item_id][0], correct=(idx >= bf16_rescues)
        )
        for idx, item in enumerate(conf_run.dataset.items)
    ]
    conf_cand = [
        _make_graded_record(conf_run, item, candidate_id="bf16_patch", prompt_ids=conf_ctx[item.item_id][0], correct=True)
        for item in conf_run.dataset.items
    ]
    report = evaluate_confirmation_gate(
        selection,
        development_run=dev_run,
        confirmation_run=conf_run,
        confirmation_baseline_records=conf_base,
        confirmation_candidate_records=conf_cand,
        policy=ConfirmationPolicy(
            min_problems=num_problems,
            require_clean_preservation=False,
            permutation_replicates=1024,
        ),
        confirmation_prompt_contexts=conf_ctx,
        limits=BatchLimits.for_run(conf_run),
    )
    assert report.outcome == "confirmed", report.failure_reasons
    return json.loads(report.to_json()), conf_run


def _install_math_verify_stub(stub_root: Path) -> None:
    """Install a minimal pinned math-verify==0.9.0 stub for pure-Python CI subprocess grading."""
    pkg = stub_root / "math_verify"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "errors.py").write_text(
        "class TimeoutException(Exception):\n    pass\n",
        encoding="utf-8",
    )
    (pkg / "__init__.py").write_text(
        "import re\n"
        "def parse(expr, parsing_timeout=5, raise_on_error=True):\n"
        "    m = re.search(r'\\\\boxed\\{([^}]*)\\}', str(expr))\n"
        "    val = m.group(1).strip() if m else str(expr).strip()\n"
        "    return [val] if val else []\n"
        "def verify(gold, pred, timeout_seconds=5, raise_on_error=True):\n"
        "    return list(gold) == list(pred)\n",
        encoding="utf-8",
    )
    for dist, ver in (
        ("math_verify", "0.9.0"),
        ("latex2sympy2_extended", "1.11.0"),
        ("antlr4_python3_runtime", "4.13.2"),
    ):
        di = stub_root / f"{dist}-{ver}.dist-info"
        di.mkdir(parents=True, exist_ok=True)
        name = dist.replace("_", "-")
        (di / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {ver}\n",
            encoding="utf-8",
        )


class _Wp13MockLlamaServer:
    """Ephemeral localhost llama-server mock with switchable baseline vs patched arm responses."""

    def __init__(self, state: dict[str, Any]) -> None:
        self.state = state
        state_ref = self.state

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def _send_json(self, code: int, payload: dict[str, Any]) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                if self.path == "/health":
                    self._send_json(200, {"status": "ok"})
                    return
                if self.path == "/props":
                    self._send_json(
                        200,
                        {
                            "model_path": state_ref.get("model_path", "/models/qwen35.gguf"),
                            "model_alias": state_ref.get("model_alias", "wp13-mock"),
                            "total_slots": 1,
                            "build_info": "b13024-mock",
                            "default_generation_settings": {"n_ctx": 4096},
                            "chat_template": "{% for m in messages %}{{ m.content }}{% endfor %}",
                        },
                    )
                    return
                self._send_json(404, {"error": "not found"})

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if self.path != "/completion":
                    self._send_json(404, {"error": "not found"})
                    return

                prompt = body.get("prompt")
                assert isinstance(prompt, list) and all(type(t) is int for t in prompt)
                if int(body.get("n_predict", 0)) == 0:
                    lp = float(state_ref["fixed_logprob"])
                    series = [
                        {"id": tok, "logprob": 0.0 if i == 0 else lp}
                        for i, tok in enumerate(prompt)
                    ]
                    self._send_json(200, {"content": "", "completion_probabilities": series})
                    return

                fail_limit = state_ref.get("fail_after_completions")
                if fail_limit is not None:
                    seen = int(state_ref.get("completion_count", 0))
                    if seen >= int(fail_limit):
                        self._send_json(503, {"error": "simulated server failure"})
                        return
                    state_ref["completion_count"] = seen + 1

                idx = int(prompt[0]) - 100
                expected_ans = str(2 * idx + 1)
                if state_ref["arm"] == "base" and idx < 8:
                    content = "Wait, let me double-check. But wait, hold on. </think> \\boxed{999999}"
                    tokens = [51, 52, 53, 151645]
                else:
                    content = f"Clean direct solution. </think> \\boxed{{{expected_ans}}}"
                    tokens = [51, 52, 151645]
                self._send_json(
                    200,
                    {
                        "content": content,
                        "tokens": tokens,
                        "stop_type": "eos",
                        "stopped_eos": True,
                    },
                )

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def __enter__(self) -> "_Wp13MockLlamaServer":
        self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5.0)


def _run_script(stage: str, env_overrides: dict[str, str]) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHON_BIN"] = sys.executable
    env.update(env_overrides)
    return subprocess.run(
        ["bash", str(SCRIPT_PATH), stage],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_wp13_runner_syntax_help_and_fail_closed_validation(tmp_path: Path) -> None:
    text = SCRIPT_PATH.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash\n")
    assert "set -euo pipefail" in text

    syn = subprocess.run(["bash", "-n", str(SCRIPT_PATH)], capture_output=True, text=True, check=False)
    assert syn.returncode == 0, syn.stderr

    help_proc = _run_script("--help", {"RUN_DIR": str(tmp_path / "r")})
    assert help_proc.returncode == 0
    assert "confirm-quant-survival" in help_proc.stdout

    bad_stage = _run_script("bogus-stage", {"RUN_DIR": str(tmp_path / "r")})
    assert bad_stage.returncode != 0
    assert "Unknown stage" in bad_stage.stderr

    bad_task = _run_script("print-plan", {"RUN_DIR": str(tmp_path / "r"), "DATASET_TASK": "invalid"})
    assert bad_task.returncode != 0
    assert "Invalid DATASET_TASK" in bad_task.stderr

    bad_promote = _run_script("print-plan", {"RUN_DIR": str(tmp_path / "r"), "PROMOTE_DTYPE": "q2_k"})
    assert bad_promote.returncode != 0
    assert "Invalid PROMOTE_DTYPE" in bad_promote.stderr

    bad_mutex = _run_script(
        "print-plan",
        {
            "RUN_DIR": str(tmp_path / "r"),
            "WP09_PATCH_DIR": str(tmp_path / "p"),
            "EDITED_MODEL_DIR": str(tmp_path / "e"),
        },
    )
    assert bad_mutex.returncode != 0
    assert "mutually exclusive" in bad_mutex.stderr

    bad_scale = _run_script(
        "print-plan",
        {"RUN_DIR": str(tmp_path / "r"), "CONTROL_VECTOR_SCALE": "not_a_float"},
    )
    assert bad_scale.returncode != 0
    assert "Invalid CONTROL_VECTOR_SCALE" in bad_scale.stderr

    for bad_layers, err_frag in (
        ({"CONTROL_VECTOR_LAYER_START": "12"}, "must be set together"),
        ({"CONTROL_VECTOR_LAYER_END": "19"}, "must be set together"),
        (
            {"CONTROL_VECTOR_LAYER_START": "0", "CONTROL_VECTOR_LAYER_END": "19"},
            "positive integers (>= 1)",
        ),
        (
            {"CONTROL_VECTOR_LAYER_START": "abc", "CONTROL_VECTOR_LAYER_END": "19"},
            "positive integers (>= 1)",
        ),
        (
            {"CONTROL_VECTOR_LAYER_START": "20", "CONTROL_VECTOR_LAYER_END": "19"},
            "must be <=",
        ),
    ):
        proc = _run_script("print-plan", {"RUN_DIR": str(tmp_path / "r"), **bad_layers})
        assert proc.returncode != 0
        assert err_frag in proc.stderr


def test_wp13_runner_print_plan_and_status(tmp_path: Path) -> None:
    run_dir = tmp_path / "plan_run"
    plan = _run_script(
        "print-plan",
        {
            "RUN_DIR": str(run_dir),
            "CONTROL_VECTOR_PATH": str(tmp_path / "control_vector.gguf"),
            "CONTROL_VECTOR_SCALE": "0.5",
        },
    )
    assert plan.returncode == 0, plan.stderr
    assert "WP13 Gate G2 Execution Plan" in plan.stdout
    assert "CONTROL_VECTOR" in plan.stdout
    assert "control_vector.gguf (scale=0.5)" in plan.stdout
    assert not run_dir.exists()

    plan_layers = _run_script(
        "print-plan",
        {
            "RUN_DIR": str(run_dir),
            "CONTROL_VECTOR_PATH": str(tmp_path / "control_vector.gguf"),
            "CONTROL_VECTOR_SCALE": "-0.5",
            "CONTROL_VECTOR_LAYER_START": "12",
            "CONTROL_VECTOR_LAYER_END": "19",
        },
    )
    assert plan_layers.returncode == 0, plan_layers.stderr
    assert "control_vector.gguf (scale=-0.5, layers=12..19)" in plan_layers.stdout

    st = _run_script("status", {"RUN_DIR": str(run_dir)})
    assert st.returncode == 0, st.stderr
    assert "[MISSING]" in st.stdout


def test_wp13_runner_end_to_end_with_mock_llama_server_and_drive_sync(tmp_path: Path) -> None:
    # 1. Synthetic base BF16 safetensors + edited trial checkpoint (rows=32 for clean anti-IDH)
    rows, cols = 32, 64
    w_base = _make_gaussian_matrix(rows, cols, seed=10, std=0.05)
    u_true = _make_dense_unit_vector(rows, seed=11)
    sel_cols = [2, 17, 35, 51]
    w_edit = _apply_rank1_edit(w_base, u_true, sel_cols, alpha=3.0)

    base_dir = tmp_path / "base_bf16"
    trial_dir = tmp_path / "trial_edit"
    base_dir.mkdir()
    trial_dir.mkdir()
    (base_dir / "config.json").write_text(
        json.dumps({"model_type": "qwen3_5", "hidden_size": rows}, indent=2),
        encoding="utf-8",
    )
    tensor_name = "model.layers.19.mlp.down_proj.weight"
    shard_name = "model.safetensors"
    b_aud = write_safetensors_pure(
        base_dir / shard_name, {tensor_name: ("BF16", [rows, cols], quantize_ggml_2d(w_base, "BF16"))}
    )
    t_aud = write_safetensors_pure(
        trial_dir / shard_name, {tensor_name: ("BF16", [rows, cols], quantize_ggml_2d(w_edit, "BF16"))}
    )
    trial_manifest: dict[str, Any] = {
        "schema": TRIAL_CHECKPOINT_SCHEMA,
        "repair_acceptance_validated": False,
        "claim_scope": "unvalidated_trial_checkpoint_only",
        "candidate_id": "targeted_a3",
        "arm": "targeted",
        "alpha": 3.0,
        "baseline_sha256": "1" * 64,
        "proposal_sha256": "2" * 64,
        "stored_delta_frobenius_norm": 0.5,
        "bitwise_changed_entries": rows * len(sel_cols),
        "shards": {
            shard_name: {
                "base_file_sha256": b_aud["file_sha256"],
                "trial_file_sha256": t_aud["file_sha256"],
            }
        },
        "edited_tensors": [
            {
                "shard": shard_name,
                "checkpoint_name": tensor_name,
                "runtime_name": tensor_name,
                "shape": [rows, cols],
                "selected_columns": sel_cols,
                "base_sha256": b_aud["tensors"][tensor_name]["sha256"],
                "edited_sha256": t_aud["tensors"][tensor_name]["sha256"],
            }
        ],
    }
    trial_manifest["manifest_sha256"] = _digest(trial_manifest)
    (trial_dir / "trial_manifest.json").write_text(json.dumps(trial_manifest), encoding="utf-8")

    # 2. Synthetic base GGUF (Q4_0 target tensor + untouched IQ3_XXS tensor)
    base_gguf = tmp_path / "base_q4.gguf"
    iq3_nbytes = ggml_tensor_nbytes(GGML_NAME_TO_TYPE["IQ3_XXS"], [256, 4])
    iq3_raw = bytes(random.Random(77).randrange(256) for _ in range(iq3_nbytes))
    write_gguf_file(
        base_gguf,
        kv_entries=[
            ("general.architecture", GGUF_TYPE_STRING, "qwen35"),
            ("general.alignment", GGUF_TYPE_UINT32, 32),
        ],
        tensors=[
            ("blk.0.ffn_down_exps.weight", [256, 4], "IQ3_XXS", iq3_raw),
            ("blk.19.ffn_down.weight", [cols, rows], "Q4_0", quantize_ggml_2d(w_base, "Q4_0")),
        ],
    )

    # 3. Confirmed BF16 report + prior BF16 run manifest
    bf16_report, bf16_conf_run = _build_confirmed_bf16_report(num_problems=32, bf16_rescues=8)
    bf16_report_path = tmp_path / "bf16_confirmation_report.json"
    bf16_run_path = tmp_path / "bf16_conf_run.json"
    bf16_report_path.write_text(json.dumps(bf16_report, indent=2), encoding="utf-8")
    bf16_run_path.write_text(bf16_conf_run.to_json(), encoding="utf-8")

    # 4. Pre-staged disjoint llama_server confirmation split + clean corpus receipts in RUN_DIR
    run_dir = tmp_path / "wp13_run"
    drive_dir = tmp_path / "drive_mirror"
    q_splits_dir = run_dir / "quant_splits"
    q_conf_dir = q_splits_dir / "confirmation"
    cln_dir = run_dir / "clean_split"
    q_conf_dir.mkdir(parents=True)
    cln_dir.mkdir(parents=True)

    quant_profile = _make_profile(backend="llama_server", backend_version="llama.cpp-mock", dtype="q4_k_m")
    q_run, q_ctx = _make_run_and_contexts(
        role="confirmation",
        count=32,
        prefix="qconf",
        profile=quant_profile,
        prompt_template=(
            "Fresh quantized warehouse geometry task #{idx} [{prefix}]: "
            "combine {a} steel girders with {b} bronze rivets and state the sum."
        ),
    )
    cln_run, cln_ctx = _make_run_and_contexts(
        role="clean_reference",
        count=3,
        prefix="clean",
        profile=quant_profile,
        prompt_template="Clean reference arithmetic check #{idx}: sum {a} and {b}.",
    )

    q_run_file = q_conf_dir / "run.json"
    q_run_file.write_text(q_run.to_json(), encoding="utf-8")
    q_ctx_raw = json.dumps({k: [list(v[0]), v[1]] for k, v in q_ctx.items()}, sort_keys=True, separators=(",", ":"))
    q_ctx_file = q_conf_dir / "prompt_contexts.json"
    q_ctx_file.write_text(q_ctx_raw, encoding="utf-8")
    (q_splits_dir / "splits_receipt.json").write_text(
        json.dumps(
            {
                "artifacts": {
                    "confirmation": {
                        "run_path": str(q_run_file),
                        "run_sha256": q_run.sha256,
                        "prompts_path": str(q_ctx_file),
                        "prompts_sha256": hashlib.sha256(q_ctx_raw.encode("utf-8")).hexdigest(),
                    }
                }
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    cln_run_file = cln_dir / "run.json"
    cln_run_file.write_text(cln_run.to_json(), encoding="utf-8")
    cln_ctx_raw = json.dumps({k: [list(v[0]), v[1]] for k, v in cln_ctx.items()}, sort_keys=True, separators=(",", ":"))
    cln_ctx_file = cln_dir / "prompt_contexts.json"
    cln_ctx_file.write_text(cln_ctx_raw, encoding="utf-8")
    (cln_dir / "clean_corpus_receipt.json").write_text(
        json.dumps(
            {
                "artifact": {
                    "run_path": str(cln_run_file),
                    "run_sha256": cln_run.sha256,
                    "prompts_path": str(cln_ctx_file),
                    "prompts_sha256": hashlib.sha256(cln_ctx_raw.encode("utf-8")).hexdigest(),
                }
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    # 5. Stub pinned math-verify==0.9.0 in temp PYTHONPATH for pure-Python CI
    stub_site = tmp_path / "stub_site"
    _install_math_verify_stub(stub_site)
    existing_pp = os.environ.get("PYTHONPATH", "")
    test_pp = str(stub_site) if not existing_pp else f"{stub_site}:{existing_pp}"

    srv_state: dict[str, Any] = {"arm": "base", "fixed_logprob": -math.log(4.00)}
    with _Wp13MockLlamaServer(srv_state) as srv:
        env = {
            "PYTHONPATH": test_pp,
            "RUN_DIR": str(run_dir),
            "DRIVE_DIR": str(drive_dir),
            "BASE_MODEL_DIR": str(base_dir),
            "EDITED_MODEL_DIR": str(trial_dir),
            "RUN_QUANT_AUDIT": "1",
            "BASE_GGUF": str(base_gguf),
            "BF16_CONFIRM_REPORT": str(bf16_report_path),
            "BF16_CONFIRM_RUN": str(bf16_run_path),
            "SERVER_URL": srv.url,
            "MANAGE_LLAMA_SERVER": "0",
            "LLAMA_BACKEND_VERSION": "llama.cpp-mock",
            "EXPECTED_MIN_CTX": "2048",
            "WHITESPACE_TOKEN_IDS": "99",
            "PERMUTATION_REPLICATES": "1024",
            "MIN_PROBLEMS": "32",
        }

        for stage in ("extract", "patch-gguf", "export-cvec"):
            proc = _run_script(stage, env)
            assert proc.returncode == 0, f"{stage} failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"

        # Idempotent re-run of extract / patch-gguf / export-cvec succeeds without overwriting
        for stage in ("extract", "patch-gguf", "export-cvec"):
            proc = _run_script(stage, env)
            assert proc.returncode == 0, f"idempotent {stage} failed:\n{proc.stderr}"

        # Evaluate baseline arm (8/32 wrong, PPL=4.00)
        proc_base = _run_script("eval-base", env)
        assert proc_base.returncode == 0, f"eval-base failed:\n{proc_base.stdout}\n{proc_base.stderr}"

        # Switch mock server to patched arm (32/32 correct, PPL=4.04 -> 1.01x <= 1.03x)
        srv_state["arm"] = "patched"
        srv_state["fixed_logprob"] = -math.log(4.04)
        proc_patched = _run_script("eval-patched", env)
        assert proc_patched.returncode == 0, f"eval-patched failed:\n{proc_patched.stdout}\n{proc_patched.stderr}"

        # Confirm Gate G2 + check downstream artifact handoff output
        proc_conf = _run_script("confirm", env)
        assert proc_conf.returncode == 0, f"confirm failed:\n{proc_conf.stdout}\n{proc_conf.stderr}"

    # Verify generated WP13 Gate G2 report, GGUF patch receipt, and cvec bundle
    g2_report = json.loads((run_dir / "wp13_gate_g2_report.json").read_text(encoding="utf-8"))
    assert g2_report["schema"] == QUANT_SURVIVAL_GATE_G2_SCHEMA
    validated_g2 = validate_quant_survival_gate_g2_report(g2_report, expected_report_sha256=g2_report["report_sha256"])
    assert validated_g2["outcome"] == "confirmed_quant_survival"
    assert validated_g2["empirical_quant_gate_g2_passed"] is True
    assert validated_g2["overlap_disjoint"] is True
    assert math.isclose(validated_g2["clean_perplexity_ratio"], 1.01, rel_tol=1e-6)

    patch_receipt = json.loads((run_dir / "gguf_patch_apply_receipt.json").read_text(encoding="utf-8"))
    assert patch_receipt["schema"] == GGUF_PATCH_RECEIPT_SCHEMA
    assert patch_receipt["promote_dtype"] == "auto_q8_0"
    assert (run_dir / "quantization_recipe.json").is_file()

    cvec_manifest = json.loads((run_dir / "cvec_bundle" / CVEC_MANIFEST_FILENAME).read_text(encoding="utf-8"))
    validate_control_vector_export(
        run_dir / "cvec_bundle",
        expected_manifest_sha256=cvec_manifest["manifest_sha256"],
        expected_hidden_size=rows,
    )

    assert "=== WP13 Gate G2 Artifact Handoff Summary ===" in proc_conf.stdout
    assert f'GATE_G2_REPORT="{run_dir / "wp13_gate_g2_report.json"}"' in proc_conf.stdout
    assert f'EXPECTED_G2_SHA256="{g2_report["report_sha256"]}"' in proc_conf.stdout
    assert f'PATCH_RECEIPT="{run_dir / "gguf_patch_apply_receipt.json"}"' in proc_conf.stdout
    assert f'CVEC_MANIFEST="{run_dir / "cvec_bundle" / CVEC_MANIFEST_FILENAME}"' in proc_conf.stdout
    assert f'EXPECTED_CVEC_SHA256="{cvec_manifest["manifest_sha256"]}"' in proc_conf.stdout

    # Verify Drive persistence mirrored receipts + cvec_bundle while excluding multi-GB models/*.gguf
    assert (drive_dir / "wp13_gate_g2_report.json").is_file()
    assert (drive_dir / "gguf_patch_apply_receipt.json").is_file()
    assert (drive_dir / "functional_patch_spec.json").is_file()
    assert (drive_dir / "cvec_bundle" / CVEC_MANIFEST_FILENAME).is_file()
    assert (drive_dir / "cvec_bundle" / "control_vector.gguf").is_file()
    assert not (drive_dir / "models" / "patched_q8_pinned.gguf").exists()

    # Hydrating into a brand-new RUN_DIR restores all compact WP13 artifacts cleanly
    restored_dir = tmp_path / "restored_run"
    proc_hyd = _run_script("hydrate", {"RUN_DIR": str(restored_dir), "DRIVE_DIR": str(drive_dir)})
    assert proc_hyd.returncode == 0, proc_hyd.stderr
    assert (restored_dir / "wp13_gate_g2_report.json").is_file()
    assert (restored_dir / "gguf_patch_apply_receipt.json").is_file()
    assert (restored_dir / "cvec_bundle" / CVEC_MANIFEST_FILENAME).is_file()


def test_wp13_colab_notebook_nbformat_ast_presets_and_cli_parity() -> None:
    assert NOTEBOOK_PATH.is_file(), f"Missing WP13 Colab notebook: {NOTEBOOK_PATH}"
    nb = json.loads(NOTEBOOK_PATH.read_text(encoding="utf-8"))
    assert nb["nbformat"] == 4
    assert isinstance(nb["nbformat_minor"], int) and nb["nbformat_minor"] >= 5
    assert nb["metadata"].get("accelerator") == "GPU"
    assert nb["metadata"].get("colab", {}).get("gpuType") == "L4"

    cells = nb["cells"]
    assert len(cells) >= 7
    cell_ids = [c.get("id") for c in cells]
    assert all(isinstance(cid, str) and cid for cid in cell_ids)
    assert len(set(cell_ids)) == len(cell_ids)

    code_cells = [c for c in cells if c["cell_type"] == "code"]
    md_cells = [c for c in cells if c["cell_type"] == "markdown"]
    assert len(md_cells) >= 1
    assert len(code_cells) >= 6

    all_source = ""
    invoked_cli_subcommands: set[str] = set()
    for idx, cell in enumerate(code_cells):
        src = "".join(cell["source"])
        all_source += "\n" + src
        ast.parse(src, filename=f"{NOTEBOOK_PATH.name}#cell_{idx}")
        for match in re.finditer(r'"llm-loop-fix",\s*"([a-z0-9-]+)"', src):
            invoked_cli_subcommands.add(match.group(1))

    # Zero hardcoded credentials or tokens (avoid matching hf_hub_download identifiers).
    secret_re = re.compile(
        r"\b(?:hf_[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
        r"|AIza[0-9A-Za-z_-]{20,}|sk-[A-Za-z0-9]{20,})\b"
    )
    assert secret_re.search(all_source) is None, "Found unexpected secret-shaped token in notebook"

    # Every invoked CLI subcommand must exist in cli.py.
    cli_src = (REPO_ROOT / "src" / "llm_loop_fix" / "cli.py").read_text(encoding="utf-8")
    assert "export-deepmath" in invoked_cli_subcommands
    for subcmd in invoked_cli_subcommands:
        assert f'"{subcmd}"' in cli_src, f"Notebook references unknown CLI subcommand: {subcmd}"

    # Verify streaming helper, pinned grader deps, presets, and runner script hooks.
    assert "https://github.com/venim1103/llm-loop-fix.git" in all_source
    assert "math-verify==0.9.0" in all_source
    assert "latex2sympy2-extended==1.11.0" in all_source
    assert "antlr4-python3-runtime==4.13.2" in all_source
    assert "--no-deps" in all_source
    assert "_run_streaming" in all_source
    assert "stderr=subprocess.STDOUT" in all_source
    assert "run_wp13_gate_g2.sh" in all_source
    assert "run_llama_server_colab.sh" in all_source
    assert 'PRESET = "qwen35_2b_deepmath_r3"' in all_source
    assert 'SERVER_URL = "http://127.0.0.1:1337"' in all_source
    assert "qwen35_0.8b_gsm8k_r10" in all_source
    assert "qwen35_2b_deepmath_r3" in all_source
    assert "qwen35_2b_deepmath_r3_q6k" in all_source
    assert '"Qwen3.5-2B-Q6_K.gguf"' in all_source
    assert '"quant_dtype": "q6_k"' in all_source
    assert '"quant_format_label": "q6_k_q8_0_pinned"' in all_source
    assert '"base_candidate_id": "q6_base"' in all_source
    assert '"patched_candidate_id": "q6_pinned_q8"' in all_source
    assert '"QUANT_DTYPE": CFG["quant_dtype"]' in all_source
    assert '"QUANT_FORMAT_LABEL": CFG["quant_format_label"]' in all_source
    assert '"BASE_CANDIDATE_ID": CFG["base_candidate_id"]' in all_source
    assert '"PATCHED_CANDIDATE_ID": CFG["patched_candidate_id"]' in all_source
    assert 'CONTROL_VECTOR_PATH = ""' in all_source
    assert "CONTROL_VECTOR_SCALE = 1.0" in all_source
    assert 'CONTROL_VECTOR_LAYER_START = ""' in all_source
    assert 'CONTROL_VECTOR_LAYER_END = ""' in all_source
    assert '"CONTROL_VECTOR_PATH": str(CONTROL_VECTOR_PATH)' in all_source
    assert '"CONTROL_VECTOR_SCALE": str(CONTROL_VECTOR_SCALE)' in all_source
    assert '"CONTROL_VECTOR_LAYER_START": str(CONTROL_VECTOR_LAYER_START)' in all_source
    assert '"CONTROL_VECTOR_LAYER_END": str(CONTROL_VECTOR_LAYER_END)' in all_source
    assert "wp13_g2_qwen35_2b_deepmath_r3/quant_splits/confirmation/run.json" in all_source
    assert '"expected_hidden_size": 2048' in all_source
    assert "validated_patch_manifest.json" in all_source
    assert "Qwen/Qwen3.5-0.8B" in all_source
    assert "unsloth/Qwen3.5-0.8B-GGUF" in all_source
    assert "Qwen/Qwen3.5-2B" in all_source
    assert "unsloth/Qwen3.5-2B-GGUF" in all_source
    assert "qwen35_2b_deepmath_r2/splits/confirmation/run.json" in all_source
    for prior_round in (
        "qwen35_0.8b_runs",
        "qwen35_0.8b_runs_r4_v35",
        "qwen35_0.8b_runs_r4b_v35",
        "qwen35_0.8b_runs_r5_v35",
        "qwen35_0.8b_runs_r6_v35",
        "qwen35_0.8b_runs_r7_v35",
        "qwen35_0.8b_runs_r8_v35",
        "qwen35_0.8b_runs_r9_v35",
    ):
        assert f"{prior_round}/splits/confirmation/run.json" in all_source
    assert '"auto_q8_0"' in all_source
    assert '"print-plan"' in all_source
    assert '"all"' in all_source
    assert "GATE_G2_REPORT" in all_source
    assert "CVEC_MANIFEST" in all_source
    assert "Copy-Paste Downstream Artifact Handoff" in all_source


def test_wp13_runner_timeouts_server_script_and_crash_mirror(tmp_path: Path) -> None:
    llama_script = REPO_ROOT / "scripts" / "run_llama_server_colab.sh"
    syn = subprocess.run(["bash", "-n", str(llama_script)], capture_output=True, text=True, check=False)
    assert syn.returncode == 0, syn.stderr
    llama_text = llama_script.read_text(encoding="utf-8")
    assert 'SERVER_TIMEOUT="${SERVER_TIMEOUT:-1200}"' in llama_text
    assert '--timeout "$SERVER_TIMEOUT"' in llama_text
    assert '--control-vector-scaled "${CONTROL_VECTOR_PATH}:${CONTROL_VECTOR_SCALE}"' in llama_text

    runner_text = SCRIPT_PATH.read_text(encoding="utf-8")
    assert 'GEN_TIMEOUT_SECONDS="${GEN_TIMEOUT_SECONDS:-1200}"' in runner_text
    assert 'SERVER_TIMEOUT="$GEN_TIMEOUT_SECONDS"' in runner_text

    run_dir = tmp_path / "crash_run"
    drive_dir = tmp_path / "crash_drive"
    q_conf_dir = run_dir / "quant_splits" / "confirmation"
    cln_dir = run_dir / "clean_split"
    q_conf_dir.mkdir(parents=True)
    cln_dir.mkdir(parents=True)
    (run_dir / "q4_base_llama_server.log").write_text("mock llama server log line\n", encoding="utf-8")

    quant_profile = _make_profile(backend="llama_server", backend_version="llama.cpp-mock", dtype="q4_k_m")
    q_run, q_ctx = _make_run_and_contexts(
        role="confirmation",
        count=3,
        prefix="qcrash",
        profile=quant_profile,
        prompt_template="Crash test task #{idx} [{prefix}]: add {a} and {b}.",
    )
    cln_run, cln_ctx = _make_run_and_contexts(
        role="clean_reference",
        count=1,
        prefix="clncrash",
        profile=quant_profile,
        prompt_template="Clean check #{idx}: sum {a} and {b}.",
    )

    q_run_file = q_conf_dir / "run.json"
    q_run_file.write_text(q_run.to_json(), encoding="utf-8")
    q_ctx_raw = json.dumps({k: [list(v[0]), v[1]] for k, v in q_ctx.items()}, sort_keys=True, separators=(",", ":"))
    q_ctx_file = q_conf_dir / "prompt_contexts.json"
    q_ctx_file.write_text(q_ctx_raw, encoding="utf-8")
    (run_dir / "quant_splits" / "splits_receipt.json").write_text(
        json.dumps(
            {
                "artifacts": {
                    "confirmation": {
                        "run_path": str(q_run_file),
                        "run_sha256": q_run.sha256,
                        "prompts_path": str(q_ctx_file),
                        "prompts_sha256": hashlib.sha256(q_ctx_raw.encode("utf-8")).hexdigest(),
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    cln_run_file = cln_dir / "run.json"
    cln_run_file.write_text(cln_run.to_json(), encoding="utf-8")
    cln_ctx_raw = json.dumps({k: [list(v[0]), v[1]] for k, v in cln_ctx.items()}, sort_keys=True, separators=(",", ":"))
    cln_ctx_file = cln_dir / "prompt_contexts.json"
    cln_ctx_file.write_text(cln_ctx_raw, encoding="utf-8")
    (cln_dir / "clean_corpus_receipt.json").write_text(
        json.dumps(
            {
                "artifact": {
                    "run_path": str(cln_run_file),
                    "run_sha256": cln_run.sha256,
                    "prompts_path": str(cln_ctx_file),
                    "prompts_sha256": hashlib.sha256(cln_ctx_raw.encode("utf-8")).hexdigest(),
                }
            }
        ),
        encoding="utf-8",
    )

    srv_state: dict[str, Any] = {
        "arm": "base",
        "fixed_logprob": -math.log(4.00),
        "fail_after_completions": 1,
        "completion_count": 0,
    }
    with _Wp13MockLlamaServer(srv_state) as srv:
        env = {
            "RUN_DIR": str(run_dir),
            "DRIVE_DIR": str(drive_dir),
            "SERVER_URL": srv.url,
            "MANAGE_LLAMA_SERVER": "0",
            "LLAMA_BACKEND_VERSION": "llama.cpp-mock",
            "EXPECTED_MIN_CTX": "2048",
        }
        proc = _run_script("eval-base", env)

    assert proc.returncode != 0
    assert "committed candidate=q4_base item=1/3" in proc.stderr
    assert "failed candidate=q4_base item=2/3 sample=1/1" in proc.stderr
    assert (drive_dir / "q4_base_admission.json").is_file()
    raw_lines = (drive_dir / "q4_base_raw.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(raw_lines) == 1
    telem = json.loads((drive_dir / "q4_base_telemetry.json").read_text(encoding="utf-8"))
    assert telem["status"] == "failed"
    assert telem["completed_items"] == 1
    mirrored_log = drive_dir / "q4_base_llama_server.log.txt"
    assert mirrored_log.is_file()
    assert "mock llama server log line" in mirrored_log.read_text(encoding="utf-8")


def test_wp13_runner_eval_arm_forwards_cvec_only_to_patched_arm(tmp_path: Path) -> None:
    run_dir = tmp_path / "cvec_run"
    q_conf_dir = run_dir / "quant_splits" / "confirmation"
    cln_dir = run_dir / "clean_split"
    q_conf_dir.mkdir(parents=True)
    cln_dir.mkdir(parents=True)

    quant_profile = _make_profile(backend="llama_server", backend_version="llama.cpp-mock", dtype="q4_k_m")
    q_run, q_ctx = _make_run_and_contexts(
        role="confirmation",
        count=1,
        prefix="qcvec",
        profile=quant_profile,
        prompt_template="Cvec check #{idx} [{prefix}]: add {a} and {b}.",
    )
    cln_run, cln_ctx = _make_run_and_contexts(
        role="clean_reference",
        count=1,
        prefix="clncvec",
        profile=quant_profile,
        prompt_template="Clean cvec check #{idx}: sum {a} and {b}.",
    )

    q_run_file = q_conf_dir / "run.json"
    q_run_file.write_text(q_run.to_json(), encoding="utf-8")
    q_ctx_raw = json.dumps({k: [list(v[0]), v[1]] for k, v in q_ctx.items()}, sort_keys=True, separators=(",", ":"))
    q_ctx_file = q_conf_dir / "prompt_contexts.json"
    q_ctx_file.write_text(q_ctx_raw, encoding="utf-8")
    (run_dir / "quant_splits" / "splits_receipt.json").write_text(
        json.dumps(
            {
                "artifacts": {
                    "confirmation": {
                        "run_path": str(q_run_file),
                        "run_sha256": q_run.sha256,
                        "prompts_path": str(q_ctx_file),
                        "prompts_sha256": hashlib.sha256(q_ctx_raw.encode("utf-8")).hexdigest(),
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    cln_run_file = cln_dir / "run.json"
    cln_run_file.write_text(cln_run.to_json(), encoding="utf-8")
    cln_ctx_raw = json.dumps({k: [list(v[0]), v[1]] for k, v in cln_ctx.items()}, sort_keys=True, separators=(",", ":"))
    cln_ctx_file = cln_dir / "prompt_contexts.json"
    cln_ctx_file.write_text(cln_ctx_raw, encoding="utf-8")
    (cln_dir / "clean_corpus_receipt.json").write_text(
        json.dumps(
            {
                "artifact": {
                    "run_path": str(cln_run_file),
                    "run_sha256": cln_run.sha256,
                    "prompts_path": str(cln_ctx_file),
                    "prompts_sha256": hashlib.sha256(cln_ctx_raw.encode("utf-8")).hexdigest(),
                }
            }
        ),
        encoding="utf-8",
    )

    stub_site = tmp_path / "stub_site"
    _install_math_verify_stub(stub_site)
    existing_pp = os.environ.get("PYTHONPATH", "")
    test_pp = str(stub_site) if not existing_pp else f"{stub_site}:{existing_pp}"

    fake_gguf = tmp_path / "model.gguf"
    fake_gguf.write_bytes(b"GGUF")
    fake_cvec = tmp_path / "control_vector.gguf"
    fake_cvec.write_bytes(b"GGUF")

    trace_file = tmp_path / "llama_launcher_trace.jsonl"
    fake_launcher = tmp_path / "fake_llama_launcher.sh"
    fake_launcher.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        f'printf \'%s|%s|%s|%s|%s|%s|%s\\n\' "$1" "${{MODEL_ALIAS:-}}" "${{GGUF_PATH:-}}" '
        f'"${{CONTROL_VECTOR_PATH:-}}" "${{CONTROL_VECTOR_SCALE:-}}" '
        f'"${{CONTROL_VECTOR_LAYER_START:-}}" "${{CONTROL_VECTOR_LAYER_END:-}}" >> "{trace_file}"\n',
        encoding="utf-8",
    )

    srv_state: dict[str, Any] = {"arm": "patched", "fixed_logprob": -math.log(4.00)}
    with _Wp13MockLlamaServer(srv_state) as srv:
        env = {
            "PYTHONPATH": test_pp,
            "RUN_DIR": str(run_dir),
            "BASE_GGUF": str(fake_gguf),
            "PATCHED_GGUF": str(fake_gguf),
            "CONTROL_VECTOR_PATH": str(fake_cvec),
            "CONTROL_VECTOR_SCALE": "0.5",
            "CONTROL_VECTOR_LAYER_START": "12",
            "CONTROL_VECTOR_LAYER_END": "19",
            "SERVER_URL": srv.url,
            "MANAGE_LLAMA_SERVER": "1",
            "LLAMA_SERVER_SCRIPT": str(fake_launcher),
            "LLAMA_BACKEND_VERSION": "llama.cpp-mock",
            "EXPECTED_MIN_CTX": "2048",
            "WHITESPACE_TOKEN_IDS": "99",
        }

        proc_base = _run_script("eval-base", env)
        assert proc_base.returncode == 0, f"eval-base failed:\n{proc_base.stdout}\n{proc_base.stderr}"

        proc_patched = _run_script("eval-patched", env)
        assert proc_patched.returncode == 0, f"eval-patched failed:\n{proc_patched.stdout}\n{proc_patched.stderr}"

        # Missing CONTROL_VECTOR_PATH fails closed on managed eval-patched before launching server
        bad_env = dict(env, CONTROL_VECTOR_PATH=str(tmp_path / "missing_cvec.gguf"))
        proc_missing = _run_script("eval-patched", bad_env)
        assert proc_missing.returncode != 0
        assert "CONTROL_VECTOR_PATH not found" in proc_missing.stderr

    trace_lines = [line.split("|") for line in trace_file.read_text(encoding="utf-8").splitlines()]
    starts = [parts for parts in trace_lines if parts[0] == "start"]
    assert len(starts) == 2
    # eval-base explicitly clears CONTROL_VECTOR_PATH and layer range so the baseline arm is never steered
    assert starts[0][1] == "q4_base"
    assert starts[0][3] == ""
    assert starts[0][5] == ""
    assert starts[0][6] == ""
    # eval-patched forwards CONTROL_VECTOR_PATH, CONTROL_VECTOR_SCALE, and layer range verbatim
    assert starts[1][1] == "q4_pinned_q8"
    assert starts[1][3] == str(fake_cvec)
    assert starts[1][4] == "0.5"
    assert starts[1][5] == "12"
    assert starts[1][6] == "19"


def test_run_llama_server_colab_drive_cache_shim_and_cvec_layer_range(tmp_path: Path) -> None:
    llama_script = REPO_ROOT / "scripts" / "run_llama_server_colab.sh"

    def _run_llama(action: str, extra_env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env.update(extra_env)
        return subprocess.run(
            ["bash", str(llama_script), action],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )

    # 1. print-cmd forwards negative scale and --control-vector-layer-range
    cmd_ok = _run_llama(
        "print-cmd",
        {
            "GGUF_PATH": "/models/model.gguf",
            "CONTROL_VECTOR_PATH": "/models/cvec.gguf",
            "CONTROL_VECTOR_SCALE": "-0.5",
            "CONTROL_VECTOR_LAYER_START": "12",
            "CONTROL_VECTOR_LAYER_END": "19",
        },
    )
    assert cmd_ok.returncode == 0, cmd_ok.stderr
    assert "--control-vector-scaled /models/cvec.gguf:-0.5" in cmd_ok.stdout
    assert "--control-vector-layer-range 12 19" in cmd_ok.stdout

    # 2. print-cmd fails closed on invalid scale or malformed layer range
    for bad_env, expected_err in (
        (
            {
                "GGUF_PATH": "/models/model.gguf",
                "CONTROL_VECTOR_PATH": "/models/cvec.gguf",
                "CONTROL_VECTOR_SCALE": "nan",
            },
            "Invalid CONTROL_VECTOR_SCALE",
        ),
        (
            {
                "GGUF_PATH": "/models/model.gguf",
                "CONTROL_VECTOR_PATH": "/models/cvec.gguf",
                "CONTROL_VECTOR_LAYER_START": "12",
            },
            "Both CONTROL_VECTOR_LAYER_START and CONTROL_VECTOR_LAYER_END",
        ),
        (
            {
                "GGUF_PATH": "/models/model.gguf",
                "CONTROL_VECTOR_PATH": "/models/cvec.gguf",
                "CONTROL_VECTOR_LAYER_START": "0",
                "CONTROL_VECTOR_LAYER_END": "19",
            },
            "positive integers (>= 1)",
        ),
        (
            {
                "GGUF_PATH": "/models/model.gguf",
                "CONTROL_VECTOR_PATH": "/models/cvec.gguf",
                "CONTROL_VECTOR_LAYER_START": "12",
                "CONTROL_VECTOR_LAYER_END": "x",
            },
            "positive integers (>= 1)",
        ),
        (
            {
                "GGUF_PATH": "/models/model.gguf",
                "CONTROL_VECTOR_PATH": "/models/cvec.gguf",
                "CONTROL_VECTOR_LAYER_START": "20",
                "CONTROL_VECTOR_LAYER_END": "19",
            },
            "must be <=",
        ),
    ):
        proc = _run_llama("print-cmd", bad_env)
        assert proc.returncode == 2
        assert expected_err in proc.stderr

    # 3. print-cmake-args honors CUDA_ARCH_OVERRIDE and CUDA_DRIVER_LIB_OVERRIDE
    cmake_override = _run_llama(
        "print-cmake-args",
        {
            "LLAMA_CPP_DIR": str(tmp_path / "llama.cpp"),
            "CUDA_ARCH_OVERRIDE": "89",
            "CUDA_DRIVER_LIB_OVERRIDE": "/opt/cuda/libcuda.so",
        },
    )
    assert cmake_override.returncode == 0, cmake_override.stderr
    assert "-DCMAKE_CUDA_ARCHITECTURES=89" in cmake_override.stdout
    assert "-DCUDA_cuda_driver_LIBRARY=/opt/cuda/libcuda.so" in cmake_override.stdout
    assert "-DCMAKE_LIBRARY_PATH=/opt/cuda" in cmake_override.stdout

    # 4. libcuda.so.1 shim via ldconfig when no system libcuda.so exists
    has_system_libcuda = any(
        Path(p).exists()
        for p in (
            "/usr/lib/x86_64-linux-gnu/libcuda.so",
            "/usr/lib64/libcuda.so",
            "/usr/local/nvidia/lib64/libcuda.so",
        )
    )
    if not has_system_libcuda:
        fake_so1 = tmp_path / "fake_driver" / "libcuda.so.1"
        fake_so1.parent.mkdir(parents=True)
        fake_so1.write_bytes(b"ELF")
        fake_bin = tmp_path / "fake_ldconfig_bin"
        fake_bin.mkdir()
        fake_ldconfig = fake_bin / "ldconfig"
        fake_ldconfig.write_text(
            f"#!/usr/bin/env bash\necho 'libcuda.so.1 (libc6,x86-64) => {fake_so1}'\n",
            encoding="utf-8",
        )
        fake_ldconfig.chmod(0o755)
        shim_dir = tmp_path / "cuda-shim"
        cmake_shim = _run_llama(
            "print-cmake-args",
            {
                "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
                "LLAMA_CPP_DIR": str(tmp_path / "llama.cpp"),
                "LLAMA_CUDA_SHIM_DIR": str(shim_dir),
                "CUDA_ARCH_OVERRIDE": "75",
                "CUDA_DRIVER_LIB_OVERRIDE": "",
            },
        )
        assert cmake_shim.returncode == 0, cmake_shim.stderr
        shim_link = shim_dir / "libcuda.so"
        assert shim_link.is_symlink()
        assert shim_link.resolve() == fake_so1.resolve()
        assert f"-DCUDA_cuda_driver_LIBRARY={shim_link}" in cmake_shim.stdout
        assert f"-DCMAKE_LIBRARY_PATH={shim_dir}" in cmake_shim.stdout

    # 5. ensure restores cached Drive binary even when Drive mount strips +x (0o644)
    drive_restore_dir = tmp_path / "drive_restore"
    drive_restore_dir.mkdir()
    cached_bin = drive_restore_dir / "llama-server-sm89"
    cached_bin.write_text("#!/usr/bin/env bash\necho cached\n", encoding="utf-8")
    cached_bin.chmod(0o644)
    local_bin_restored = tmp_path / "local_restored" / "llama-server"
    proc_restore = _run_llama(
        "ensure",
        {
            "CUDA_ARCH_OVERRIDE": "89",
            "LLAMA_BIN_LOCAL": str(local_bin_restored),
            "LLAMA_DRIVE_CACHE_DIR": str(drive_restore_dir),
            "LLAMA_DRIVE_MOUNT_ROOT": str(drive_restore_dir),
        },
    )
    assert proc_restore.returncode == 0, proc_restore.stderr
    assert local_bin_restored.is_file()
    assert os.access(local_bin_restored, os.X_OK)

    # 6. ensure cleans stale build-cuda, skips Drive write when unmounted or disabled,
    #    and creates nested cache dir + writes binary when Drive mount root exists.
    fake_cmake_bin = tmp_path / "fake_cmake_bin"
    fake_cmake_bin.mkdir()
    fake_cmake = fake_cmake_bin / "cmake"
    fake_cmake.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "if [[ \"${1:-}\" == \"--build\" ]]; then\n"
        "  mkdir -p \"$2/bin\"\n"
        "  printf '#!/usr/bin/env bash\\necho built\\n' > \"$2/bin/llama-server\"\n"
        "  chmod +x \"$2/bin/llama-server\"\n"
        "fi\n",
        encoding="utf-8",
    )
    fake_cmake.chmod(0o755)

    def _make_fake_repo(name: str) -> Path:
        repo = tmp_path / name
        (repo / ".git").mkdir(parents=True)
        (repo / "build-cuda").mkdir(parents=True)
        (repo / "build-cuda" / "stale_marker.txt").write_text("stale", encoding="utf-8")
        return repo

    # 6a. Unmounted Drive root -> no fake directory created; stale build-cuda removed
    repo_unmounted = _make_fake_repo("llama_unmounted")
    unmounted_root = tmp_path / "unmounted_drive"
    unmounted_cache = unmounted_root / "llm-loop-fix" / "bin"
    local_unmounted = tmp_path / "bin_unmounted" / "llama-server"
    proc_unmounted = _run_llama(
        "ensure",
        {
            "PATH": f"{fake_cmake_bin}:{os.environ.get('PATH', '')}",
            "CUDA_ARCH_OVERRIDE": "89",
            "CUDA_DRIVER_LIB_OVERRIDE": "/opt/cuda/libcuda.so",
            "LLAMA_CPP_DIR": str(repo_unmounted),
            "LLAMA_BIN_LOCAL": str(local_unmounted),
            "LLAMA_DRIVE_MOUNT_ROOT": str(unmounted_root),
            "LLAMA_DRIVE_CACHE_DIR": str(unmounted_cache),
        },
    )
    assert proc_unmounted.returncode == 0, proc_unmounted.stderr
    assert local_unmounted.is_file() and os.access(local_unmounted, os.X_OK)
    assert not (repo_unmounted / "build-cuda" / "stale_marker.txt").exists()
    assert not unmounted_root.exists()

    # 6b. Empty LLAMA_DRIVE_CACHE_DIR disables Drive cache cleanly
    repo_disabled = _make_fake_repo("llama_disabled")
    local_disabled = tmp_path / "bin_disabled" / "llama-server"
    proc_disabled = _run_llama(
        "ensure",
        {
            "PATH": f"{fake_cmake_bin}:{os.environ.get('PATH', '')}",
            "CUDA_ARCH_OVERRIDE": "89",
            "CUDA_DRIVER_LIB_OVERRIDE": "/opt/cuda/libcuda.so",
            "LLAMA_CPP_DIR": str(repo_disabled),
            "LLAMA_BIN_LOCAL": str(local_disabled),
            "LLAMA_DRIVE_CACHE_DIR": "",
        },
    )
    assert proc_disabled.returncode == 0, proc_disabled.stderr
    assert local_disabled.is_file() and os.access(local_disabled, os.X_OK)

    # 6c. Mounted Drive root (even before nested llm-loop-fix/bin exists) caches built binary
    repo_mounted = _make_fake_repo("llama_mounted")
    mounted_root = tmp_path / "mounted_drive"
    mounted_root.mkdir()
    mounted_cache = mounted_root / "llm-loop-fix" / "bin"
    local_mounted = tmp_path / "bin_mounted" / "llama-server"
    proc_mounted = _run_llama(
        "ensure",
        {
            "PATH": f"{fake_cmake_bin}:{os.environ.get('PATH', '')}",
            "CUDA_ARCH_OVERRIDE": "89",
            "CUDA_DRIVER_LIB_OVERRIDE": "/opt/cuda/libcuda.so",
            "LLAMA_CPP_DIR": str(repo_mounted),
            "LLAMA_BIN_LOCAL": str(local_mounted),
            "LLAMA_DRIVE_MOUNT_ROOT": str(mounted_root),
            "LLAMA_DRIVE_CACHE_DIR": str(mounted_cache),
        },
    )
    assert proc_mounted.returncode == 0, proc_mounted.stderr
    assert (mounted_cache / "llama-server-sm89").is_file()


def test_wp14_colab_gguf_agent_runner_notebook_streaming_and_cvec_parity() -> None:
    agent_nb_path = REPO_ROOT / "notebooks" / "colab_l4_gguf_agent_runner.ipynb"
    assert agent_nb_path.is_file(), f"Missing WP14 Colab notebook: {agent_nb_path}"
    nb_raw = agent_nb_path.read_text(encoding="utf-8")
    nb = json.loads(nb_raw)
    assert nb["nbformat"] == 4
    assert isinstance(nb["nbformat_minor"], int) and nb["nbformat_minor"] >= 5

    code_cells = [c for c in nb["cells"] if c["cell_type"] == "code"]
    assert len(code_cells) >= 5
    cell_sources = ["".join(c["source"]) for c in code_cells]
    for idx, src in enumerate(cell_sources):
        ast.parse(src, filename=f"{agent_nb_path.name}#cell_{idx}")

    all_source = "\n".join(cell_sources)
    secret_re = re.compile(
        r"\b(?:hf_[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
        r"|AIza[0-9A-Za-z_-]{20,}|sk-[A-Za-z0-9]{20,})\b"
    )
    assert secret_re.search(all_source) is None

    # Cell 1 defines _run_streaming with merged stdout/stderr
    assert "def _run_streaming(" in cell_sources[0]
    assert "stderr=subprocess.STDOUT" in cell_sources[0]

    # Cell 2 exposes optional control-vector layer range toggles
    assert 'CONTROL_VECTOR_LAYER_START = ""' in cell_sources[1]
    assert 'CONTROL_VECTOR_LAYER_END = ""' in cell_sources[1]

    # Cell 3 streams llama-server startup and admit-llama-server and forwards layer range
    cell3 = cell_sources[2]
    assert '"CONTROL_VECTOR_LAYER_START": str(CONTROL_VECTOR_LAYER_START)' in cell3
    assert '"CONTROL_VECTOR_LAYER_END": str(CONTROL_VECTOR_LAYER_END)' in cell3
    assert "_run_streaming(" in cell3
    assert "run_llama_server_colab.sh" in cell3
    assert "admit-llama-server" in cell3
    assert "subprocess.run(" not in cell3


