# Kvcached Overhead Benchmark

This folder contains two small utilities:

1. `run_spec.py`  
Runs a list of experiments from a `spec.jsonl` file, automatically restarting the serving backend to toggle **with/without kvcached**, and collecting logs + normalized metrics into `report.jsonl`

2. `render_report.py`  
Reads `report.jsonl`, pairs **with vs without** runs that share the same parameters, and renders a human-friendly `report.md` with side-by-side tables  
You can customize which metrics appear and how runs are grouped

---

## Requirements

- Python 3.8+
- `curl` available in PATH
- Serving backends installed in current environment  
  - `vllm` for vLLM runs  
  - `sglang` for SGLang runs
- Two helper scripts in same folder (or point to them via env vars)  
  - `start_server.sh`  
  - `start_client.sh`

---

## 1) Run experiments from `spec.jsonl`

### Spec format

`spec.jsonl` is **JSON Lines**, one JSON object per line  
Each line is one experiment run

Minimal example:

```json
{"engine":"sglang","mode":"without","model":"Qwen/Qwen2.5-0.5B-Instruct","dataset":"random","request_rate":40,"random_input_len":2048,"random_output_len":128,"server_extra_args":"--tp 1","client_extra_args":""}
{"engine":"sglang","mode":"with","model":"Qwen/Qwen2.5-0.5B-Instruct","dataset":"random","request_rate":40,"random_input_len":2048,"random_output_len":128,"server_extra_args":"--tp 1","client_extra_args":""}
```

Key fields:

- engine: "vllm" or "sglang"
- mode: "with" or "without" (toggles kvcached via env vars)
- model: model name (passed to server)
- dataset: "random" or "sharegpt"
- request_rate: client-side request rate
- random_input_len, random_output_len: used for dataset=random
- server_extra_args: extra args forwarded to server launcher
- client_extra_args: extra args forwarded to benchmark client

Optional ports:

- vllm_port default 12346
- sgl_port default 30000

### Running

```bash
python3 run_spec.py spec.jsonl
```

What it does per line:

- Sets environment variables to enable/disable kvcached
    - ENABLE_KVCACHED=true|false
    - KVCACHED_AUTOPATCH=1|0
- Starts server via start_server.sh
- Polls readiness on http://127.0.0.1:<port>/v1/models
- Runs benchmark client via start_client.sh
- Extracts benchmark result block from client logs
- Normalizes metrics into machine-readable fields
- Stops server and proceeds to next run

Environment variables

- OUTDIR (default ./exp_out)
- SERVER_SCRIPT (default ./start_server.sh)
- CLIENT_SCRIPT (default ./start_client.sh)
- READY_TIMEOUT_SEC (default 180)

Example:

```bash
OUTDIR=./exp_out READY_TIMEOUT_SEC=300 python3 run_spec.py spec.jsonl
```

### Outputs

All outputs are written under OUTDIR

- *.server.log – raw server logs
- *.client.log – raw client logs
- manifest.jsonl – full run manifest
- report.jsonl – normalized metrics per run

report.jsonl is the main input for reporting and plotting

## 2) Generate a readable report

```
python3 render_report.py ./exp_out/report.jsonl --out report.md
```

### Customize grouping

Default grouping keys:

- engine
- model
- dataset
- request_rate
- random_input_len
- random_output_len

Override example:

```bash
python3 render_report.py ./exp_out/report.jsonl \
  --group-keys engine,model,dataset,random_input_len,random_output_len \
  --out report.md
```

### Filtering

Filter by tag substring:

```bash
python3 render_report.py ./exp_out/report.jsonl --filter-tag "r=40" --out report.md
```

Filter by request rate:

```bash
python3 render_report.py ./exp_out/report.jsonl --filter-rr 40 --out report.md
```

Unpaired runs will be listed at end of report

## Suggested workflow

```bash
python3 run_spec.py spec.jsonl
python3 render_report.py ./exp_out/report.jsonl --out report.md
```