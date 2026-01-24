#!/bin/bash
set -euo pipefail
set -x

usage() {
  cat <<'EOF'
Usage
  start_server.sh <vllm|sglang> [-- <extra args passed to engine>]

This script is container-friendly
- Does NOT assume engine_integration/ exists
- Assumes vllm / sglang is already installed in current environment

Common env vars
  MODEL=...                      default meta-llama/Llama-3.2-3B
  VLLM_PORT=...                  default 12346
  SGL_PORT=...                   default 30000

kvcached env
  ENABLE_KVCACHED=true|false     default true
  KVCACHED_AUTOPATCH=1|0         default 1

vLLM env
  VLLM_USE_V1=0|1                default 1
  VLLM_ATTENTION_BACKEND=...     default FLASH_ATTN
  VLLM_DISABLE_LOG_REQUESTS=0|1  default 1
  VLLM_DISABLE_PREFIX_CACHING=0|1 default 1

SGLang env
  SGLANG_DISABLE_RADIX_CACHE=0|1 default 1
  SGLANG_TRUST_REMOTE_CODE=0|1   default 1

kvcached page prealloc for SGLang
  KVCACHED_PAGE_PREALLOC_ENABLED=true|false  default true
  KVCACHED_MIN_RESERVED_PAGES=...            default 5
  KVCACHED_MAX_RESERVED_PAGES=...            default 100

Examples
  # vLLM with kvcached
  MODEL=Qwen/Qwen2.5-3B VLLM_PORT=12346 ./start_server.sh vllm

  # vLLM without kvcached
  ENABLE_KVCACHED=false ./start_server.sh vllm

  # Pass extra args to vllm serve
  ./start_server.sh vllm -- --gpu-memory-utilization 0.9 --max-model-len 4096

  # SGLang with custom port
  SGL_PORT=30000 ./start_server.sh sglang

  # Pass extra args to sglang.launch_server
  ./start_server.sh sglang -- --tp 1 --max-running-requests 256
EOF
}

if [[ $# -lt 1 ]]; then
  usage
  exit 1
fi

op="$1"
shift || true

EXTRA_ARGS=()
if [[ "${1:-}" == "--" ]]; then
  shift
  EXTRA_ARGS=("$@")
fi

MODEL="${MODEL:-meta-llama/Llama-3.2-3B}"
VLLM_PORT="${VLLM_PORT:-12346}"
SGL_PORT="${SGL_PORT:-30000}"

ENABLE_KVCACHED="${ENABLE_KVCACHED:-true}"
KVCACHED_AUTOPATCH="${KVCACHED_AUTOPATCH:-1}"

export ENABLE_KVCACHED
export KVCACHED_AUTOPATCH

case "$op" in
  -h|--help|help)
    usage
    exit 0
    ;;

  vllm)
    command -v vllm >/dev/null 2>&1 || { echo "vllm not found in PATH"; exit 1; }

    export VLLM_USE_V1="${VLLM_USE_V1:-1}"
    export VLLM_ATTENTION_BACKEND="${VLLM_ATTENTION_BACKEND:-FLASH_ATTN}"

    VLLM_DISABLE_LOG_REQUESTS="${VLLM_DISABLE_LOG_REQUESTS:-1}"
    VLLM_DISABLE_PREFIX_CACHING="${VLLM_DISABLE_PREFIX_CACHING:-1}"

    VLLM_FLAGS=()
    if [[ "$VLLM_DISABLE_LOG_REQUESTS" == "1" ]]; then
      VLLM_FLAGS+=(--disable-log-requests)
    fi
    if [[ "$VLLM_DISABLE_PREFIX_CACHING" == "1" ]]; then
      VLLM_FLAGS+=(--no-enable-prefix-caching)
    fi

    exec vllm serve "$MODEL" \
      --port="$VLLM_PORT" \
      "${VLLM_FLAGS[@]}" \
      "${EXTRA_ARGS[@]}"
    ;;

  sgl|sglang)
    python -c "import sglang" >/dev/null 2>&1 || { echo "sglang not importable"; exit 1; }

    export KVCACHED_PAGE_PREALLOC_ENABLED="${KVCACHED_PAGE_PREALLOC_ENABLED:-true}"
    export KVCACHED_MIN_RESERVED_PAGES="${KVCACHED_MIN_RESERVED_PAGES:-5}"
    export KVCACHED_MAX_RESERVED_PAGES="${KVCACHED_MAX_RESERVED_PAGES:-100}"

    SGLANG_DISABLE_RADIX_CACHE="${SGLANG_DISABLE_RADIX_CACHE:-1}"
    SGLANG_TRUST_REMOTE_CODE="${SGLANG_TRUST_REMOTE_CODE:-1}"

    SGL_FLAGS=()
    if [[ "$SGLANG_DISABLE_RADIX_CACHE" == "1" ]]; then
      SGL_FLAGS+=(--disable-radix-cache)
    fi
    if [[ "$SGLANG_TRUST_REMOTE_CODE" == "1" ]]; then
      SGL_FLAGS+=(--trust-remote-code)
    fi

    exec python -m sglang.launch_server \
      --model "$MODEL" \
      --port "$SGL_PORT" \
      "${SGL_FLAGS[@]}" \
      "${EXTRA_ARGS[@]}"
    ;;

  *)
    echo "Invalid option: $op"
    usage
    exit 1
    ;;
esac
