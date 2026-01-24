#!/usr/bin/env python3
# run_spec.py
#
# Run per-experiment spec.jsonl
# - supports vllm + sglang
# - toggles with/without kvcached by restarting server
# - writes per-run logs + manifest.jsonl that includes full params
#
# Usage
#   python3 run_spec.py spec.jsonl
#
# Env
#   OUTDIR=./exp_out
#   SERVER_SCRIPT=./start_server.sh
#   CLIENT_SCRIPT=./start_client.sh
#   READY_TIMEOUT_SEC=180

import json, os, shlex, signal, subprocess, sys, time
from datetime import datetime
from typing import Any, Dict, Optional

OUTDIR = os.environ.get("OUTDIR", "./exp_out")
SERVER_SCRIPT = os.environ.get("SERVER_SCRIPT", "./start_server.sh")
CLIENT_SCRIPT = os.environ.get("CLIENT_SCRIPT", "./start_client.sh")
READY_TIMEOUT_SEC = int(os.environ.get("READY_TIMEOUT_SEC", "180"))
MANIFEST = os.path.join(OUTDIR, "manifest.jsonl")

REPORT_JSONL = os.path.join(OUTDIR, "report.jsonl")
REPORT_CSV = os.path.join(OUTDIR, "report.csv")

os.makedirs(OUTDIR, exist_ok=True)

def ts() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")

def die(msg: str) -> None:
    print(f"[fatal] {msg}", file=sys.stderr)
    sys.exit(1)

def run(cmd, env=None, stdout=None, stderr=None, check=True, text=True):
    return subprocess.run(cmd, env=env, stdout=stdout, stderr=stderr, check=check, text=text)

def popen_session(cmd, env=None, stdout=None, stderr=None):
    # new process group so we can kill whole tree
    return subprocess.Popen(cmd, env=env, stdout=stdout, stderr=stderr, preexec_fn=os.setsid, text=True)

def kill_tree(p: subprocess.Popen):
    try:
        pgid = os.getpgid(p.pid)
        os.killpg(pgid, signal.SIGTERM)
    except Exception:
        pass
    try:
        p.wait(timeout=10)
    except Exception:
        try:
            pgid = os.getpgid(p.pid)
            os.killpg(pgid, signal.SIGKILL)
        except Exception:
            pass

def wait_ready(port: int) -> bool:
    deadline = time.time() + READY_TIMEOUT_SEC
    url = f"http://127.0.0.1:{port}/v1/models"
    while time.time() < deadline:
        try:
            # curl -sf URL
            run(["curl", "-sf", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
            return True
        except Exception:
            time.sleep(1)
    return False

def build_tag(spec: Dict[str, Any]) -> str:
    model = (spec.get("model") or "").replace("/", "_")
    engine = spec["engine"]
    mode = spec["mode"]
    dataset = spec.get("dataset", "random")
    r = spec.get("request_rate")
    c = spec.get("max_concurrency")
    inl = spec.get("random_input_len")
    outl = spec.get("random_output_len")
    stamp = ts()

    parts = [f"eng={engine}", f"mode={mode}", f"m={model}"]
    if r is not None: parts.append(f"r={r}")
    if c is not None: parts.append(f"c={c}")
    parts.append(f"ds={dataset}")
    if dataset == "random":
        if inl is not None: parts.append(f"in={inl}")
        if outl is not None: parts.append(f"out={outl}")
    parts.append(stamp)
    return "_".join(parts)


def write_manifest(obj: Dict[str, Any]):
    with open(MANIFEST, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")

def extract_benchmark_block(text: str) -> Optional[str]:
    start = text.find("============ Serving Benchmark Result ============")
    if start < 0:
        return None
    end = text.find("==================================================", start)
    if end < 0:
        return text[start:].strip()
    return text[start:end + len("==================================================")].strip()

def _to_float(x: str) -> Optional[float]:
    try:
        return float(x)
    except Exception:
        return None

def _to_int(x: str) -> Optional[int]:
    try:
        return int(float(x))
    except Exception:
        return None

def parse_benchmark_metrics(block: str) -> Dict[str, Any]:
    # parses lines like: "Mean TTFT (ms): 117.22"
    out: Dict[str, Any] = {}
    for raw in block.splitlines():
        line = raw.strip()
        if not line or line.startswith("=") or line.startswith("-"):
            continue
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        key = " ".join(k.strip().split())
        val = " ".join(v.strip().split())
        out[key] = val

    # normalize important fields (add more if you want)
    norm: Dict[str, Any] = {}

    norm["backend"] = out.get("Backend")
    norm["traffic_request_rate"] = _to_float(out.get("Traffic request rate", "").strip()) if out.get("Traffic request rate") else None
    norm["max_request_concurrency"] = _to_int(out.get("Max request concurrency", "").strip()) if out.get("Max request concurrency") else None

    norm["successful_requests"] = _to_int(out.get("Successful requests", "").strip()) if out.get("Successful requests") else None
    norm["benchmark_duration_s"] = _to_float(out.get("Benchmark duration (s)", "").strip()) if out.get("Benchmark duration (s)") else None

    norm["total_input_tokens"] = _to_int(out.get("Total input tokens", "").strip()) if out.get("Total input tokens") else None
    norm["total_generated_tokens"] = _to_int(out.get("Total generated tokens", "").strip()) if out.get("Total generated tokens") else None
    norm["total_generated_tokens_retok"] = _to_int(out.get("Total generated tokens (retokenized)", "").strip()) if out.get("Total generated tokens (retokenized)") else None

    norm["req_throughput_rps"] = _to_float(out.get("Request throughput (req/s)", "").strip()) if out.get("Request throughput (req/s)") else None
    norm["input_tok_throughput_tps"] = _to_float(out.get("Input token throughput (tok/s)", "").strip()) if out.get("Input token throughput (tok/s)") else None
    norm["output_tok_throughput_tps"] = _to_float(out.get("Output token throughput (tok/s)", "").strip()) if out.get("Output token throughput (tok/s)") else None
    norm["total_tok_throughput_tps"] = _to_float(out.get("Total token throughput (tok/s)", "").strip()) if out.get("Total token throughput (tok/s)") else None

    norm["concurrency"] = _to_float(out.get("Concurrency", "").strip()) if out.get("Concurrency") else None

    norm["mean_e2e_ms"] = _to_float(out.get("Mean E2E Latency (ms)", "").strip()) if out.get("Mean E2E Latency (ms)") else None
    norm["median_e2e_ms"] = _to_float(out.get("Median E2E Latency (ms)", "").strip()) if out.get("Median E2E Latency (ms)") else None

    norm["mean_ttft_ms"] = _to_float(out.get("Mean TTFT (ms)", "").strip()) if out.get("Mean TTFT (ms)") else None
    norm["median_ttft_ms"] = _to_float(out.get("Median TTFT (ms)", "").strip()) if out.get("Median TTFT (ms)") else None
    norm["p99_ttft_ms"] = _to_float(out.get("P99 TTFT (ms)", "").strip()) if out.get("P99 TTFT (ms)") else None

    norm["mean_itl_ms"] = _to_float(out.get("Mean ITL (ms)", "").strip()) if out.get("Mean ITL (ms)") else None
    norm["median_itl_ms"] = _to_float(out.get("Median ITL (ms)", "").strip()) if out.get("Median ITL (ms)") else None
    norm["p95_itl_ms"] = _to_float(out.get("P95 ITL (ms)", "").strip()) if out.get("P95 ITL (ms)") else None
    norm["p99_itl_ms"] = _to_float(out.get("P99 ITL (ms)", "").strip()) if out.get("P99 ITL (ms)") else None
    norm["max_itl_ms"] = _to_float(out.get("Max ITL (ms)", "").strip()) if out.get("Max ITL (ms)") else None

    return {"raw": out, "norm": norm}

def append_report_jsonl(obj: Dict[str, Any]):
    with open(REPORT_JSONL, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")

def parse_args(extra: Optional[str]):
    if not extra:
        return []
    if isinstance(extra, list):
        return [str(x) for x in extra]
    return shlex.split(extra)

def main():
    if len(sys.argv) != 2:
        die("usage: python3 run_spec.py spec.jsonl")

    spec_path = sys.argv[1]
    if not os.path.isfile(spec_path):
        die(f"spec not found: {spec_path}")

    if not os.path.isfile(SERVER_SCRIPT):
        die(f"SERVER_SCRIPT not found: {SERVER_SCRIPT}")
    if not os.path.isfile(CLIENT_SCRIPT):
        die(f"CLIENT_SCRIPT not found: {CLIENT_SCRIPT}")

    with open(spec_path, "r", encoding="utf-8") as f:
        lines = [ln.strip() for ln in f if ln.strip() and not ln.strip().startswith("#")]

    for i, ln in enumerate(lines, 1):
        spec = json.loads(ln)

        engine = spec.get("engine")
        mode = spec.get("mode")
        if engine not in ("vllm", "sglang"):
            die(f"line {i}: engine must be vllm|sglang")
        if mode not in ("with", "without"):
            die(f"line {i}: mode must be with|without")

        model = spec.get("model")
        if not model:
            die(f"line {i}: missing model")

        vllm_port = int(spec.get("vllm_port", 12346))
        sgl_port = int(spec.get("sgl_port", 30000))
        port = vllm_port if engine == "vllm" else sgl_port

        dataset = spec.get("dataset", "random")
        request_rate = spec.get("request_rate")
        duration_sec = spec.get("duration_sec")
        num_prompts = spec.get("num_prompts")
        max_conc = spec.get("max_concurrency")

        random_in = spec.get("random_input_len")
        random_out = spec.get("random_output_len")
        sharegpt_path = spec.get("sharegpt_path")

        server_extra = parse_args(spec.get("server_extra_args"))
        client_extra = parse_args(spec.get("client_extra_args"))

        # toggle kvcached
        env = os.environ.copy()
        if mode == "with":
            env["ENABLE_KVCACHED"] = "true"
            env["KVCACHED_AUTOPATCH"] = "1"
        else:
            env["ENABLE_KVCACHED"] = "false"
            env["KVCACHED_AUTOPATCH"] = "0"

        env["MODEL"] = model
        env["VLLM_PORT"] = str(vllm_port)
        env["SGL_PORT"] = str(sgl_port)

        if request_rate is not None:
            env["REQUEST_RATE"] = str(request_rate)
        if duration_sec is not None:
            env["DURATION_SEC"] = str(duration_sec)
        if num_prompts is not None:
            env["NUM_PROMPTS"] = str(num_prompts)

        tag = build_tag(spec)
        server_log = os.path.join(OUTDIR, f"{tag}.server.log")
        client_log = os.path.join(OUTDIR, f"{tag}.client.log")

        # start server
        with open(server_log, "w", encoding="utf-8") as sf:
            if engine == "vllm":
                cmd = ["bash", "-lc", f"{shlex.quote(SERVER_SCRIPT)} vllm -- " + " ".join(map(shlex.quote, server_extra))]
            else:
                cmd = ["bash", "-lc", f"{shlex.quote(SERVER_SCRIPT)} sglang -- " + " ".join(map(shlex.quote, server_extra))]
            sp = popen_session(cmd, env=env, stdout=sf, stderr=sf)

        ok = wait_ready(port)
        if not ok:
            kill_tree(sp)
            print(f"[error] server not ready, see {server_log}", file=sys.stderr)
            continue

        # run client
        client_args = []
        if engine == "vllm":
            # vllm bench serve supports dataset args directly
            if dataset == "sharegpt":
                client_args += ["--dataset-name", "sharegpt"]
                if sharegpt_path:
                    client_args += ["--dataset-path", sharegpt_path]
            else:
                client_args += ["--dataset-name", "random"]
                if random_in is not None:
                    client_args += ["--random-input-len", str(random_in)]
                if random_out is not None:
                    client_args += ["--random-output-len", str(random_out)]
        else:
            # sglang.bench_serving supports dataset args directly
            if dataset == "sharegpt":
                client_args += ["--dataset-name", "sharegpt"]
                if sharegpt_path:
                    client_args += ["--dataset-path", sharegpt_path]
            else:
                client_args += ["--dataset-name", "random"]
                if random_in is not None:
                    client_args += ["--random-input-len", str(random_in)]
                if random_out is not None:
                    client_args += ["--random-output-len", str(random_out)]

        if max_conc is not None:
            client_args += ["--max-concurrency", str(max_conc)]

        client_args += client_extra

        with open(client_log, "w", encoding="utf-8") as cf:
            # start_client.sh expects: start_client.sh <engine> [-- extra]
            cmd = ["bash", "-lc", f"{shlex.quote(CLIENT_SCRIPT)} {engine} -- " + " ".join(map(shlex.quote, client_args))]
            rc = subprocess.call(cmd, env=env, stdout=cf, stderr=cf)
        
        # parse client report block
        metrics = None
        bench_block = None
        try:
            with open(client_log, "r", encoding="utf-8") as cf:
                txt = cf.read()
            bench_block = extract_benchmark_block(txt)
            if bench_block:
                metrics = parse_benchmark_metrics(bench_block)
        except Exception:
            metrics = None

        # stop server
        kill_tree(sp)

        manifest_obj = {
            "tag": tag,
            "engine": engine,
            "mode": mode,
            "model": model,
            "dataset": dataset,
            "request_rate": request_rate,
            "duration_sec": duration_sec,
            "num_prompts": num_prompts,
            "max_concurrency": max_conc,
            "random_input_len": random_in,
            "random_output_len": random_out,
            "vllm_port": vllm_port,
            "sgl_port": sgl_port,
            "server_extra_args": server_extra,
            "client_extra_args": client_args,
            "server_log": server_log,
            "client_log": client_log,
            "client_rc": rc,
        }
        write_manifest(manifest_obj)

        report_obj = {
            "tag": tag,
            "engine": engine,
            "mode": mode,
            "model": model,
            "dataset": dataset,
            "request_rate": request_rate,
            "duration_sec": duration_sec,
            "num_prompts": num_prompts,
            "max_concurrency": max_conc,
            "random_input_len": random_in,
            "random_output_len": random_out,
            "client_rc": rc,
            "server_log": server_log,
            "client_log": client_log,
            "metrics": metrics["norm"] if metrics else None,
            "metrics_raw_keys": list(metrics["raw"].keys()) if metrics else None,
        }
        append_report_jsonl(report_obj)

        print(f"[done] {tag} rc={rc}")

if __name__ == "__main__":
    main()
