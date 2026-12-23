#!/usr/bin/env bash
# WP14 helper: Build/cache static CUDA llama-server on Colab L4/A100 and launch with
# exact venim1103/opencode-llama-server flags (Q8_0 KV cache, flash-attn, optional MTP).
set -euo pipefail

ACTION="${1:-start}"
shift || true

LLAMA_CPP_DIR="${LLAMA_CPP_DIR:-/content/llama.cpp}"
LLAMA_BIN_LOCAL="${LLAMA_BIN_LOCAL:-/content/bin/llama-server}"
LLAMA_DRIVE_CACHE_DIR="${LLAMA_DRIVE_CACHE_DIR:-/content/drive/MyDrive/llm-loop-fix/bin}"
LLAMA_HOST="${LLAMA_HOST:-127.0.0.1}"
LLAMA_PORT="${LLAMA_PORT:-1337}"
MODEL_ALIAS="${MODEL_ALIAS:-coder-local}"
GGUF_PATH="${GGUF_PATH:-}"
CONTEXT_LEN="${CONTEXT_LEN:-212992}"
KV_CACHE="${KV_CACHE:-q8_0}"
N_GPU_LAYERS="${N_GPU_LAYERS:-999}"
USE_MTP="${USE_MTP:-1}"
SPEC_DRAFT_N_MAX="${SPEC_DRAFT_N_MAX:-3}"
SPEC_DRAFT_N_MIN="${SPEC_DRAFT_N_MIN:-1}"
CONTROL_VECTOR_PATH="${CONTROL_VECTOR_PATH:-}"
CONTROL_VECTOR_SCALE="${CONTROL_VECTOR_SCALE:-1.0}"
LLAMA_LOG="${LLAMA_LOG:-/content/llama_server.log}"
LLAMA_PID_FILE="${LLAMA_PID_FILE:-/content/llama_server.pid}"
SERVER_TIMEOUT="${SERVER_TIMEOUT:-1200}"

detect_cuda_arch() {
    if command -v nvidia-smi >/dev/null 2>&1; then
        local cap
        cap="$(nvidia-smi --query-gpu=compute_cap --format=csv,noheader | head -n 1 | tr -d ' .')"
        if [[ -n "$cap" ]]; then
            echo "$cap"
            return 0
        fi
    fi
    echo "89"
}

ensure_llama_server() {
    local arch cache_bin
    arch="$(detect_cuda_arch)"
    cache_bin="${LLAMA_DRIVE_CACHE_DIR}/llama-server-sm${arch}"

    if [[ -x "$LLAMA_BIN_LOCAL" ]]; then
        echo "[llama-server] Reusing local binary: $LLAMA_BIN_LOCAL"
        return 0
    fi

    mkdir -p "$(dirname "$LLAMA_BIN_LOCAL")"
    if [[ -x "$cache_bin" ]]; then
        echo "[llama-server] Restoring cached sm_${arch} binary from Drive: $cache_bin"
        cp "$cache_bin" "$LLAMA_BIN_LOCAL"
        chmod +x "$LLAMA_BIN_LOCAL"
        return 0
    fi

    echo "[llama-server] Building static CUDA llama-server for sm_${arch} (first run only; will cache to Drive)..."
    if [[ ! -d "$LLAMA_CPP_DIR/.git" ]]; then
        git clone --depth=1 https://github.com/ggml-org/llama.cpp.git "$LLAMA_CPP_DIR"
    fi
    cmake -S "$LLAMA_CPP_DIR" -B "$LLAMA_CPP_DIR/build-cuda" \
        -DGGML_CUDA=ON \
        -DCMAKE_CUDA_ARCHITECTURES="${arch}" \
        -DBUILD_SHARED_LIBS=OFF \
        -DLLAMA_BUILD_SERVER=ON \
        -DLLAMA_BUILD_TESTS=OFF \
        -DLLAMA_BUILD_EXAMPLES=OFF \
        -DLLAMA_CURL=OFF \
        -DCMAKE_BUILD_TYPE=Release
    cmake --build "$LLAMA_CPP_DIR/build-cuda" --target llama-server -j"$(nproc)"
    cp "$LLAMA_CPP_DIR/build-cuda/bin/llama-server" "$LLAMA_BIN_LOCAL"
    chmod +x "$LLAMA_BIN_LOCAL"

    if [[ -d "$(dirname "$LLAMA_DRIVE_CACHE_DIR")" ]]; then
        mkdir -p "$LLAMA_DRIVE_CACHE_DIR"
        cp "$LLAMA_BIN_LOCAL" "$cache_bin" || true
        echo "[llama-server] Cached sm_${arch} binary to Drive: $cache_bin"
    fi
}

stop_llama_server() {
    if [[ -f "$LLAMA_PID_FILE" ]]; then
        local pid
        pid="$(cat "$LLAMA_PID_FILE" || true)"
        if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
            echo "[llama-server] Stopping PID $pid..."
            kill "$pid" || true
            sleep 2
            kill -9 "$pid" 2>/dev/null || true
        fi
        rm -f "$LLAMA_PID_FILE"
    fi
    pkill -f "llama-server.*--port ${LLAMA_PORT}" 2>/dev/null || true
}

start_llama_server() {
    if [[ -z "$GGUF_PATH" || ! -f "$GGUF_PATH" ]]; then
        echo "ERROR: GGUF_PATH is missing or does not exist: ${GGUF_PATH:-<unset>}" >&2
        exit 1
    fi
    ensure_llama_server
    stop_llama_server

    local args=(
        -m "$GGUF_PATH"
        --alias "$MODEL_ALIAS"
        --host "$LLAMA_HOST"
        --port "$LLAMA_PORT"
        -ngl "$N_GPU_LAYERS"
        -t "$(nproc)"
        -c "$CONTEXT_LEN"
        -ctk "$KV_CACHE"
        -ctv "$KV_CACHE"
        --poll 0
        -np 1
        -fa on
        --jinja
        --timeout "$SERVER_TIMEOUT"
    )

    if [[ "$USE_MTP" == "1" ]]; then
        args+=(--spec-type draft-mtp --spec-draft-n-max "$SPEC_DRAFT_N_MAX" --spec-draft-n-min "$SPEC_DRAFT_N_MIN")
    fi

    if [[ -n "$CONTROL_VECTOR_PATH" ]]; then
        if [[ ! -f "$CONTROL_VECTOR_PATH" ]]; then
            echo "ERROR: CONTROL_VECTOR_PATH does not exist: $CONTROL_VECTOR_PATH" >&2
            exit 1
        fi
        args+=(--control-vector-scaled "${CONTROL_VECTOR_PATH}:${CONTROL_VECTOR_SCALE}")
    fi

    echo "[llama-server] Launching: $LLAMA_BIN_LOCAL ${args[*]}"
    nohup "$LLAMA_BIN_LOCAL" "${args[@]}" "$@" > "$LLAMA_LOG" 2>&1 &
    local pid=$!
    echo "$pid" > "$LLAMA_PID_FILE"

    echo "[llama-server] Waiting for http://${LLAMA_HOST}:${LLAMA_PORT}/health (PID=$pid)..."
    for _ in $(seq 1 180); do
        if ! kill -0 "$pid" 2>/dev/null; then
            echo "ERROR: llama-server exited prematurely. Last 40 lines of $LLAMA_LOG:" >&2
            tail -n 40 "$LLAMA_LOG" >&2 || true
            exit 1
        fi
        if curl -fsS "http://${LLAMA_HOST}:${LLAMA_PORT}/health" >/dev/null 2>&1; then
            echo "[llama-server] READY at http://${LLAMA_HOST}:${LLAMA_PORT} (PID=$pid)"
            return 0
        fi
        sleep 2
    done
    echo "ERROR: Timed out waiting for llama-server /health. Last 40 lines of $LLAMA_LOG:" >&2
    tail -n 40 "$LLAMA_LOG" >&2 || true
    exit 1
}

case "$ACTION" in
    ensure) ensure_llama_server ;;
    start) start_llama_server "$@" ;;
    stop) stop_llama_server ;;
    *)
        echo "Usage: $0 {ensure|start|stop} [extra llama-server args]" >&2
        exit 2
        ;;
esac
