#!/usr/bin/env bash
# WP14 helper: Build/cache static CUDA llama-server on Colab L4/A100 and launch with
# exact venim1103/opencode-llama-server flags (Q8_0 KV cache, flash-attn, optional MTP).
set -euo pipefail

ACTION="${1:-start}"
shift || true

LLAMA_CPP_DIR="${LLAMA_CPP_DIR:-/content/llama.cpp}"
LLAMA_BIN_LOCAL="${LLAMA_BIN_LOCAL:-/content/bin/llama-server}"
LLAMA_DRIVE_CACHE_DIR="${LLAMA_DRIVE_CACHE_DIR-/content/drive/MyDrive/llm-loop-fix/bin}"
LLAMA_DRIVE_MOUNT_ROOT="${LLAMA_DRIVE_MOUNT_ROOT-/content/drive/MyDrive}"
LLAMA_CUDA_SHIM_DIR="${LLAMA_CUDA_SHIM_DIR:-$(dirname "$LLAMA_BIN_LOCAL")/cuda-driver-shim}"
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
CONTROL_VECTOR_LAYER_START="${CONTROL_VECTOR_LAYER_START:-}"
CONTROL_VECTOR_LAYER_END="${CONTROL_VECTOR_LAYER_END:-}"
LLAMA_LOG="${LLAMA_LOG:-/content/llama_server.log}"
LLAMA_PID_FILE="${LLAMA_PID_FILE:-/content/llama_server.pid}"
SERVER_TIMEOUT="${SERVER_TIMEOUT:-1200}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

detect_cuda_arch() {
    if [[ -n "${CUDA_ARCH_OVERRIDE:-}" ]]; then
        echo "$CUDA_ARCH_OVERRIDE"
        return 0
    fi
    if command -v nvidia-smi >/dev/null 2>&1; then
        local cap
        cap="$(nvidia-smi --query-gpu=compute_cap --format=csv,noheader 2>/dev/null | head -n 1 | tr -d ' .')"
        if [[ -n "$cap" ]]; then
            echo "$cap"
            return 0
        fi
    fi
    echo "89"
}

detect_nproc() {
    if command -v nproc >/dev/null 2>&1; then
        nproc
    elif command -v getconf >/dev/null 2>&1; then
        getconf _NPROCESSORS_ONLN 2>/dev/null || echo "4"
    else
        echo "4"
    fi
}

detect_cuda_driver_lib() {
    if [[ -n "${CUDA_DRIVER_LIB_OVERRIDE:-}" ]]; then
        echo "$CUDA_DRIVER_LIB_OVERRIDE"
        return 0
    fi
    local cand
    for cand in \
        /usr/lib/x86_64-linux-gnu/libcuda.so \
        /usr/lib64/libcuda.so \
        /usr/local/nvidia/lib64/libcuda.so; do
        if [[ -e "$cand" ]]; then
            echo "$cand"
            return 0
        fi
    done

    # Docker/cloud GPU containers often mount libcuda.so.1 without an unversioned
    # libcuda.so symlink, causing CMake FindCUDAToolkit to omit CUDA::cuda_driver.
    local so1="${CUDA_DRIVER_SO1_OVERRIDE:-}"
    if [[ -z "$so1" ]] && command -v ldconfig >/dev/null 2>&1; then
        so1="$(ldconfig -p 2>/dev/null | awk '/libcuda\.so\.1[[:space:]]/{print $NF; exit}' || true)"
    fi
    if [[ -z "$so1" || ! -e "$so1" ]]; then
        for cand in \
            /usr/lib/x86_64-linux-gnu/libcuda.so.1 \
            /usr/lib64/libcuda.so.1 \
            /usr/local/nvidia/lib64/libcuda.so.1; do
            if [[ -e "$cand" ]]; then
                so1="$cand"
                break
            fi
        done
    fi
    if [[ -n "$so1" && -e "$so1" ]]; then
        mkdir -p "$LLAMA_CUDA_SHIM_DIR"
        ln -sf "$so1" "${LLAMA_CUDA_SHIM_DIR}/libcuda.so"
        echo "${LLAMA_CUDA_SHIM_DIR}/libcuda.so"
        return 0
    fi

    for cand in \
        /usr/local/cuda/lib64/stubs/libcuda.so \
        /usr/local/cuda/targets/x86_64-linux/lib/stubs/libcuda.so; do
        if [[ -e "$cand" ]]; then
            echo "$cand"
            return 0
        fi
    done
    return 0
}

CMAKE_ARGS=()
build_cmake_args() {
    local arch cuda_driver_lib
    arch="$(detect_cuda_arch)"
    cuda_driver_lib="$(detect_cuda_driver_lib)"
    CMAKE_ARGS=(
        -S "$LLAMA_CPP_DIR"
        -B "$LLAMA_CPP_DIR/build-cuda"
        -DGGML_CUDA=ON
        -DCMAKE_CUDA_ARCHITECTURES="${arch}"
        -DBUILD_SHARED_LIBS=OFF
        -DLLAMA_BUILD_SERVER=ON
        -DLLAMA_BUILD_TESTS=OFF
        -DLLAMA_BUILD_EXAMPLES=OFF
        -DLLAMA_CURL=OFF
        -DCMAKE_BUILD_TYPE=Release
    )
    if [[ -n "$cuda_driver_lib" ]]; then
        CMAKE_ARGS+=(
            -DCUDA_cuda_driver_LIBRARY="${cuda_driver_lib}"
            -DCMAKE_LIBRARY_PATH="$(dirname "${cuda_driver_lib}")"
        )
    fi
}

can_write_drive_cache() {
    local cache_dir mount_root
    cache_dir="${LLAMA_DRIVE_CACHE_DIR%/}"
    [[ -n "$cache_dir" ]] || return 1
    mount_root="${LLAMA_DRIVE_MOUNT_ROOT%/}"
    if [[ -n "$mount_root" && ( "$cache_dir" == "$mount_root" || "$cache_dir" == "${mount_root}/"* ) ]]; then
        if [[ -d "$mount_root" ]]; then
            return 0
        fi
        return 1
    fi
    if [[ -d "$cache_dir" || -d "$(dirname "$cache_dir")" ]]; then
        return 0
    fi
    return 1
}

ensure_llama_server() {
    local arch cache_dir cache_bin
    arch="$(detect_cuda_arch)"
    cache_dir="${LLAMA_DRIVE_CACHE_DIR%/}"
    cache_bin=""
    if [[ -n "$cache_dir" ]]; then
        cache_bin="${cache_dir}/llama-server-sm${arch}"
    fi

    if [[ -x "$LLAMA_BIN_LOCAL" ]]; then
        echo "[llama-server] Reusing local binary: $LLAMA_BIN_LOCAL"
        return 0
    fi

    mkdir -p "$(dirname "$LLAMA_BIN_LOCAL")"
    if [[ -n "$cache_bin" && -f "$cache_bin" ]]; then
        echo "[llama-server] Restoring cached sm_${arch} binary from Drive: $cache_bin"
        cp "$cache_bin" "$LLAMA_BIN_LOCAL"
        chmod +x "$LLAMA_BIN_LOCAL"
        return 0
    fi

    echo "[llama-server] Building static CUDA llama-server for sm_${arch} (first run only; will cache to Drive)..."
    if [[ ! -d "$LLAMA_CPP_DIR/.git" ]]; then
        git clone --depth=1 https://github.com/ggml-org/llama.cpp.git "$LLAMA_CPP_DIR"
    fi
    if [[ ! -x "$LLAMA_CPP_DIR/build-cuda/bin/llama-server" && -d "$LLAMA_CPP_DIR/build-cuda" ]]; then
        rm -rf "$LLAMA_CPP_DIR/build-cuda"
    fi
    build_cmake_args
    echo "[llama-server] CMake args: ${CMAKE_ARGS[*]}"
    cmake "${CMAKE_ARGS[@]}"
    cmake --build "$LLAMA_CPP_DIR/build-cuda" --target llama-server -j"$(detect_nproc)"
    cp "$LLAMA_CPP_DIR/build-cuda/bin/llama-server" "$LLAMA_BIN_LOCAL"
    chmod +x "$LLAMA_BIN_LOCAL"

    if [[ -n "$cache_bin" ]] && can_write_drive_cache; then
        if mkdir -p "$cache_dir" && cp "$LLAMA_BIN_LOCAL" "$cache_bin"; then
            echo "[llama-server] Cached sm_${arch} binary to Drive: $cache_bin"
        else
            echo "[llama-server] WARNING: failed to cache sm_${arch} binary to Drive: $cache_bin" >&2
        fi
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

SERVER_ARGS=()
build_server_args() {
    local check_files="${1:-1}"
    if [[ -z "$GGUF_PATH" ]] || [[ "$check_files" == "1" && ! -f "$GGUF_PATH" ]]; then
        echo "ERROR: GGUF_PATH is missing or does not exist: ${GGUF_PATH:-<unset>}" >&2
        exit 1
    fi

    SERVER_ARGS=(
        -m "$GGUF_PATH"
        --alias "$MODEL_ALIAS"
        --host "$LLAMA_HOST"
        --port "$LLAMA_PORT"
        -ngl "$N_GPU_LAYERS"
        -t "$(detect_nproc)"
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
        SERVER_ARGS+=(--spec-type draft-mtp --spec-draft-n-max "$SPEC_DRAFT_N_MAX" --spec-draft-n-min "$SPEC_DRAFT_N_MIN")
    fi

    if [[ -n "$CONTROL_VECTOR_PATH" ]]; then
        if [[ "$check_files" == "1" && ! -f "$CONTROL_VECTOR_PATH" ]]; then
            echo "ERROR: CONTROL_VECTOR_PATH does not exist: $CONTROL_VECTOR_PATH" >&2
            exit 1
        fi
        local cvec_scale_re='^-?([0-9]+(\.[0-9]+)?|\.[0-9]+)$'
        if [[ ! "$CONTROL_VECTOR_SCALE" =~ $cvec_scale_re ]]; then
            echo "ERROR: Invalid CONTROL_VECTOR_SCALE='${CONTROL_VECTOR_SCALE}' (expected finite decimal number)" >&2
            exit 2
        fi
        SERVER_ARGS+=(--control-vector-scaled "${CONTROL_VECTOR_PATH}:${CONTROL_VECTOR_SCALE}")
        if [[ -n "$CONTROL_VECTOR_LAYER_START" || -n "$CONTROL_VECTOR_LAYER_END" ]]; then
            if [[ -z "$CONTROL_VECTOR_LAYER_START" || -z "$CONTROL_VECTOR_LAYER_END" ]]; then
                echo "ERROR: Both CONTROL_VECTOR_LAYER_START and CONTROL_VECTOR_LAYER_END must be set" >&2
                exit 2
            fi
            local nonneg_int_re='^[0-9]+$'
            if [[ ! "$CONTROL_VECTOR_LAYER_START" =~ $nonneg_int_re || ! "$CONTROL_VECTOR_LAYER_END" =~ $nonneg_int_re ]]; then
                echo "ERROR: CONTROL_VECTOR_LAYER_START and CONTROL_VECTOR_LAYER_END must be non-negative integers (got '${CONTROL_VECTOR_LAYER_START}'..'${CONTROL_VECTOR_LAYER_END}')" >&2
                exit 2
            fi
            if (( 10#$CONTROL_VECTOR_LAYER_START > 10#$CONTROL_VECTOR_LAYER_END )); then
                echo "ERROR: CONTROL_VECTOR_LAYER_START (${CONTROL_VECTOR_LAYER_START}) must be <= CONTROL_VECTOR_LAYER_END (${CONTROL_VECTOR_LAYER_END})" >&2
                exit 2
            fi
            SERVER_ARGS+=(
                --control-vector-layer-range
                "$CONTROL_VECTOR_LAYER_START"
                "$CONTROL_VECTOR_LAYER_END"
            )
        fi
    fi
}

print_cmd() {
    build_server_args "0"
    local full=("$LLAMA_BIN_LOCAL" "${SERVER_ARGS[@]}" "$@")
    printf '%q ' "${full[@]}"
    printf '\n'
}

print_cmake_args() {
    build_cmake_args
    printf '%q ' cmake "${CMAKE_ARGS[@]}"
    printf '\n'
}

start_llama_server() {
    build_server_args "1"
    ensure_llama_server
    stop_llama_server
    mkdir -p "$(dirname "$LLAMA_LOG")" "$(dirname "$LLAMA_PID_FILE")"

    echo "[llama-server] Launching: $LLAMA_BIN_LOCAL ${SERVER_ARGS[*]}"
    nohup "$LLAMA_BIN_LOCAL" "${SERVER_ARGS[@]}" "$@" > "$LLAMA_LOG" 2>&1 &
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
    print-cmd) print_cmd "$@" ;;
    print-cmake-args) print_cmake_args ;;
    *)
        echo "Usage: $0 {ensure|start|stop|print-cmd|print-cmake-args} [extra llama-server args]" >&2
        exit 2
        ;;
esac
