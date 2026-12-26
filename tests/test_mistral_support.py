"""Offline unit tests for Mistral / Ministral-3 / Mixtral / NemoChonk support."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from types import SimpleNamespace

import pytest

from llm_loop_fix.agent_harness import _parse_chat_completion_turn
from llm_loop_fix.detector import AgentTurnRecord, TurnToolCall, detect_agent_episode_loop
from llm_loop_fix.evaluation import (
    extract_ifeval_response,
    extract_math_answer,
    extract_python_code,
)
from llm_loop_fix.moe import (
    MISTRAL_TEXT_MODEL_TYPES,
    MISTRAL_VLM_MODEL_TYPES,
    MODEL_PRESETS,
    SUPPORTED_TEXT_MODEL_TYPES,
    SUPPORTED_VLM_MODEL_TYPES,
    classify_residual_writer,
    detect_local_checkpoint_eos_token_ids,
    inspect_moe_checkpoint_layout,
    is_checkpoint_mlp_writer_tensor,
    model_slug_for_repo,
)
from llm_loop_fix.quant_audit import hf_tensor_to_gguf_name
from llm_loop_fix.export import _digest_object
from llm_loop_fix.quant_patch import (
    FUNCTIONAL_PATCH_SPEC_SCHEMA,
    GGUF_TYPE_STRING,
    _direction_u_sha256,
    apply_functional_patch_to_gguf,
    quantize_ggml_2d,
    read_gguf_layout,
    write_gguf_file,
)
from llm_loop_fix.records import (
    _observe_thinking,
    has_unclosed_thinking_prefix,
    split_after_last_thinking_close,
)
from llm_loop_fix.runner import (
    _is_mistral_checkpoint,
    _is_multimodal_checkpoint,
    _vllm_text_only_kwargs,
)
from llm_loop_fix.staging import _resolve_hf_ignore_patterns


def test_mistral_and_nemochonk_taxonomy_presets_and_eos(tmp_path: Path) -> None:
    assert {"mistral", "ministral", "ministral3", "mistral3", "mixtral", "nemochonk"} <= MISTRAL_TEXT_MODEL_TYPES
    assert {"mistral3", "nemochonk"} <= MISTRAL_VLM_MODEL_TYPES
    assert MISTRAL_TEXT_MODEL_TYPES <= SUPPORTED_TEXT_MODEL_TYPES
    assert MISTRAL_VLM_MODEL_TYPES <= SUPPORTED_VLM_MODEL_TYPES

    for repo_id, expected_arch, expected_moe in (
        ("mistralai/Ministral-3-3B-Reasoning-2512", "mistral3", False),
        ("mistralai/Ministral-3-8B-Reasoning-2512", "mistral3", False),
        ("mistralai/Ministral-3-14B-Reasoning-2512", "mistral3", False),
        ("mistralai/Mistral-Nemo-Instruct-2407", "mistral", False),
        ("mistralai/NemoChonk-Nano-95B-A7B-Preview", "nemochonk", True),
    ):
        assert repo_id in MODEL_PRESETS
        preset = MODEL_PRESETS[repo_id]
        assert preset.architecture == expected_arch
        assert preset.is_moe is expected_moe
        assert model_slug_for_repo(repo_id) == preset.slug

    # Residual writer classification across Mistral / Mixtral / NemoChonk naming conventions
    assert classify_residual_writer("language_model.model.layers.15.mlp.down_proj.weight") == "dense_mlp"
    assert classify_residual_writer("model.layers.4.feed_forward.w2.weight") == "dense_mlp"
    assert classify_residual_writer("model.layers.4.attention.wo.weight") == "attn"
    assert classify_residual_writer("model.layers.4.gdp.out_proj.weight") == "attn"
    assert classify_residual_writer("model.layers.4.mixer.out_proj.weight") == "attn"
    assert classify_residual_writer("model.layers.7.block_sparse_moe.experts.3.w2.weight") == "routed_expert"
    assert classify_residual_writer("model.language_model.layers.20.mlp.shared_expert.down_proj.weight") == "shared_mlp"

    # Pixtral vision tower and NextN/MTP tensors are excluded from text decoder writers
    assert not is_checkpoint_mlp_writer_tensor("vision_tower.transformer.layers.0.feed_forward.w2.weight")
    assert not is_checkpoint_mlp_writer_tensor("model.vision_encoder.layers.1.mlp.down_proj.weight")
    assert not is_checkpoint_mlp_writer_tensor("multi_modal_projector.down_proj.weight")
    assert not is_checkpoint_mlp_writer_tensor("blk.40.nextn.mlp.down_proj.weight")

    # NemoChonk checkpoint layout summary excludes vision + MTP and detects shared + fused routed experts
    nemo_tensors = {
        "vision_tower.transformer.layers.0.feed_forward.w2.weight": {"shape": [2048, 8192]},
        "blk.40.nextn.mlp.shared_expert.down_proj.weight": {"shape": [4096, 1536]},
        "model.language_model.layers.0.mlp.down_proj.weight": {"shape": [4096, 14336]},
        "model.language_model.layers.10.gdp.out_proj.weight": {"shape": [4096, 1536]},
        "model.language_model.layers.10.mlp.shared_expert.down_proj.weight": {"shape": [4096, 1536]},
        "model.language_model.layers.10.mlp.experts.down_proj": {"shape": [512, 4096, 768]},
    }
    layout = inspect_moe_checkpoint_layout(nemo_tensors, {"num_experts": 512, "num_experts_per_tok": 10})
    assert layout["is_moe"] is True
    assert layout["num_experts"] == 512
    assert layout["num_experts_per_tok"] == 10
    assert layout["has_shared_expert"] is True
    assert layout["has_fused_routed_experts"] is True
    assert layout["dense_mlp_writer_count"] == 1
    assert layout["shared_expert_writer_count"] == 1
    assert layout["attn_writer_count"] == 1

    # Mistral EOS token </s> detection via tokenizer_config.json
    ckpt = tmp_path / "mistral_ckpt"
    ckpt.mkdir()
    (ckpt / "tokenizer_config.json").write_text(
        json.dumps(
            {
                "eos_token": "</s>",
                "added_tokens_decoder": {"2": {"content": "</s>"}, "1": {"content": "<s>"}},
            }
        ),
        encoding="utf-8",
    )
    assert detect_local_checkpoint_eos_token_ids(ckpt) == (2,)


def test_dual_thinking_delimiters_and_mistral_extraction() -> None:
    # Prompt prefix open detection
    assert has_unclosed_thinking_prefix("user\n<think>\n") is True
    assert has_unclosed_thinking_prefix("[INST]solve[/INST][THINK]") is True
    assert has_unclosed_thinking_prefix("[INST]solve[/INST][THINK]done[/THINK]") is False
    assert has_unclosed_thinking_prefix("[INST]solve[/INST]") is False

    # split_after_last_thinking_close
    assert split_after_last_thinking_close("[THINK]draft[/THINK] \\boxed{42}") == (True, "\\boxed{42}")
    assert split_after_last_thinking_close("<think>draft</think> \\boxed{7}") == (True, "\\boxed{7}")
    assert split_after_last_thinking_close("plain \\boxed{9}") == (False, "plain \\boxed{9}")

    # _observe_thinking: generation-opened Mistral [THINK]...[/THINK]
    obs_ok = _observe_thinking("[THINK]let's compute[/THINK]\\boxed{42}", required=True, opening_from_prompt=False)
    assert obs_ok.open_delimiter_observed is True
    assert obs_ok.close_delimiter_observed is True
    assert obs_ok.closure_complete is True
    assert obs_ok.malformed is False

    # Unclosed Mistral [THINK]
    obs_unclosed = _observe_thinking("[THINK]still thinking...", required=True, opening_from_prompt=False)
    assert obs_unclosed.open_delimiter_observed is True
    assert obs_unclosed.close_delimiter_observed is False
    assert obs_unclosed.closure_complete is False
    assert obs_unclosed.malformed is False

    # Prompt-opened [THINK] closed by [/THINK]
    obs_prompt = _observe_thinking("reasoning[/THINK]\\boxed{5}", required=True, opening_from_prompt=True)
    assert obs_prompt.open_delimiter_observed is False
    assert obs_prompt.close_delimiter_observed is True
    assert obs_prompt.closure_complete is True
    assert obs_prompt.malformed is False

    # Mixed/corrupted delimiters fail closed as malformed
    obs_mixed = _observe_thinking("[THINK]bad mix</think>42", required=True, opening_from_prompt=False)
    assert obs_mixed.malformed is True
    assert obs_mixed.closure_complete is False

    obs_orphan = _observe_thinking("[/THINK]orphan", required=True, opening_from_prompt=False)
    assert obs_orphan.malformed is True
    assert obs_orphan.closure_complete is False

    # Math, IFEval, and Python extractors handle [/THINK]
    math_ext = extract_math_answer("[THINK]1+1=2, wait \\boxed{999}[/THINK] Final: \\boxed{2}")
    assert math_ext.close_delimiter_observed is True
    assert math_ext.answer == "2"

    assert extract_ifeval_response("[THINK]plan[/THINK] Hello world!", thinking=True) == "Hello world!"
    assert extract_ifeval_response("[THINK]unclosed", thinking=True) == ""

    code, _body, closed = extract_python_code("[THINK]sketch[/THINK]\n```python\ndef f(x):\n    return x + 1\n```", thinking=True)
    assert closed is True
    assert code == "def f(x):\n    return x + 1"


def test_mistral_agent_harness_inline_think_and_tool_leak_detection() -> None:
    raw_resp = {
        "choices": [
            {
                "finish_reason": "stop",
                "message": {
                    "content": "[THINK]Checking tests first[/THINK]Done",
                },
            }
        ],
        "usage": {"prompt_tokens": 50, "completion_tokens": 12},
    }
    assistant_content, reasoning_content, tool_calls, finish_reason, p_tok, c_tok = _parse_chat_completion_turn(raw_resp, 0)
    assert reasoning_content == "Checking tests first"
    assert assistant_content == "Done"
    assert tool_calls == ()
    assert finish_reason == "stop"
    assert (p_tok, c_tok) == (50, 12)

    unclosed_resp = {
        "choices": [
            {
                "finish_reason": "length",
                "message": {"content": "[THINK]looping forever without closing"},
            }
        ],
        "usage": {"prompt_tokens": 50, "completion_tokens": 8192},
    }
    unclosed_content, unclosed_reasoning, _, _, _, _ = _parse_chat_completion_turn(unclosed_resp, 1)
    assert unclosed_reasoning == "looping forever without closing"
    assert unclosed_content == ""

    leak_turn = AgentTurnRecord(
        turn_index=0,
        assistant_content='[TOOL_CALLS]edit[ARGS]{"filePath":"a.py"}',
        tool_calls=(TurnToolCall(tool_name="read", arguments={"filePath": "a.py"}, call_id="c0"),),
    )
    obs = detect_agent_episode_loop([leak_turn])
    assert obs.xml_tool_call_leak_count == 1


def test_mistral_mixtral_and_nemochonk_gguf_mapping_and_mxfp4_passthrough(tmp_path: Path) -> None:
    cases = [
        ("language_model.model.layers.15.mlp.down_proj.weight", "blk.15.ffn_down.weight", "dense_mlp"),
        ("model.layers.3.feed_forward.w2.weight", "blk.3.ffn_down.weight", "dense_mlp"),
        ("model.layers.3.attention.wo.weight", "blk.3.attn_output.weight", "attn"),
        ("model.layers.7.block_sparse_moe.experts.4.w2.weight", "blk.7.ffn_down_exps.weight", "routed_moe"),
        ("model.language_model.layers.20.mlp.shared_expert.down_proj.weight", "blk.20.ffn_down_shexp.weight", "shared_mlp"),
        ("model.language_model.layers.20.gdp.out_proj.weight", "blk.20.ssm_out.weight", "gdn_attn"),
        ("model.language_model.layers.20.mlp.routed_expert_down_proj.weight", "blk.20.ffn_latent_down.weight", "latent_moe"),
        ("model.language_model.layers.20.mlp.routed_expert_up_proj.weight", "blk.20.ffn_latent_up.weight", "latent_moe"),
        ("language_model.model.lm_head.weight", "output.weight", "lm_head"),
        ("tok_embeddings.weight", "token_embd.weight", "embedding"),
    ]
    for ckpt_name, expected_gguf, expected_family in cases:
        mapped = hf_tensor_to_gguf_name(ckpt_name)
        assert mapped["mapped"] is True
        assert mapped["gguf_name"] == expected_gguf
        assert mapped["family"] == expected_family

    # Verify apply_functional_patch_to_gguf patches blk.20.ffn_down_shexp (Q4_0 -> Q8_0) while
    # streaming an untouched NemoChonk-style MXFP4 routed-expert tensor verbatim!
    rows, cols = 4, 256
    shexp_mat = [[math.sin(0.07 * (r * cols + c)) * 0.25 for c in range(cols)] for r in range(rows)]
    shexp_q4 = quantize_ggml_2d(shexp_mat, "Q4_0")

    # 3D MXFP4 routed experts tensor: ne=[32, 4, 2] -> 256 elems -> 8 blocks * 17 bytes = 136 bytes
    mxfp4_raw = bytes((i * 37 + 11) % 256 for i in range(8 * 17))
    mxfp4_sha_before = hashlib.sha256(mxfp4_raw).hexdigest()

    base_gguf = tmp_path / "nemochonk_mini.gguf"
    write_gguf_file(
        base_gguf,
        kv_entries=[("general.architecture", GGUF_TYPE_STRING, "nemochonk")],
        tensors=[
            ("blk.20.ffn_down_shexp.weight", [cols, rows], "Q4_0", shexp_q4),
            ("blk.20.ffn_down_exps.weight", [32, 4, 2], "MXFP4", mxfp4_raw),
        ],
    )

    u = [0.5, -0.5, 0.5, -0.5]
    spec_body = {
        "schema": FUNCTIONAL_PATCH_SPEC_SCHEMA,
        "edit_operator": "rank1_orthogonal_projection_selected_columns",
        "source_bf16_repair_validated": False,
        "empirical_quant_gate_g2_passed": False,
        "base_model_repo": "mistralai/NemoChonk-Nano-95B-A7B-Preview",
        "source_manifest_sha256": "a" * 64,
        "candidate_id": "nemochonk_shexp_test",
        "target_count": 1,
        "targets": [
            {
                "checkpoint_name": "model.language_model.layers.20.mlp.shared_expert.down_proj.weight",
                "gguf_name": "blk.20.ffn_down_shexp.weight",
                "shape": [rows, cols],
                "alpha": 2.0,
                "direction_u": u,
                "direction_u_sha256": _direction_u_sha256(u),
                "selected_columns": [0, 1, 2, 3, 4, 5, 6, 7],
            }
        ],
    }
    spec = {**spec_body, "spec_sha256": _digest_object(spec_body)}
    spec_path = tmp_path / "functional_patch_spec.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")

    out_gguf = tmp_path / "nemochonk_mini_patched.gguf"
    receipt = apply_functional_patch_to_gguf(
        input_gguf=base_gguf,
        functional_patch_spec_path=spec_path,
        output_gguf=out_gguf,
        promote_dtype="auto_q8_0",
    )
    assert receipt["edited_tensor_count"] == 1
    assert receipt["untouched_tensors_verified"] == 1
    assert receipt["edited_tensors"][0]["source_ggml_type"] == "Q4_0"
    assert receipt["edited_tensors"][0]["target_ggml_type"] == "Q8_0"

    out_layout = read_gguf_layout(out_gguf)
    exps_meta = {t["name"]: t for t in out_layout["tensors"]}["blk.20.ffn_down_exps.weight"]
    assert exps_meta["type_name"] == "MXFP4"
    with out_gguf.open("rb") as fh:
        fh.seek(out_layout["data_start"] + exps_meta["offset"])
        mxfp4_after = fh.read(exps_meta["nbytes"])
    assert hashlib.sha256(mxfp4_after).hexdigest() == mxfp4_sha_before


def test_runner_multimodal_checkpoint_detection_for_mistral_and_nemochonk(tmp_path: Path) -> None:
    class _FakeLLMWithMM:
        def __init__(self, model: str, limit_mm_per_prompt=None):
            self.model = model
            self.limit_mm_per_prompt = limit_mm_per_prompt

    for model_type, expected_mm, expected_mistral, expected_mm_kwargs in (
        ("mistral3", True, True, {"limit_mm_per_prompt": {"image": 0}}),
        ("nemochonk", True, True, {"limit_mm_per_prompt": {"image": 0}}),
        ("mistral", False, True, {}),
        ("qwen3_5", True, False, {"limit_mm_per_prompt": {"image": 0, "video": 0}}),
    ):
        d = tmp_path / f"ckpt_{model_type}"
        d.mkdir()
        (d / "config.json").write_text(json.dumps({"model_type": model_type}), encoding="utf-8")
        assert _is_multimodal_checkpoint(d) is expected_mm
        assert _is_mistral_checkpoint(d) is expected_mistral
        assert _vllm_text_only_kwargs(d, _FakeLLMWithMM) == expected_mm_kwargs


def test_staging_skips_duplicate_consolidated_safetensors_when_hf_shards_exist() -> None:
    # Ministral-3-3B-Reasoning-2512 ships both HF shards and duplicate native consolidated.safetensors
    dual_files = [
        "config.json",
        "consolidated.safetensors",
        "model-00001-of-00002.safetensors",
        "model-00002-of-00002.safetensors",
        "model.safetensors.index.json",
        "params.json",
        "tekken.json",
        "tokenizer.json",
    ]
    assert _resolve_hf_ignore_patterns(dual_files) == [
        "consolidated*.safetensors",
        "consolidated.safetensors.index.json",
    ]
    # Native-only Mistral/NemoChonk repos with no HF shards must NOT ignore consolidated shards
    native_only = ["params.json", "consolidated-00001-of-00008.safetensors", "tekken.json"]
    assert _resolve_hf_ignore_patterns(native_only) == []
    # Standard HF-only repos have no ignore patterns
    hf_only = ["config.json", "model.safetensors", "tokenizer.json"]
    assert _resolve_hf_ignore_patterns(hf_only) == []


def test_colab_runner_notebook_exposes_ministral3_3b_preset_and_mistral_common() -> None:
    nb_path = Path(__file__).resolve().parents[1] / "notebooks" / "colab_l4_a100_runner.ipynb"
    nb = json.loads(nb_path.read_text(encoding="utf-8"))
    all_src = "\n".join("".join(cell.get("source", [])) for cell in nb["cells"])
    assert "mistralai/Ministral-3-3B-Reasoning-2512" in all_src
    assert "mistral-common>=1.8.6" in all_src


def test_decoder_text_adapter_for_mistral_mistral3_mixtral_and_nemochonk() -> None:
    torch = pytest.importorskip("torch")
    import torch.nn as nn

    from llm_loop_fix.probe import (
        find_transformer_layers,
        inspect_decoder_text_adapter,
        inspect_qwen_text_adapter,
    )

    class _DenseLayer(nn.Module):
        def __init__(self, hidden: int = 16, inter: int = 32) -> None:
            super().__init__()
            self.self_attn = nn.Module()
            self.self_attn.o_proj = nn.Linear(hidden, hidden, bias=False)
            self.mlp = nn.Module()
            self.mlp.down_proj = nn.Linear(inter, hidden, bias=False)

    # 1. Classic dense Mistral (model.layers)
    mistral_model = nn.Module()
    mistral_model.config = SimpleNamespace(model_type="mistral")
    mistral_model.model = nn.Module()
    mistral_model.model.layers = nn.ModuleList([_DenseLayer(), _DenseLayer()])
    adapter_m = inspect_decoder_text_adapter(mistral_model, position_convention="observed_token")
    assert adapter_m.model_type == "mistral"
    assert adapter_m.layer_prefix == "model.layers"
    assert adapter_m.num_layers == 2
    assert adapter_m.hidden_size == 16
    assert "model.layers.1.mlp.down_proj" in adapter_m.projection_shapes

    # 2. Ministral-3 VLM (language_model.model.layers + Pixtral vision_tower ignored)
    mistral3_vlm = nn.Module()
    mistral3_vlm.config = SimpleNamespace(model_type="mistral3")
    mistral3_vlm.vision_tower = nn.Module()
    mistral3_vlm.vision_tower.layers = nn.ModuleList([_DenseLayer(hidden=8, inter=16)])
    mistral3_vlm.language_model = nn.Module()
    mistral3_vlm.language_model.model = nn.Module()
    mistral3_vlm.language_model.model.layers = nn.ModuleList([_DenseLayer(), _DenseLayer()])
    adapter_m3 = inspect_decoder_text_adapter(mistral3_vlm, position_convention="predictive_next_token")
    assert adapter_m3.model_type == "mistral3"
    assert adapter_m3.layer_prefix == "language_model.model.layers"
    assert adapter_m3.hidden_size == 16
    assert all("vision_tower" not in k for k in adapter_m3.projection_shapes)

    # inspect_qwen_text_adapter still strictly rejects non-Qwen mistral3 models
    with pytest.raises(ValueError, match="supported Qwen config.model_type"):
        inspect_qwen_text_adapter(mistral3_vlm)

    # Vision-only mistral3 fails closed instead of grabbing vision_tower.layers
    broken_m3 = nn.Module()
    broken_m3.config = SimpleNamespace(model_type="mistral3")
    broken_m3.vision_tower = nn.Module()
    broken_m3.vision_tower.layers = nn.ModuleList([_DenseLayer()])
    with pytest.raises(ValueError, match="Declared mistral3 text stack"):
        find_transformer_layers(broken_m3)

    # 3. Mixtral unfused experts (block_sparse_moe.experts.<e>.w2)
    class _MixtralLayer(nn.Module):
        def __init__(self, hidden: int = 16, inter: int = 24) -> None:
            super().__init__()
            self.self_attn = nn.Module()
            self.self_attn.o_proj = nn.Linear(hidden, hidden, bias=False)
            self.block_sparse_moe = nn.Module()
            exp0 = nn.Module()
            exp0.w2 = nn.Linear(inter, hidden, bias=False)
            exp1 = nn.Module()
            exp1.w2 = nn.Linear(inter, hidden, bias=False)
            self.block_sparse_moe.experts = nn.ModuleList([exp0, exp1])

    mixtral = nn.Module()
    mixtral.config = SimpleNamespace(model_type="mixtral")
    mixtral.model = nn.Module()
    mixtral.model.layers = nn.ModuleList([_MixtralLayer()])
    adapter_mx_default = inspect_decoder_text_adapter(mixtral, include_routed_experts=False)
    assert list(adapter_mx_default.projection_shapes) == ["model.layers.0.self_attn.o_proj"]
    adapter_mx_full = inspect_decoder_text_adapter(mixtral, include_routed_experts=True)
    assert "model.layers.0.block_sparse_moe.experts.0.w2" in adapter_mx_full.projection_shapes
    assert "model.layers.0.block_sparse_moe.experts.1.w2" in adapter_mx_full.projection_shapes

    # 4. NemoChonk hybrid GDP + shared expert VLM (model.language_model.layers)
    class _NemoChonkLayer(nn.Module):
        def __init__(self, hidden: int = 16, inter: int = 24) -> None:
            super().__init__()
            self.gdp = nn.Module()
            self.gdp.out_proj = nn.Linear(hidden, hidden, bias=False)
            self.mlp = nn.Module()
            self.mlp.shared_expert = nn.Module()
            self.mlp.shared_expert.down_proj = nn.Linear(inter, hidden, bias=False)

    nemochonk = nn.Module()
    nemochonk.config = SimpleNamespace(model_type="nemochonk")
    nemochonk.model = nn.Module()
    nemochonk.model.language_model = nn.Module()
    nemochonk.model.language_model.layers = nn.ModuleList([_NemoChonkLayer()])
    adapter_nc = inspect_decoder_text_adapter(nemochonk, position_convention="observed_token")
    assert adapter_nc.model_type == "nemochonk"
    assert adapter_nc.layer_prefix == "model.language_model.layers"
    assert set(adapter_nc.projection_shapes) == {
        "model.language_model.layers.0.gdp.out_proj",
        "model.language_model.layers.0.mlp.shared_expert.down_proj",
    }
    assert torch.is_tensor(nemochonk.model.language_model.layers[0].gdp.out_proj.weight)

    # 5. Mistral3 runtime-to-checkpoint prefix aliasing (model.language_model.* <-> language_model.model.*)
    from llm_loop_fix.manifest import _canonical_target_aliases

    rt_name = "model.language_model.layers.25.mlp.down_proj.weight"
    ckpt_name = "language_model.model.layers.25.mlp.down_proj.weight"
    assert ckpt_name in _canonical_target_aliases(rt_name)
    assert rt_name in _canonical_target_aliases(ckpt_name)
    assert ckpt_name in _canonical_target_aliases("model.layers.25.mlp.down_proj.weight")
