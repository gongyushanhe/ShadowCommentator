"""使用内存合成图验证本地模型，不读取游戏或其它应用，不写入玩家记忆。"""
import argparse
import asyncio
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cv2
import numpy as np
from shadowcommentator.config import AppConfig
from shadowcommentator.contracts import EventType, Frame, GameEvent
from shadowcommentator.vision import LocalVisionEngine


async def verify(args):
    engine = LocalVisionEngine(AppConfig(ollama_url=args.url, model=args.model, max_tokens=args.max_tokens,
                                         request_timeout=90))
    report = {"model": args.model, "address": engine.base_url, "max_tokens": args.max_tokens,
              "input": "synthetic LOCAL TEST - NO GAME; no screen captured",
              "simulated": True, "real_history_written": False}
    report["connection"] = await engine.check()
    if not report["connection"]["ok"]:
        return report, False
    if not args.infer:
        return report, True
    try:
        image = np.full((360, 640, 3), 35, dtype=np.uint8)
        cv2.putText(image, "LOCAL TEST - NO GAME", (25, 170), cv2.FONT_HERSHEY_SIMPLEX,
                    1, (240, 240, 240), 2)
        began = time.monotonic()
        observation = await engine.observe(Frame(image, began, 1, "synthetic", True))
        report["observation_seconds"] = round(time.monotonic() - began, 3)
        report["observation"] = observation.model_dump(mode="json")
        event = GameEvent(EventType.EXPLORING, .95, True,
                          ["仅模拟：玩家正在跑图，没有真实游戏"], scene="模拟区域", simulated=True)
        began = time.monotonic()
        comment = await engine.generate(event, context="仅为模型联调，中文简短鼓励，不提供攻略。")
        report["generation_seconds"] = round(time.monotonic() - began, 3)
        report["comment"] = comment.text
        report["style"] = comment.style
        report["schema_observation_valid"] = "校验失败" not in observation.summary
        return report, bool(report["schema_observation_valid"] and comment.text)
    except Exception as exc:
        report["error"] = str(exc)
        return report, False
    finally:
        if args.unload:
            await engine.unload()
            report["unloaded"] = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default=AppConfig().model)
    parser.add_argument("--url", default=AppConfig().ollama_url, help="Ollama本机服务根地址或 /api")
    parser.add_argument("--max-tokens", type=int, default=128)
    parser.add_argument("--infer", action="store_true", help="实际进行合成图观察和模拟评论推理")
    parser.add_argument("--unload", action="store_true", help="测试后卸载本次选择的模型")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report, success = asyncio.run(verify(args))
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    print(text)
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
