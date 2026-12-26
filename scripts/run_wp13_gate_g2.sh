#!/usr/bin/env bash
# Turnkey WP13 Gate G2 runner for venim1103/llm-loop-fix.
# Automates Steps 1-6:
#   1. extract-functional-patch (+ optional audit-quant-survival)
#   2. apply-gguf-patch (surgical Q8_0 pinning, 99.5%+ tensors copied verbatim)
#   3. export-cvec + verify-cvec (zero-weight-edit control vectors + anti-IDH audit)
#   4. prepare disjoint llama_server confirmation split + clean preservation corpus
#   5. eval-base & eval-patched (admit-llama-server, generate-gguf-records, grade-records, measure-gguf-perplexity)
#   6. confirm-quant-survival (Empirical Gate G2 report + artifact handoff summary)
# With resumable Drive hydration/mirroring via `llm-loop-fix sync-checkpoints`.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ACTION="${1:-}"
if [[ -z "$ACTION" || "$ACTION" == "-h" || "$ACTION" == "--help" ]]; then
  cat <<'EOF'
Usage: scripts/run_wp13_gate_g2.sh <stage>

Stages:
  hydrate       Restore prior compact receipts & cvec_bundle from DRIVE_DIR -> RUN_DIR
  extract       Run extract-functional-patch (+ optional audit-quant-survival)
  patch-gguf    Run apply-gguf-patch -> RUN_DIR/models/patched_q8_pinned.gguf
  export-cvec   Run export-cvec + verify-cvec -> RUN_DIR/cvec_bundle/
  prepare       Export dataset (if needed) & freeze disjoint llama_server + clean splits
  eval-base     Evaluate BASE_GGUF (admit -> generate -> grade -> clean perplexity)
  eval-patched  Evaluate PATCHED_GGUF (admit -> generate -> grade -> clean perplexity)
  confirm       Run confirm-quant-survival & print Gate G2 artifact handoff summary
  mirror        Mirror compact receipts & cvec_bundle from RUN_DIR -> DRIVE_DIR (skips models/*.gguf)
  all           Run hydrate -> extract -> patch-gguf -> export-cvec -> prepare -> eval-base -> eval-patched -> confirm -> mirror
  status        Show stage artifact status and key SHA-256 digests in RUN_DIR
  print-plan    Validate config and print resolved paths without mutating RUN_DIR

Key Environment Variables:
  RUN_DIR                 Local scratch directory (default: /content/wp13_g2_run)
  DRIVE_DIR               Optional persistent mirror dir (e.g. /content/drive/MyDrive/llm-loop-fix/wp13_g2)
  BASE_MODEL_DIR          Immutable BF16 base HF checkpoint directory
  WP09_PATCH_DIR          WP09 validated patch dir (mutually exclusive with EDITED_MODEL_DIR)
  EDITED_MODEL_DIR        Edited HF checkpoint dir (mutually exclusive with WP09_PATCH_DIR)
  BASE_GGUF               Source immutable GGUF path (e.g. Q4_K_M or Q6_K)
  BF16_CONFIRM_REPORT     Confirmed BF16 WP07 confirmation report JSON
  BF16_CONFIRM_RUN        Prior BF16 confirmation run.json (excluded for disjointness)
  DATASET_TASK            gsm8k | deepmath | polaris (default: gsm8k)
  SERVER_URL              llama-server base URL (default: http://127.0.0.1:1337)
  MANAGE_LLAMA_SERVER     0 = external server (default), 1 = start/stop via run_llama_server_colab.sh
  LLAMA_BACKEND_VERSION   Backend version recorded in manifests (default: llama.cpp-local)
  CONTROL_VECTOR_PATH        Optional runtime control_vector.gguf forwarded only to eval-patched
  CONTROL_VECTOR_SCALE       Control vector scale for eval-patched (default: 1.0)
  CONTROL_VECTOR_LAYER_START Optional inclusive 1-based start layer for --control-vector-layer-range
  CONTROL_VECTOR_LAYER_END   Optional inclusive 1-based end layer for --control-vector-layer-range
EOF
  [[ -n "$ACTION" ]] && exit 0 || exit 2
fi

PYTHON_BIN="${PYTHON_BIN:-python3}"
RUN_DIR="${RUN_DIR:-/content/wp13_g2_run}"
DRIVE_DIR="${DRIVE_DIR:-}"

BASE_MODEL_DIR="${BASE_MODEL_DIR:-}"
WP09_PATCH_DIR="${WP09_PATCH_DIR:-}"
EDITED_MODEL_DIR="${EDITED_MODEL_DIR:-}"
MANIFEST_PATH="${MANIFEST_PATH:-}"
RUN_QUANT_AUDIT="${RUN_QUANT_AUDIT:-0}"
QUANT_AUDIT_FORMATS="${QUANT_AUDIT_FORMATS:-}"

BASE_GGUF="${BASE_GGUF:-}"
PATCHED_GGUF="${PATCHED_GGUF:-$RUN_DIR/models/patched_q8_pinned.gguf}"
PROMOTE_DTYPE="${PROMOTE_DTYPE:-auto_q8_0}"

BF16_CONFIRM_REPORT="${BF16_CONFIRM_REPORT:-}"
BF16_CONFIRM_RUN="${BF16_CONFIRM_RUN:-}"
CVEC_ARCHITECTURE="${CVEC_ARCHITECTURE:-qwen35}"
CVEC_COMBINE_MODE="${CVEC_COMBINE_MODE:-alpha_weighted}"
CVEC_MODEL_HINT="${CVEC_MODEL_HINT:-}"
EXPECTED_HIDDEN_SIZE="${EXPECTED_HIDDEN_SIZE:-}"

DATASET_TASK="${DATASET_TASK:-gsm8k}"
DATASET_JSONL="${DATASET_JSONL:-}"
DIAG_COUNT="${DIAG_COUNT:-1}"
DEV_COUNT="${DEV_COUNT:-1}"
CONF_COUNT="${CONF_COUNT:-32}"
SAMPLES_PER_ITEM="${SAMPLES_PER_ITEM:-2}"
SPLIT_SEED="${SPLIT_SEED:-99}"
MAX_NEW_TOKENS="${MAX_NEW_TOKENS:-32768}"
MAX_MODEL_LEN="${MAX_MODEL_LEN:-34816}"
QUANT_DTYPE="${QUANT_DTYPE:-q4_k_m}"
QUANT_FORMAT_LABEL="${QUANT_FORMAT_LABEL:-q4_k_m_q8_0_pinned}"
CLEAN_PROFILE="${CLEAN_PROFILE:-v2_greedy_nothink}"
EXCLUDE_RUN_MANIFESTS="${EXCLUDE_RUN_MANIFESTS:-}"
ALLOW_UNPINNED_CHAT_TEMPLATE="${ALLOW_UNPINNED_CHAT_TEMPLATE:-0}"
EXPECTED_EOS_TOKEN_IDS="${EXPECTED_EOS_TOKEN_IDS:-auto}"
MODEL_REPO="${MODEL_REPO:-}"
MODEL_REVISION="${MODEL_REVISION:-}"

SERVER_URL="${SERVER_URL:-http://127.0.0.1:1337}"
MANAGE_LLAMA_SERVER="${MANAGE_LLAMA_SERVER:-0}"
LLAMA_SERVER_SCRIPT="${LLAMA_SERVER_SCRIPT:-$REPO_ROOT/scripts/run_llama_server_colab.sh}"
LLAMA_BACKEND_VERSION="${LLAMA_BACKEND_VERSION:-llama.cpp-local}"
EXPECTED_MIN_CTX="${EXPECTED_MIN_CTX:-$MAX_MODEL_LEN}"
ADMIT_TIMEOUT_SECONDS="${ADMIT_TIMEOUT_SECONDS:-15}"
GEN_TIMEOUT_SECONDS="${GEN_TIMEOUT_SECONDS:-1200}"
PPL_TIMEOUT_SECONDS="${PPL_TIMEOUT_SECONDS:-120}"
BASE_CANDIDATE_ID="${BASE_CANDIDATE_ID:-q4_base}"
PATCHED_CANDIDATE_ID="${PATCHED_CANDIDATE_ID:-q4_pinned_q8}"
WHITESPACE_TOKEN_IDS="${WHITESPACE_TOKEN_IDS:-}"
TAIL_MIN_RUN_TOKENS="${TAIL_MIN_RUN_TOKENS:-12}"
CONTROL_VECTOR_PATH="${CONTROL_VECTOR_PATH:-}"
CONTROL_VECTOR_SCALE="${CONTROL_VECTOR_SCALE:-1.0}"
CONTROL_VECTOR_LAYER_START="${CONTROL_VECTOR_LAYER_START:-}"
CONTROL_VECTOR_LAYER_END="${CONTROL_VECTOR_LAYER_END:-}"

EVAL_ENVELOPE="${EVAL_ENVELOPE:-profile}"
MIN_PROBLEMS="${MIN_PROBLEMS:-$CONF_COUNT}"
MIN_BF16_RETENTION="${MIN_BF16_RETENTION:-0.95}"
MAX_P_VALUE="${MAX_P_VALUE:-0.05}"
MAX_CLEAN_PPL_RATIO="${MAX_CLEAN_PPL_RATIO:-1.03}"
MIN_BACKTRACK_REDUCTION="${MIN_BACKTRACK_REDUCTION:-}"
PERMUTATION_REPLICATES="${PERMUTATION_REPLICATES:-}"
ALLOW_UNAVAILABLE_TAIL_HEALTH="${ALLOW_UNAVAILABLE_TAIL_HEALTH:-0}"

# Derived artifact paths inside RUN_DIR
SPEC_JSON="$RUN_DIR/functional_patch_spec.json"
QUANT_RECIPE_JSON="$RUN_DIR/quantization_recipe.json"
PATCH_RECEIPT_JSON="$RUN_DIR/gguf_patch_apply_receipt.json"
CVEC_DIR="$RUN_DIR/cvec_bundle"
CVEC_MANIFEST_JSON="$CVEC_DIR/cvec_manifest.json"
QUANT_SPLITS_DIR="$RUN_DIR/quant_splits"
SPLITS_RECEIPT_JSON="$QUANT_SPLITS_DIR/splits_receipt.json"
CLEAN_SPLIT_DIR="$RUN_DIR/clean_split"
CLEAN_RECEIPT_JSON="$CLEAN_SPLIT_DIR/clean_corpus_receipt.json"
G2_REPORT_JSON="$RUN_DIR/wp13_gate_g2_report.json"

log() {
  printf '[wp13-g2 %s] %s\n' "$(date -u +'%Y-%m-%dT%H:%M:%SZ')" "$*"
}

die() {
  printf '[wp13-g2 ERROR] %s\n' "$*" >&2
  exit 1
}

validate_enum() {
  local name="$1" val="$2" allowed="$3"
  case "|${allowed}|" in
    *"|${val}|"*) return 0 ;;
    *) die "Invalid ${name}='${val}' (expected one of: ${allowed})" ;;
  esac
}

validate_config() {
  validate_enum "DATASET_TASK" "$DATASET_TASK" "gsm8k|deepmath|polaris"
  validate_enum "PROMOTE_DTYPE" "$PROMOTE_DTYPE" "auto_q8_0|q8_0|bf16|f16|f32|keep"
  validate_enum "MANAGE_LLAMA_SERVER" "$MANAGE_LLAMA_SERVER" "0|1"
  validate_enum "RUN_QUANT_AUDIT" "$RUN_QUANT_AUDIT" "0|1"
  validate_enum "EVAL_ENVELOPE" "$EVAL_ENVELOPE" "profile|strict"
  validate_enum "ALLOW_UNPINNED_CHAT_TEMPLATE" "$ALLOW_UNPINNED_CHAT_TEMPLATE" "0|1"
  validate_enum "ALLOW_UNAVAILABLE_TAIL_HEALTH" "$ALLOW_UNAVAILABLE_TAIL_HEALTH" "0|1"
  validate_enum "CVEC_COMBINE_MODE" "$CVEC_COMBINE_MODE" "alpha_weighted|equal_weight|first_target"
  if [[ -n "$WP09_PATCH_DIR" && -n "$EDITED_MODEL_DIR" ]]; then
    die "WP09_PATCH_DIR and EDITED_MODEL_DIR are mutually exclusive; set only one"
  fi
  local cvec_scale_re='^-?([0-9]+(\.[0-9]+)?|\.[0-9]+)$'
  if [[ ! "$CONTROL_VECTOR_SCALE" =~ $cvec_scale_re ]]; then
    die "Invalid CONTROL_VECTOR_SCALE='${CONTROL_VECTOR_SCALE}' (expected finite decimal number)"
  fi
  if [[ -n "$CONTROL_VECTOR_LAYER_START" || -n "$CONTROL_VECTOR_LAYER_END" ]]; then
    if [[ -z "$CONTROL_VECTOR_LAYER_START" || -z "$CONTROL_VECTOR_LAYER_END" ]]; then
      die "Both CONTROL_VECTOR_LAYER_START and CONTROL_VECTOR_LAYER_END must be set together"
    fi
    local nonneg_int_re='^[0-9]+$'
    if [[ ! "$CONTROL_VECTOR_LAYER_START" =~ $nonneg_int_re || ! "$CONTROL_VECTOR_LAYER_END" =~ $nonneg_int_re ]]; then
      die "CONTROL_VECTOR_LAYER_START and CONTROL_VECTOR_LAYER_END must be non-negative integers (got '${CONTROL_VECTOR_LAYER_START}', '${CONTROL_VECTOR_LAYER_END}')"
    fi
    if (( 10#$CONTROL_VECTOR_LAYER_START > 10#$CONTROL_VECTOR_LAYER_END )); then
      die "CONTROL_VECTOR_LAYER_START (${CONTROL_VECTOR_LAYER_START}) must be <= CONTROL_VECTOR_LAYER_END (${CONTROL_VECTOR_LAYER_END})"
    fi
  fi
}

run_cli() {
  PYTHONPATH="${REPO_ROOT}/src${PYTHONPATH:+:${PYTHONPATH}}" "$PYTHON_BIN" -m llm_loop_fix.cli "$@"
}

json_field() {
  local path="$1" dotted="$2"
  "$PYTHON_BIN" - "$path" "$dotted" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
cur = data
for part in sys.argv[2].split("."):
    if isinstance(cur, dict) and part in cur:
        cur = cur[part]
    else:
        sys.exit(1)
if cur is None:
    sys.exit(1)
print(cur)
PY
}

resolve_receipt_artifact() {
  # Prints 4 tab-separated fields: run_path, run_sha256, prompts_path, prompts_sha256
  local receipt_path="$1" key_path="$2"
  "$PYTHON_BIN" - "$receipt_path" "$key_path" <<'PY'
import json, pathlib, sys
receipt = pathlib.Path(sys.argv[1])
data = json.load(open(receipt, encoding="utf-8"))
node = data
for part in sys.argv[2].split("."):
    if not isinstance(node, dict) or part not in node:
        raise SystemExit(f"Missing key {sys.argv[2]!r} in {receipt}")
    node = node[part]
for req in ("run_path", "run_sha256", "prompts_path", "prompts_sha256"):
    if req not in node or not node[req]:
        raise SystemExit(f"Missing {req!r} under {sys.argv[2]!r} in {receipt}")

def _resolve(raw: str) -> str:
    p = pathlib.Path(raw)
    if p.is_absolute() or p.exists():
        return str(p)
    cand = receipt.parent / p
    return str(cand if cand.exists() else p)

print("\t".join([
    _resolve(str(node["run_path"])),
    str(node["run_sha256"]),
    _resolve(str(node["prompts_path"])),
    str(node["prompts_sha256"]),
]))
PY
}

detect_hidden_size() {
  if [[ -n "$EXPECTED_HIDDEN_SIZE" ]]; then
    echo "$EXPECTED_HIDDEN_SIZE"
    return 0
  fi
  if [[ -n "$BASE_MODEL_DIR" && -f "$BASE_MODEL_DIR/config.json" ]]; then
    "$PYTHON_BIN" - "$BASE_MODEL_DIR/config.json" <<'PY' || true
import json, sys
cfg = json.load(open(sys.argv[1], encoding="utf-8"))
val = cfg.get("hidden_size")
if val is None and isinstance(cfg.get("text_config"), dict):
    val = cfg["text_config"].get("hidden_size")
if isinstance(val, int) and val > 0:
    print(val)
PY
  fi
}

detect_whitespace_token_ids() {
  if [[ -n "$WHITESPACE_TOKEN_IDS" ]]; then
    echo "$WHITESPACE_TOKEN_IDS"
    return 0
  fi
  if [[ -n "$BASE_MODEL_DIR" && -d "$BASE_MODEL_DIR" ]]; then
    "$PYTHON_BIN" - "$BASE_MODEL_DIR" <<'PY' 2>/dev/null || true
import sys
try:
    from transformers import AutoTokenizer
except Exception:
    raise SystemExit(0)
tok = AutoTokenizer.from_pretrained(sys.argv[1], trust_remote_code=False)
ids = [tid for tid in range(len(tok)) if tok.decode([tid]).strip() == "" and tok.decode([tid]) != ""]
if ids:
    print(",".join(str(i) for i in ids[:128]))
PY
  fi
}

parse_server_host_port() {
  "$PYTHON_BIN" - "$SERVER_URL" <<'PY'
import sys
from urllib.parse import urlparse
u = urlparse(sys.argv[1])
host = u.hostname or "127.0.0.1"
port = u.port or (443 if u.scheme == "https" else 80)
print(f"{host}\t{port}")
PY
}

do_hydrate() {
  mkdir -p "$RUN_DIR"
  if [[ -z "$DRIVE_DIR" ]]; then
    log "hydrate: DRIVE_DIR unset; skipping"
    return 0
  fi
  if [[ ! -d "$DRIVE_DIR" ]]; then
    log "hydrate: DRIVE_DIR does not exist yet ($DRIVE_DIR); skipping"
    return 0
  fi
  log "hydrate: $DRIVE_DIR -> $RUN_DIR"
  run_cli sync-checkpoints \
    --local-dir "$RUN_DIR" \
    --mirror-dir "$DRIVE_DIR" \
    --direction hydrate \
    --receipt-out "$RUN_DIR/sync_hydrate_receipt.json"
}

do_mirror() {
  mkdir -p "$RUN_DIR"
  if [[ -z "$DRIVE_DIR" ]]; then
    log "mirror: DRIVE_DIR unset; skipping"
    return 0
  fi
  mkdir -p "$DRIVE_DIR"
  log "mirror: $RUN_DIR -> $DRIVE_DIR (models/*.gguf excluded; cvec_bundle + receipts preserved)"
  run_cli sync-checkpoints \
    --local-dir "$RUN_DIR" \
    --mirror-dir "$DRIVE_DIR" \
    --direction mirror \
    --receipt-out "$RUN_DIR/sync_mirror_receipt.json"
}

maybe_mirror() {
  if [[ -n "$DRIVE_DIR" ]]; then
    do_mirror
  fi
}

do_extract() {
  mkdir -p "$RUN_DIR"
  [[ -n "$BASE_MODEL_DIR" && -d "$BASE_MODEL_DIR" ]] || die "BASE_MODEL_DIR must point to an existing base checkpoint directory"
  if [[ -z "$WP09_PATCH_DIR" && -z "$EDITED_MODEL_DIR" ]]; then
    die "Set either WP09_PATCH_DIR or EDITED_MODEL_DIR for extract"
  fi
  if [[ -f "$SPEC_JSON" ]]; then
    local existing_sha
    existing_sha="$(json_field "$SPEC_JSON" "spec_sha256" 2>/dev/null || true)"
    if [[ -n "$existing_sha" ]]; then
      log "extract: reusing existing $SPEC_JSON (spec_sha256=${existing_sha:0:12}...)"
    else
      rm -f "$SPEC_JSON"
    fi
  fi
  if [[ ! -f "$SPEC_JSON" ]]; then
    local cmd=(extract-functional-patch --base-model-dir "$BASE_MODEL_DIR" --output-json "$SPEC_JSON")
    if [[ -n "$WP09_PATCH_DIR" ]]; then
      cmd+=(--patch-dir "$WP09_PATCH_DIR")
    else
      cmd+=(--edited-model-dir "$EDITED_MODEL_DIR")
    fi
    [[ -n "$MANIFEST_PATH" ]] && cmd+=(--manifest-path "$MANIFEST_PATH")
    log "extract: running extract-functional-patch -> $SPEC_JSON"
    run_cli "${cmd[@]}"
  fi
  if [[ "$RUN_QUANT_AUDIT" == "1" && ! -f "$QUANT_RECIPE_JSON" ]]; then
    local acmd=(audit-quant-survival --base-model-dir "$BASE_MODEL_DIR" --output-json "$QUANT_RECIPE_JSON")
    if [[ -n "$WP09_PATCH_DIR" ]]; then
      acmd+=(--patch-dir "$WP09_PATCH_DIR")
    else
      acmd+=(--edited-model-dir "$EDITED_MODEL_DIR")
    fi
    [[ -n "$MANIFEST_PATH" ]] && acmd+=(--manifest-path "$MANIFEST_PATH")
    [[ -n "$QUANT_AUDIT_FORMATS" ]] && acmd+=(--formats "$QUANT_AUDIT_FORMATS")
    log "extract: running audit-quant-survival -> $QUANT_RECIPE_JSON"
    run_cli "${acmd[@]}"
  fi
  maybe_mirror
}

do_patch_gguf() {
  mkdir -p "$RUN_DIR" "$(dirname "$PATCHED_GGUF")"
  [[ -n "$BASE_GGUF" && -f "$BASE_GGUF" ]] || die "BASE_GGUF must point to an existing immutable GGUF file"
  [[ -f "$SPEC_JSON" ]] || die "Missing $SPEC_JSON; run 'extract' first"
  local spec_sha
  spec_sha="$(json_field "$SPEC_JSON" "spec_sha256")" || die "Failed to read spec_sha256 from $SPEC_JSON"

  if [[ -f "$PATCHED_GGUF" && -f "$PATCH_RECEIPT_JSON" ]]; then
    local rec_spec rec_mode
    rec_spec="$(json_field "$PATCH_RECEIPT_JSON" "functional_spec_sha256" 2>/dev/null || true)"
    rec_mode="$(json_field "$PATCH_RECEIPT_JSON" "promote_dtype" 2>/dev/null || true)"
    if [[ "$rec_spec" == "$spec_sha" && "$rec_mode" == "$PROMOTE_DTYPE" ]]; then
      log "patch-gguf: reusing verified $PATCHED_GGUF (spec_sha256=${spec_sha:0:12}..., promote_dtype=$PROMOTE_DTYPE)"
      return 0
    fi
    die "Existing $PATCHED_GGUF / $PATCH_RECEIPT_JSON mismatches current spec or promote_dtype; remove stale file before re-patching"
  fi
  if [[ -e "$PATCHED_GGUF" ]]; then
    die "PATCHED_GGUF already exists without matching receipt: $PATCHED_GGUF"
  fi

  log "patch-gguf: applying $SPEC_JSON -> $PATCHED_GGUF (promote_dtype=$PROMOTE_DTYPE)"
  run_cli apply-gguf-patch \
    --input-gguf "$BASE_GGUF" \
    --functional-patch-spec "$SPEC_JSON" \
    --expected-spec-sha256 "$spec_sha" \
    --promote-dtype "$PROMOTE_DTYPE" \
    --output-gguf "$PATCHED_GGUF" \
    --receipt-out "$PATCH_RECEIPT_JSON"
  maybe_mirror
}

do_export_cvec() {
  mkdir -p "$RUN_DIR"
  [[ -f "$SPEC_JSON" ]] || die "Missing $SPEC_JSON; run 'extract' first"
  local spec_sha hidden_size
  spec_sha="$(json_field "$SPEC_JSON" "spec_sha256")" || die "Failed to read spec_sha256 from $SPEC_JSON"
  hidden_size="$(detect_hidden_size)"

  if [[ -f "$CVEC_MANIFEST_JSON" ]]; then
    local existing_spec
    existing_spec="$(json_field "$CVEC_MANIFEST_JSON" "source_functional_patch_spec_sha256" 2>/dev/null || true)"
    if [[ "$existing_spec" == "$spec_sha" ]]; then
      log "export-cvec: reusing existing $CVEC_DIR (spec_sha256=${spec_sha:0:12}...)"
    else
      die "Existing $CVEC_DIR mismatches current spec_sha256; remove stale directory before re-exporting"
    fi
  else
    [[ ! -e "$CVEC_DIR" ]] || die "CVEC_DIR exists without cvec_manifest.json: $CVEC_DIR"
    local ecmd=(
      export-cvec
      --functional-patch-spec "$SPEC_JSON"
      --expected-spec-sha256 "$spec_sha"
      --output-dir "$CVEC_DIR"
      --architecture "$CVEC_ARCHITECTURE"
      --combine-mode "$CVEC_COMBINE_MODE"
    )
    [[ -n "$CVEC_MODEL_HINT" ]] && ecmd+=(--model-hint "$CVEC_MODEL_HINT")
    [[ -n "$hidden_size" ]] && ecmd+=(--expected-hidden-size "$hidden_size")
    if [[ -n "$BF16_CONFIRM_REPORT" ]]; then
      [[ -f "$BF16_CONFIRM_REPORT" ]] || die "BF16_CONFIRM_REPORT not found: $BF16_CONFIRM_REPORT"
      local bf16_sha
      bf16_sha="$(json_field "$BF16_CONFIRM_REPORT" "report_sha256")" || die "Missing report_sha256 in $BF16_CONFIRM_REPORT"
      ecmd+=(--confirmation-report "$BF16_CONFIRM_REPORT" --expected-confirmation-report-sha256 "$bf16_sha")
    fi
    log "export-cvec: exporting control vectors -> $CVEC_DIR"
    run_cli "${ecmd[@]}"
  fi

  local manifest_sha
  manifest_sha="$(json_field "$CVEC_MANIFEST_JSON" "manifest_sha256")" || die "Missing manifest_sha256 in $CVEC_MANIFEST_JSON"
  local vcmd=(
    verify-cvec
    --cvec-dir "$CVEC_DIR"
    --expected-manifest-sha256 "$manifest_sha"
    --trusted-functional-patch-spec "$SPEC_JSON"
    --expected-spec-sha256 "$spec_sha"
  )
  [[ -n "$hidden_size" ]] && vcmd+=(--expected-hidden-size "$hidden_size")
  log "export-cvec: verifying $CVEC_DIR (manifest_sha256=${manifest_sha:0:12}...)"
  run_cli "${vcmd[@]}"
  maybe_mirror
}

do_prepare() {
  mkdir -p "$RUN_DIR"
  [[ -n "$BASE_MODEL_DIR" && -d "$BASE_MODEL_DIR" ]] || die "BASE_MODEL_DIR must point to an existing local tokenizer/checkpoint directory"

  if [[ -f "$SPLITS_RECEIPT_JSON" ]]; then
    log "prepare: reusing existing $SPLITS_RECEIPT_JSON"
  else
    local ds_jsonl="$DATASET_JSONL"
    if [[ -z "$ds_jsonl" ]]; then
      mkdir -p "$RUN_DIR/datasets"
      ds_jsonl="$RUN_DIR/datasets/${DATASET_TASK}.jsonl"
    fi
    if [[ ! -f "$ds_jsonl" ]]; then
      case "$DATASET_TASK" in
        gsm8k)
          log "prepare: exporting MIT GSM8K train JSONL -> $ds_jsonl"
          run_cli export-gsm8k --split train --output-jsonl "$ds_jsonl"
          ;;
        deepmath)
          log "prepare: exporting MIT DeepMath-103K JSONL -> $ds_jsonl"
          run_cli export-deepmath --output-jsonl "$ds_jsonl"
          ;;
        polaris)
          log "prepare: exporting Apache-2.0 Polaris JSONL -> $ds_jsonl"
          run_cli export-polaris --output-jsonl "$ds_jsonl"
          ;;
      esac
    fi

    local pcmd=()
    case "$DATASET_TASK" in
      gsm8k) pcmd=(prepare-gsm8k --mode train-splits) ;;
      deepmath) pcmd=(prepare-deepmath) ;;
      polaris) pcmd=(prepare-polaris) ;;
    esac
    pcmd+=(
      --input-jsonl "$ds_jsonl"
      --output-dir "$QUANT_SPLITS_DIR"
      --tokenizer "$BASE_MODEL_DIR"
      --diagnostic-count "$DIAG_COUNT"
      --development-count "$DEV_COUNT"
      --confirmation-count "$CONF_COUNT"
      --samples-per-item "$SAMPLES_PER_ITEM"
      --seed "$SPLIT_SEED"
      --backend llama_server
      --backend-version "$LLAMA_BACKEND_VERSION"
      --dtype "$QUANT_DTYPE"
      --max-new-tokens "$MAX_NEW_TOKENS"
      --max-model-len "$MAX_MODEL_LEN"
      --expected-eos-token-ids "$EXPECTED_EOS_TOKEN_IDS"
    )
    [[ "$ALLOW_UNPINNED_CHAT_TEMPLATE" == "1" ]] && pcmd+=(--allow-unpinned-chat-template)
    [[ -n "$MODEL_REPO" ]] && pcmd+=(--model-repo "$MODEL_REPO")
    [[ -n "$MODEL_REVISION" ]] && pcmd+=(--model-revision "$MODEL_REVISION")
    if [[ -n "$BF16_CONFIRM_RUN" ]]; then
      [[ -f "$BF16_CONFIRM_RUN" ]] || die "BF16_CONFIRM_RUN not found: $BF16_CONFIRM_RUN"
      pcmd+=(--exclude-run-manifest "$BF16_CONFIRM_RUN")
    fi
    if [[ -n "$EXCLUDE_RUN_MANIFESTS" ]]; then
      local IFS=,
      local ex
      for ex in $EXCLUDE_RUN_MANIFESTS; do
        [[ -n "$ex" ]] || continue
        [[ -f "$ex" ]] || die "Excluded run manifest not found: $ex"
        pcmd+=(--exclude-run-manifest "$ex")
      done
    fi
    log "prepare: freezing disjoint llama_server splits ($DATASET_TASK, conf=$CONF_COUNT, seed=$SPLIT_SEED) -> $QUANT_SPLITS_DIR"
    run_cli "${pcmd[@]}"
  fi

  if [[ -f "$CLEAN_RECEIPT_JSON" ]]; then
    log "prepare: reusing existing $CLEAN_RECEIPT_JSON"
  else
    local ccmd=(
      prepare-clean-corpus
      --builtin-mit-corpus
      --clean-profile "$CLEAN_PROFILE"
      --output-dir "$CLEAN_SPLIT_DIR"
      --tokenizer "$BASE_MODEL_DIR"
      --backend llama_server
      --backend-version "$LLAMA_BACKEND_VERSION"
      --dtype "$QUANT_DTYPE"
      --max-model-len "$MAX_MODEL_LEN"
      --expected-eos-token-ids "$EXPECTED_EOS_TOKEN_IDS"
    )
    [[ "$ALLOW_UNPINNED_CHAT_TEMPLATE" == "1" ]] && ccmd+=(--allow-unpinned-chat-template)
    [[ -n "$MODEL_REPO" ]] && ccmd+=(--model-repo "$MODEL_REPO")
    [[ -n "$MODEL_REVISION" ]] && ccmd+=(--model-revision "$MODEL_REVISION")
    log "prepare: freezing built-in MIT clean preservation corpus -> $CLEAN_SPLIT_DIR"
    run_cli "${ccmd[@]}"
  fi
  maybe_mirror
}

_EVAL_ARM_CLEANUP_ACTIVE=0
_EVAL_ARM_MANAGED=0
_EVAL_ARM_PID_FILE=""
_EVAL_ARM_PORT=""
_EVAL_ARM_LOG=""

snapshot_server_log_for_sync() {
  local src_log="$1"
  if [[ -n "$src_log" && -f "$src_log" && ! -L "$src_log" && ! -L "${src_log}.txt" ]]; then
    cp -f "$src_log" "${src_log}.txt" 2>/dev/null || true
  fi
}

_eval_arm_cleanup() {
  local swallow_mirror_err="${1:-0}"
  if [[ "$_EVAL_ARM_CLEANUP_ACTIVE" != "1" ]]; then
    return 0
  fi
  _EVAL_ARM_CLEANUP_ACTIVE=0
  if [[ "$_EVAL_ARM_MANAGED" == "1" ]]; then
    LLAMA_PID_FILE="$_EVAL_ARM_PID_FILE" LLAMA_PORT="$_EVAL_ARM_PORT" \
      bash "$LLAMA_SERVER_SCRIPT" stop || true
  fi
  snapshot_server_log_for_sync "$_EVAL_ARM_LOG"
  if [[ "$swallow_mirror_err" == "1" ]]; then
    maybe_mirror || true
  else
    maybe_mirror
  fi
}

_eval_arm_exit_trap() {
  local rc=$?
  _eval_arm_cleanup 1
  return "$rc"
}

eval_arm() {
  local cand="$1" gguf_path="$2" cvec_path="${3:-}" cvec_scale="${4:-$CONTROL_VECTOR_SCALE}"
  local cvec_layer_start="${5:-}" cvec_layer_end="${6:-}"
  mkdir -p "$RUN_DIR"
  [[ -f "$SPLITS_RECEIPT_JSON" ]] || die "Missing $SPLITS_RECEIPT_JSON; run 'prepare' first"
  [[ -f "$CLEAN_RECEIPT_JSON" ]] || die "Missing $CLEAN_RECEIPT_JSON; run 'prepare' first"

  local q_run q_run_sha q_ctx q_ctx_sha
  IFS=$'\t' read -r q_run q_run_sha q_ctx q_ctx_sha < <(resolve_receipt_artifact "$SPLITS_RECEIPT_JSON" "artifacts.confirmation")
  local cln_run cln_run_sha cln_ctx cln_ctx_sha
  IFS=$'\t' read -r cln_run cln_run_sha cln_ctx cln_ctx_sha < <(resolve_receipt_artifact "$CLEAN_RECEIPT_JSON" "artifact")

  local srv_host="" srv_port=""
  _EVAL_ARM_MANAGED=0
  _EVAL_ARM_PID_FILE="$RUN_DIR/${cand}_llama_server.pid"
  _EVAL_ARM_PORT=""
  _EVAL_ARM_LOG="$RUN_DIR/${cand}_llama_server.log"
  _EVAL_ARM_CLEANUP_ACTIVE=1
  trap _eval_arm_exit_trap EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM

  if [[ "$MANAGE_LLAMA_SERVER" == "1" ]]; then
    [[ -n "$gguf_path" && -f "$gguf_path" ]] || die "GGUF file not found for managed llama-server ($cand): ${gguf_path:-<unset>}"
    [[ -f "$LLAMA_SERVER_SCRIPT" ]] || die "LLAMA_SERVER_SCRIPT not found: $LLAMA_SERVER_SCRIPT"
    if [[ -n "$cvec_path" && ! -f "$cvec_path" ]]; then
      die "CONTROL_VECTOR_PATH not found for managed llama-server ($cand): $cvec_path"
    fi
    IFS=$'\t' read -r srv_host srv_port < <(parse_server_host_port)
    _EVAL_ARM_PORT="$srv_port"
    if [[ -n "$cvec_path" ]]; then
      if [[ -n "$cvec_layer_start" && -n "$cvec_layer_end" ]]; then
        log "eval ($cand): starting managed llama-server on ${srv_host}:${srv_port} with $gguf_path (cvec=$cvec_path, scale=$cvec_scale, layers=${cvec_layer_start}..${cvec_layer_end})"
      else
        log "eval ($cand): starting managed llama-server on ${srv_host}:${srv_port} with $gguf_path (cvec=$cvec_path, scale=$cvec_scale)"
      fi
    else
      log "eval ($cand): starting managed llama-server on ${srv_host}:${srv_port} with $gguf_path"
    fi
    GGUF_PATH="$gguf_path" \
    MODEL_ALIAS="$cand" \
    LLAMA_HOST="$srv_host" \
    LLAMA_PORT="$srv_port" \
    CONTEXT_LEN="$MAX_MODEL_LEN" \
    SERVER_TIMEOUT="$GEN_TIMEOUT_SECONDS" \
    USE_MTP=0 \
    CONTROL_VECTOR_PATH="$cvec_path" \
    CONTROL_VECTOR_SCALE="$cvec_scale" \
    CONTROL_VECTOR_LAYER_START="$cvec_layer_start" \
    CONTROL_VECTOR_LAYER_END="$cvec_layer_end" \
    LLAMA_LOG="$_EVAL_ARM_LOG" \
    LLAMA_PID_FILE="$_EVAL_ARM_PID_FILE" \
      bash "$LLAMA_SERVER_SCRIPT" start
    _EVAL_ARM_MANAGED=1
  fi

  log "eval ($cand): 1/4 admit-llama-server ($SERVER_URL, min_ctx=$EXPECTED_MIN_CTX)"
  run_cli admit-llama-server \
    --server-url "$SERVER_URL" \
    --expected-min-ctx "$EXPECTED_MIN_CTX" \
    --reject-suspicious-embedded-template \
    --timeout-seconds "$ADMIT_TIMEOUT_SECONDS" \
    --output-json "$RUN_DIR/${cand}_admission.json"

  log "eval ($cand): 2/4 generate-gguf-records (resumable -> $RUN_DIR/${cand}_raw.jsonl)"
  run_cli generate-gguf-records \
    --run-manifest "$q_run" \
    --expected-run-sha256 "$q_run_sha" \
    --expected-prompt-contexts "$q_ctx" \
    --expected-prompt-contexts-sha256 "$q_ctx_sha" \
    --candidate-id "$cand" \
    --server-url "$SERVER_URL" \
    --backend-version "$LLAMA_BACKEND_VERSION" \
    --output-jsonl "$RUN_DIR/${cand}_raw.jsonl" \
    --telemetry-out "$RUN_DIR/${cand}_telemetry.json" \
    --timeout-seconds "$GEN_TIMEOUT_SECONDS"

  local ws_ids
  ws_ids="$(detect_whitespace_token_ids)"
  local gcmd=(
    grade-records
    --run-manifest "$q_run"
    --expected-run-sha256 "$q_run_sha"
    --expected-prompt-contexts "$q_ctx"
    --expected-prompt-contexts-sha256 "$q_ctx_sha"
    --candidate-id "$cand"
    --generations "$RUN_DIR/${cand}_raw.jsonl"
    --output-jsonl "$RUN_DIR/${cand}_graded.jsonl"
    --tail-min-run-tokens "$TAIL_MIN_RUN_TOKENS"
    --summary-out "$RUN_DIR/${cand}_grade_summary.json"
  )
  [[ -n "$ws_ids" ]] && gcmd+=(--whitespace-token-ids "$ws_ids")
  log "eval ($cand): 3/4 grade-records -> $RUN_DIR/${cand}_graded.jsonl"
  run_cli "${gcmd[@]}"

  log "eval ($cand): 4/4 measure-gguf-perplexity -> $RUN_DIR/${cand}_clean_ppl.json"
  run_cli measure-gguf-perplexity \
    --run-manifest "$cln_run" \
    --expected-run-sha256 "$cln_run_sha" \
    --expected-prompt-contexts "$cln_ctx" \
    --expected-prompt-contexts-sha256 "$cln_ctx_sha" \
    --server-url "$SERVER_URL" \
    --model-label "$cand" \
    --dtype "$QUANT_DTYPE" \
    --envelope "$EVAL_ENVELOPE" \
    --timeout-seconds "$PPL_TIMEOUT_SECONDS" \
    --output-json "$RUN_DIR/${cand}_clean_ppl.json"

  trap - EXIT INT TERM
  _eval_arm_cleanup 0
}

do_confirm() {
  mkdir -p "$RUN_DIR"
  [[ -n "$BF16_CONFIRM_REPORT" && -f "$BF16_CONFIRM_REPORT" ]] || die "BF16_CONFIRM_REPORT not found: ${BF16_CONFIRM_REPORT:-<unset>}"
  [[ -n "$BF16_CONFIRM_RUN" && -f "$BF16_CONFIRM_RUN" ]] || die "BF16_CONFIRM_RUN not found: ${BF16_CONFIRM_RUN:-<unset>}"
  [[ -f "$SPLITS_RECEIPT_JSON" ]] || die "Missing $SPLITS_RECEIPT_JSON; run 'prepare' first"

  local base_graded="$RUN_DIR/${BASE_CANDIDATE_ID}_graded.jsonl"
  local patched_graded="$RUN_DIR/${PATCHED_CANDIDATE_ID}_graded.jsonl"
  local base_ppl="$RUN_DIR/${BASE_CANDIDATE_ID}_clean_ppl.json"
  local patched_ppl="$RUN_DIR/${PATCHED_CANDIDATE_ID}_clean_ppl.json"
  [[ -f "$base_graded" ]] || die "Missing $base_graded; run 'eval-base' first"
  [[ -f "$patched_graded" ]] || die "Missing $patched_graded; run 'eval-patched' first"
  [[ -f "$base_ppl" ]] || die "Missing $base_ppl; run 'eval-base' first"
  [[ -f "$patched_ppl" ]] || die "Missing $patched_ppl; run 'eval-patched' first"

  local bf16_sha q_run q_run_sha q_ctx q_ctx_sha
  bf16_sha="$(json_field "$BF16_CONFIRM_REPORT" "report_sha256")" || die "Missing report_sha256 in $BF16_CONFIRM_REPORT"
  IFS=$'\t' read -r q_run q_run_sha q_ctx q_ctx_sha < <(resolve_receipt_artifact "$SPLITS_RECEIPT_JSON" "artifacts.confirmation")

  local cmd=(
    confirm-quant-survival
    --bf16-confirmation-report "$BF16_CONFIRM_REPORT"
    --expected-bf16-report-sha256 "$bf16_sha"
    --bf16-confirmation-run-manifest "$BF16_CONFIRM_RUN"
    --quant-confirmation-run-manifest "$q_run"
    --expected-quant-confirmation-run-sha256 "$q_run_sha"
    --quant-prompt-contexts "$q_ctx"
    --quant-prompt-contexts-sha256 "$q_ctx_sha"
    --quant-baseline-generations "$base_graded"
    --baseline-candidate-id "$BASE_CANDIDATE_ID"
    --quant-pinned-generations "$patched_graded"
    --pinned-candidate-id "$PATCHED_CANDIDATE_ID"
    --quant-format-label "$QUANT_FORMAT_LABEL"
    --baseline-clean-perplexity-json "$base_ppl"
    --candidate-clean-perplexity-json "$patched_ppl"
    --require-clean-perplexity
    --max-clean-perplexity-ratio "$MAX_CLEAN_PPL_RATIO"
    --min-problems "$MIN_PROBLEMS"
    --min-bf16-rescue-retention-ratio "$MIN_BF16_RETENTION"
    --max-permutation-p-value "$MAX_P_VALUE"
    --envelope "$EVAL_ENVELOPE"
    --output-json "$G2_REPORT_JSON"
  )
  [[ -n "$MIN_BACKTRACK_REDUCTION" ]] && cmd+=(--min-backtrack-reduction-fraction "$MIN_BACKTRACK_REDUCTION")
  [[ -n "$PERMUTATION_REPLICATES" ]] && cmd+=(--permutation-replicates "$PERMUTATION_REPLICATES")
  [[ "$ALLOW_UNAVAILABLE_TAIL_HEALTH" == "1" ]] && cmd+=(--allow-unavailable-tail-health)

  log "confirm: running confirm-quant-survival -> $G2_REPORT_JSON"
  run_cli "${cmd[@]}"

  local g2_sha g2_outcome cvec_sha
  g2_sha="$(json_field "$G2_REPORT_JSON" "report_sha256" 2>/dev/null || true)"
  g2_outcome="$(json_field "$G2_REPORT_JSON" "outcome" 2>/dev/null || true)"
  cvec_sha="$(json_field "$CVEC_MANIFEST_JSON" "manifest_sha256" 2>/dev/null || true)"

  log "confirm: outcome=${g2_outcome:-unknown} report_sha256=${g2_sha:-none}"
  echo ""
  echo "=== WP13 Gate G2 Artifact Handoff Summary ==="
  printf 'GATE_G2_REPORT="%s"\n' "$G2_REPORT_JSON"
  printf 'EXPECTED_G2_SHA256="%s"\n' "$g2_sha"
  if [[ -f "$PATCH_RECEIPT_JSON" ]]; then
    printf 'PATCH_RECEIPT="%s"\n' "$PATCH_RECEIPT_JSON"
  fi
  if [[ -f "$CVEC_MANIFEST_JSON" && -n "$cvec_sha" ]]; then
    printf 'CVEC_MANIFEST="%s"\n' "$CVEC_MANIFEST_JSON"
    printf 'EXPECTED_CVEC_SHA256="%s"\n' "$cvec_sha"
  fi
  maybe_mirror
}

do_status() {
  echo "=== WP13 Gate G2 Runner Status ==="
  echo "RUN_DIR             : $RUN_DIR"
  echo "DRIVE_DIR           : ${DRIVE_DIR:-<unset>}"
  echo "DATASET_TASK        : $DATASET_TASK (conf=$CONF_COUNT, seed=$SPLIT_SEED)"
  echo "SERVER_URL          : $SERVER_URL (manage=$MANAGE_LLAMA_SERVER, backend_ver=$LLAMA_BACKEND_VERSION)"
  for f in \
    "$SPEC_JSON" \
    "$PATCH_RECEIPT_JSON" \
    "$PATCHED_GGUF" \
    "$CVEC_MANIFEST_JSON" \
    "$SPLITS_RECEIPT_JSON" \
    "$CLEAN_RECEIPT_JSON" \
    "$RUN_DIR/${BASE_CANDIDATE_ID}_graded.jsonl" \
    "$RUN_DIR/${PATCHED_CANDIDATE_ID}_graded.jsonl" \
    "$G2_REPORT_JSON"; do
    if [[ -f "$f" ]]; then
      printf '  [PRESENT] %s\n' "$f"
    else
      printf '  [MISSING] %s\n' "$f"
    fi
  done
  if [[ -f "$G2_REPORT_JSON" ]]; then
    printf '  outcome=%s report_sha256=%s\n' \
      "$(json_field "$G2_REPORT_JSON" "outcome" 2>/dev/null || echo unknown)" \
      "$(json_field "$G2_REPORT_JSON" "report_sha256" 2>/dev/null || echo none)"
  fi
}

do_print_plan() {
  validate_config
  local cvec_layer_note=""
  if [[ -n "$CONTROL_VECTOR_LAYER_START" && -n "$CONTROL_VECTOR_LAYER_END" ]]; then
    cvec_layer_note=", layers=${CONTROL_VECTOR_LAYER_START}..${CONTROL_VECTOR_LAYER_END}"
  fi
  cat <<EOF
=== WP13 Gate G2 Execution Plan (dry-run) ===
REPO_ROOT             : $REPO_ROOT
RUN_DIR               : $RUN_DIR
DRIVE_DIR             : ${DRIVE_DIR:-<unset>}
BASE_MODEL_DIR        : ${BASE_MODEL_DIR:-<unset>}
PATCH_SOURCE          : ${WP09_PATCH_DIR:-${EDITED_MODEL_DIR:-<unset>}}
BASE_GGUF             : ${BASE_GGUF:-<unset>}
PATCHED_GGUF          : $PATCHED_GGUF (promote_dtype=$PROMOTE_DTYPE)
BF16_CONFIRM_REPORT   : ${BF16_CONFIRM_REPORT:-<unset>}
BF16_CONFIRM_RUN      : ${BF16_CONFIRM_RUN:-<unset>}
DATASET_TASK          : $DATASET_TASK (diag=$DIAG_COUNT, dev=$DEV_COUNT, conf=$CONF_COUNT, samples=$SAMPLES_PER_ITEM, seed=$SPLIT_SEED)
SERVER_URL            : $SERVER_URL (manage=$MANAGE_LLAMA_SERVER, backend_ver=$LLAMA_BACKEND_VERSION)
CANDIDATES            : base=$BASE_CANDIDATE_ID, patched=$PATCHED_CANDIDATE_ID
G2_REPORT_JSON        : $G2_REPORT_JSON
CVEC_MANIFEST_JSON    : $CVEC_MANIFEST_JSON
CONTROL_VECTOR        : ${CONTROL_VECTOR_PATH:-<unset>} (scale=${CONTROL_VECTOR_SCALE}${cvec_layer_note})
EOF
}

validate_config

case "$ACTION" in
  hydrate) do_hydrate ;;
  extract) do_extract ;;
  patch-gguf) do_patch_gguf ;;
  export-cvec) do_export_cvec ;;
  prepare) do_prepare ;;
  eval-base) eval_arm "$BASE_CANDIDATE_ID" "$BASE_GGUF" "" "$CONTROL_VECTOR_SCALE" "" "" ;;
  eval-patched) eval_arm "$PATCHED_CANDIDATE_ID" "$PATCHED_GGUF" "$CONTROL_VECTOR_PATH" "$CONTROL_VECTOR_SCALE" "$CONTROL_VECTOR_LAYER_START" "$CONTROL_VECTOR_LAYER_END" ;;
  confirm) do_confirm ;;
  mirror) do_mirror ;;
  status) do_status ;;
  print-plan) do_print_plan ;;
  all)
    do_hydrate
    do_extract
    do_patch_gguf
    do_export_cvec
    do_prepare
    eval_arm "$BASE_CANDIDATE_ID" "$BASE_GGUF" "" "$CONTROL_VECTOR_SCALE" "" ""
    eval_arm "$PATCHED_CANDIDATE_ID" "$PATCHED_GGUF" "$CONTROL_VECTOR_PATH" "$CONTROL_VECTOR_SCALE" "$CONTROL_VECTOR_LAYER_START" "$CONTROL_VECTOR_LAYER_END"
    do_confirm
    do_mirror
    ;;
  *)
    die "Unknown stage '$ACTION' (run '$0 --help' for usage)"
    ;;
esac
