#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List, Tuple, Optional

THROUGHPUT_METRICS = [
    ("req_throughput_rps", "Request throughput (req/s)"),
    ("output_tok_throughput_tps", "Output token throughput (tok/s)"),
    ("total_tok_throughput_tps", "Total token throughput (tok/s)"),
]

DECODE_METRICS = [
    ("mean_itl_ms", "Mean ITL (ms)"),
    ("median_itl_ms", "Median ITL (ms)"),
    ("p95_itl_ms", "P95 ITL (ms)"),
    ("p99_itl_ms", "P99 ITL (ms)"),
    ("max_itl_ms", "Max ITL (ms)"),
]

DEFAULT_GROUP_KEYS = [
    "engine",
    "model",
    "dataset",
    "request_rate",
    "random_input_len",
    "random_output_len",
]


def fmt(x: Any) -> str:
    if x is None:
        return ""
    if isinstance(x, float):
        return f"{x:,.2f}"
    return str(x)


def pct_change(with_val: Any, without_val: Any) -> str:
    try:
        w = float(with_val)
        wo = float(without_val)
    except Exception:
        return ""
    if wo == 0:
        return ""
    return f"{(w - wo) / wo * 100:+.1f}%"


def load_jsonl(path: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for ln, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as e:
                raise SystemExit(f"Invalid JSON at line {ln}: {e}") from e
            rows.append(obj)
    return rows


def get_group_key(obj: Dict[str, Any], group_keys: List[str]) -> Tuple[Any, ...]:
    return tuple(obj.get(k) for k in group_keys)


def md_kv_line(label: str, value: Any) -> str:
    return f"**{label}**: {value}  "


def render_one_group(
    key_tuple: Tuple[Any, ...],
    group_keys: List[str],
    with_run: Dict[str, Any],
    without_run: Dict[str, Any],
) -> str:
    # summary params
    params = {k: v for k, v in zip(group_keys, key_tuple)}
    engine = params.get("engine")
    model = params.get("model")
    dataset = params.get("dataset")
    rr = params.get("request_rate")
    in_len = params.get("random_input_len")
    out_len = params.get("random_output_len")

    tag_with = with_run.get("tag", "")
    tag_without = without_run.get("tag", "")

    mw = with_run.get("metrics", {}) or {}
    mwo = without_run.get("metrics", {}) or {}

    lines: List[str] = []
    lines.append(f"## Experiment\n")
    lines.append(md_kv_line("Engine", engine))
    lines.append(md_kv_line("Model", model))
    lines.append(md_kv_line("Dataset", dataset))
    lines.append(md_kv_line("Request rate", rr))
    lines.append(md_kv_line("Input length", in_len))
    lines.append(md_kv_line("Output length", out_len))
    lines.append("")
    lines.append(md_kv_line("Tag (with)", tag_with))
    lines.append(md_kv_line("Tag (without)", tag_without))
    lines.append("\n---\n")

    # throughput table
    lines.append("## Throughput\n")
    lines.append("| Metric | with kvcached | without kvcached | Δ (with - without) |")
    lines.append("|------|---------------:|------------------:|--------------------:|")
    for k, label in THROUGHPUT_METRICS:
        w = mw.get(k)
        wo = mwo.get(k)
        lines.append(f"| {label} | {fmt(w)} | {fmt(wo)} | {pct_change(w, wo)} |")
    lines.append("\n---\n")

    # decode table
    lines.append("## Decode-side Latency (TPOT/TBT proxy = ITL)\n")
    lines.append("| Metric | with kvcached | without kvcached | Δ (with - without) |")
    lines.append("|------|---------------:|------------------:|--------------------:|")
    for k, label in DECODE_METRICS:
        w = mw.get(k)
        wo = mwo.get(k)
        lines.append(f"| {label} | {fmt(w)} | {fmt(wo)} | {pct_change(w, wo)} |")

    lines.append(
        "\n> Note: TTFT and E2E latency are omitted because they are dominated by queueing/backlog and not decode-side cost\n"
    )

    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("jsonl", type=str)
    ap.add_argument(
        "--group-keys",
        type=str,
        default=",".join(DEFAULT_GROUP_KEYS),
        help="comma-separated keys to match with/without runs",
    )
    ap.add_argument("--filter-tag", type=str, default="", help="only include runs whose tag contains this substring")
    ap.add_argument("--filter-rr", type=float, default=None, help="only include this request_rate")
    ap.add_argument("--out", type=str, default="", help="write markdown to file (default: stdout)")
    args = ap.parse_args()

    group_keys = [k.strip() for k in args.group_keys.split(",") if k.strip()]
    path = Path(args.jsonl)
    rows = load_jsonl(path)

    # optional filters
    if args.filter_tag:
        rows = [r for r in rows if args.filter_tag in (r.get("tag") or "")]
    if args.filter_rr is not None:
        rows = [r for r in rows if float(r.get("request_rate") or 0) == float(args.filter_rr)]

    # group -> {"with": obj, "without": obj}
    grouped: Dict[Tuple[Any, ...], Dict[str, Dict[str, Any]]] = {}
    for obj in rows:
        mode = obj.get("mode")
        if mode not in ("with", "without"):
            continue
        gk = get_group_key(obj, group_keys)
        grouped.setdefault(gk, {})
        grouped[gk][mode] = obj

    # render
    outputs: List[str] = []
    missing_pairs: List[Tuple[Any, ...]] = []
    for gk in sorted(grouped.keys(), key=lambda t: tuple("" if v is None else v for v in t)):
        d = grouped[gk]
        if "with" not in d or "without" not in d:
            missing_pairs.append(gk)
            continue
        outputs.append(render_one_group(gk, group_keys, d["with"], d["without"]))

    md = "\n\n".join(outputs)

    if missing_pairs:
        md += "\n\n---\n\n## Unpaired runs\n"
        md += "Some groups are missing either with or without\n\n"
        for gk in missing_pairs:
            md += f"- {dict(zip(group_keys, gk))}\n"

    if args.out:
        Path(args.out).write_text(md, encoding="utf-8")
        print(f"Wrote markdown to {args.out}")
    else:
        print(md)


if __name__ == "__main__":
    main()
