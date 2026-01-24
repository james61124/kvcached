#!/bin/bash
set -euo pipefail
set -x

usage() {
  cat <<'EOF'
Usage
  start_client.sh <vllm|sglang> [-- <extra args passed to benchmark>]

This script is container-friendly
- Does NOT assume engine_integration/ exists
- Assumes vllm / sglang is already installed in current environment

Env vars (common)
  MODEL=...                 default meta-llama/Llama-3.2-3B
  VLLM_PORT=...             default 12346
  SGL_PORT=...              default 30000

Load shaping
  REQUEST_RATE=...          default 32
  DURATION_SEC=...          default 60
  NUM_PROMPTS=...           default REQUEST_RATE * DURATION_SEC (unless set)

Workload selection
  DATASET=sharegpt|random   default:
                             - vllm: sharegpt
                             - sglang: random
  SEED=...                  default 1
  MAX_CONCURRENCY=...       default empty (do not set)
  WARMUP_REQUESTS=...       default 1
  OUTPUT_FILE=...           default empty (do not set)
  OUTPUT_DETAILS=0|1        default 0
  DISABLE_STREAM=0|1        default 0
  PROFILE=0|1               default 0
  FLUSH_CACHE=0|1           default 0

Random workload (when DATASET=random)
  INPUT_LENGTH=...          default 1913
  OUTPUT_LENGTH=...         default 162

ShareGPT workload (when DATASET=sharegpt)
  SHAREGPT_PATH=...         default ./ShareGPT_V3_unfiltered_cleaned_split.json
  SHAREGPT_URL=...          default official ShareGPT HF dataset URL

Examples
  # vLLM ShareGPT, 8 rps
  REQUEST_RATE=8 ./start_client.sh vllm

  # SGLang random, 16 rps
  REQUEST_RATE=16 ./start_client.sh sglang

  # SGLang ShareGPT, 32 rps
  DATASET=sharegpt REQUEST_RATE=32 ./start_client.sh sglang

  # Override model and random lengths
  MODEL=Qwen/Qwen2.5-0.5B-Instruct DATASET=random INPUT_LENGTH=4096 OUTPUT_LENGTH=512 REQUEST_RATE=8 ./start_client.sh sglang

  # Set max concurrency + write output json
  MAX_CONCURRENCY=64 OUTPUT_FILE=out.json REQUEST_RATE=8 ./start_client.sh sglang

  # Pass extra args to benchmark
  ./start_client.sh sglang -- --apply-chat-template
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

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

MODEL="${MODEL:-meta-llama/Llama-3.2-3B}"
VLLM_PORT="${VLLM_PORT:-12346}"
SGL_PORT="${SGL_PORT:-30000}"

REQUEST_RATE="${REQUEST_RATE:-32}"
DURATION_SEC="${DURATION_SEC:-60}"
NUM_PROMPTS="${NUM_PROMPTS:-$((REQUEST_RATE * DURATION_SEC))}"

SEED="${SEED:-1}"
MAX_CONCURRENCY="${MAX_CONCURRENCY:-}"
WARMUP_REQUESTS="${WARMUP_REQUESTS:-1}"
OUTPUT_FILE="${OUTPUT_FILE:-}"
OUTPUT_DETAILS="${OUTPUT_DETAILS:-0}"
DISABLE_STREAM="${DISABLE_STREAM:-0}"
PROFILE="${PROFILE:-0}"
FLUSH_CACHE="${FLUSH_CACHE:-0}"

INPUT_LENGTH="${INPUT_LENGTH:-1913}"
OUTPUT_LENGTH="${OUTPUT_LENGTH:-162}"

SHAREGPT_PATH="${SHAREGPT_PATH:-$SCRIPT_DIR/ShareGPT_V3_unfiltered_cleaned_split.json}"
SHAREGPT_URL="${SHAREGPT_URL:-https://huggingface.co/datasets/anon8231489123/ShareGPT_Vicuna_unfiltered/resolve/main/ShareGPT_V3_unfiltered_cleaned_split.json}"

check_and_download_sharegpt() {
  if [[ -f "$SHAREGPT_PATH" ]]; then
    return 0
  fi

  if ! command -v wget >/dev/null 2>&1; then
    echo "wget not found, installing..."
    apt-get update -y && apt-get install -y wget ca-certificates
  fi

  echo "ShareGPT not found, downloading to: $SHAREGPT_PATH"
  mkdir -p "$(dirname "$SHAREGPT_PATH")"
  wget -O "$SHAREGPT_PATH" "$SHAREGPT_URL"
}

# Build common benchmark flags (only attach if supported/needed)
COMMON_FLAGS=(
  --request-rate "$REQUEST_RATE"
  --num-prompts "$NUM_PROMPTS"
)

# For sglang.bench_serving these exist; for vllm bench serve some may not, so we gate later
SGL_MISC_FLAGS=(
  --seed "$SEED"
  --warmup-requests "$WARMUP_REQUESTS"
)

if [[ "$OUTPUT_DETAILS" == "1" ]]; then
  SGL_MISC_FLAGS+=(--output-details)
fi
if [[ "$DISABLE_STREAM" == "1" ]]; then
  SGL_MISC_FLAGS+=(--disable-stream)
fi
if [[ "$PROFILE" == "1" ]]; then
  SGL_MISC_FLAGS+=(--profile)
fi
if [[ "$FLUSH_CACHE" == "1" ]]; then
  SGL_MISC_FLAGS+=(--flush-cache)
fi
if [[ -n "$MAX_CONCURRENCY" ]]; then
  SGL_MISC_FLAGS+=(--max-concurrency "$MAX_CONCURRENCY")
fi
if [[ -n "$OUTPUT_FILE" ]]; then
  SGL_MISC_FLAGS+=(--output-file "$OUTPUT_FILE")
fi

has_arg() {
  local key="$1"; shift
  local a
  for a in "$@"; do
    [[ "$a" == "$key" ]] && return 0
    [[ "$a" == "$key="* ]] && return 0
  done
  return 1
}

# 回傳 key 的值（支援 --k v 或 --k=v），找不到回傳空字串
get_arg_value() {
  local key="$1"; shift
  local i=0
  while [[ $i -lt $# ]]; do
    local a="${!((i+1))}"
    if [[ "$a" == "$key" ]]; then
      echo "${!((i+2))}"
      return 0
    fi
    if [[ "$a" == "$key="* ]]; then
      echo "${a#*=}"
      return 0
    fi
    i=$((i+1))
  done
  echo ""
}

case "$op" in
  -h|--help|help)
    usage
    exit 0
    ;;

  vllm)
    command -v vllm >/dev/null 2>&1 || { echo "vllm not found in PATH"; exit 1; }

    # Default dataset for vLLM is sharegpt
    DATASET="${DATASET:-sharegpt}"

    if [[ "$DATASET" != "sharegpt" ]]; then
      echo "vLLM client currently supports DATASET=sharegpt only (got: $DATASET)"
      echo "If you want random workload for vLLM, we can add a separate path depending on your vLLM benchmark version"
      exit 1
    fi

    check_and_download_sharegpt

    # vLLM bench serve arguments (keep conservative to avoid version mismatch)
    VLLM_FLAGS=(
      --model "$MODEL"
      --dataset-name sharegpt
      --dataset-path "$SHAREGPT_PATH"
      --port "$VLLM_PORT"
      "${COMMON_FLAGS[@]}"
    )

    # allow passing extra args via `-- ...`
    exec vllm bench serve \
      "${VLLM_FLAGS[@]}" \
      "${EXTRA_ARGS[@]}"
    ;;

    sgl|sglang)
    python -c "import sglang" >/dev/null 2>&1 || { echo "sglang not importable"; exit 1; }

    DATASET="${DATASET:-random}"

    SGL_WORKLOAD_FLAGS=()

    # 如果使用者在 extra args 指定了 --dataset-name，就完全不在 script 這邊加 dataset 相關預設
    if has_arg "--dataset-name" "${EXTRA_ARGS[@]}"; then
      : # do nothing
    else
      if [[ "$DATASET" == "sharegpt" ]]; then
        check_and_download_sharegpt
        SGL_WORKLOAD_FLAGS+=(--dataset-name sharegpt --dataset-path "$SHAREGPT_PATH")
      elif [[ "$DATASET" == "random" ]]; then
        # 如果使用者在 extra args 指定 random len，就不要加預設
        if ! has_arg "--random-input-len" "${EXTRA_ARGS[@]}"; then
          SGL_WORKLOAD_FLAGS+=(--random-input-len "$INPUT_LENGTH")
        fi
        if ! has_arg "--random-output-len" "${EXTRA_ARGS[@]}"; then
          SGL_WORKLOAD_FLAGS+=(--random-output-len "$OUTPUT_LENGTH")
        fi
        SGL_WORKLOAD_FLAGS+=(--dataset-name random)
      else
        echo "Invalid DATASET: $DATASET (expected sharegpt or random)"
        exit 1
      fi
    fi

    echo "[resolved] MODEL=$MODEL REQUEST_RATE=$REQUEST_RATE NUM_PROMPTS=$NUM_PROMPTS DURATION_SEC=$DURATION_SEC SGL_PORT=$SGL_PORT DATASET=${DATASET:-random} INPUT_LENGTH=$INPUT_LENGTH OUTPUT_LENGTH=$OUTPUT_LENGTH"
    echo "[resolved] EXTRA_ARGS=${EXTRA_ARGS[*]}"

    exec python -m sglang.bench_serving \
      --backend sglang-oai \
      --model "$MODEL" \
      --port "$SGL_PORT" \
      "${SGL_WORKLOAD_FLAGS[@]}" \
      "${COMMON_FLAGS[@]}" \
      "${SGL_MISC_FLAGS[@]}" \
      "${EXTRA_ARGS[@]}"
    ;;

  *)
    echo "Invalid option: $op"
    usage
    exit 1
    ;;
esac
