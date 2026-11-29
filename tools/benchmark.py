"""比较可靠外部帧时间 CSV 的 A/B/C 结果；单位毫秒，不估算 FPS。"""
import argparse
import csv
import json
import math
from pathlib import Path


def summarize(path: Path, column: str, process=None, pid=None, swapchain=None, skip_frames=0) -> dict:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        columns = reader.fieldnames or []
        if column not in columns:
            raise ValueError(f"{path.name} 缺少帧时间列 {column}；请用 --column 指定毫秒列")
        rows = list(reader)
    process_key = next((c for c in ("Application", "ProcessName") if c in columns), None)
    pid_key = next((c for c in ("ProcessID", "ProcessId", "PID") if c in columns), None)
    swap_key = next((c for c in ("SwapChainAddress", "SwapChain") if c in columns), None)
    for value, key, label in ((process, process_key, "进程名"), (pid, pid_key, "PID"), (swapchain, swap_key, "交换链")):
        if value is not None:
            if key is None:
                raise ValueError(f"{path.name} 没有{label}列，无法应用筛选")
            rows = [r for r in rows if r[key].casefold() == str(value).casefold()]
    for key, flag in ((process_key, "--process"), (pid_key, "--pid"), (swap_key, "--swapchain")):
        if key and len({r[key] for r in rows}) > 1:
            raise ValueError(f"{path.name} 含多个 {key}，请用 {flag} 选择目标，避免混算多个流")
    values, rejected = [], 0
    for row in rows[skip_frames:]:
        try:
            number = float(row[column])
        except (ValueError, TypeError):
            rejected += 1
            continue
        if not math.isfinite(number) or number <= 0:
            rejected += 1
            continue
        values.append(number)
    values.sort()
    if not values:
        raise ValueError(f"{path.name} 没有有效帧时间；单位必须为毫秒")
    tail = values[-max(1, math.ceil(len(values) * .01)):]
    return {"frames": len(values), "rejected_rows": rejected, "duration_seconds": sum(values)/1000,
            "average_fps": 1000 / (sum(values) / len(values)),
            "one_percent_low_fps": 1000 / (sum(tail) / len(tail)),
            "p99_frame_time_ms": values[max(0, math.ceil(.99*len(values))-1)]}


def compare(baseline, enabled, ai=None):
    result = {"baseline": baseline, "enabled": enabled}
    for metric in ("average_fps", "one_percent_low_fps"):
        result[metric + "_drop_percent"] = round(100*(1-enabled[metric]/baseline[metric]), 2)
    if ai is not None:
        result["ai"] = ai
        for metric in ("average_fps", "one_percent_low_fps"):
            result["ai_"+metric+"_drop_vs_baseline_percent"] = round(100*(1-ai[metric]/baseline[metric]), 2)
            result["ai_"+metric+"_drop_vs_overlay_percent"] = round(100*(1-ai[metric]/enabled[metric]), 2)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path, help="A：仅游戏")
    parser.add_argument("enabled", type=Path, help="B：游戏+弹幕")
    parser.add_argument("--ai", type=Path, help="C：游戏+弹幕+AI")
    parser.add_argument("--column", default="MsBetweenPresents")
    parser.add_argument("--process")
    parser.add_argument("--pid")
    parser.add_argument("--swapchain")
    parser.add_argument("--skip-frames", type=int, default=0)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.skip_frames < 0:
        parser.error("--skip-frames 不能为负")
    try:
        def read(path):
            return summarize(path, args.column, args.process, args.pid, args.swapchain, args.skip_frames)
        result = compare(read(args.baseline), read(args.enabled), read(args.ai) if args.ai else None)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
