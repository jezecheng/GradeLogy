#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""多模型对比：同一道题并发问多个模型，并排输出结果与数值一致性。

同一套网关配置下，不同模型对同一题的结论可能不同。本脚本把各模型的回答放在一起
对照，并按回答里出现的数值集合算「重合度」，用来判断某个结论是否稳定、是否是
单个模型的偶然错误。脚本只读配置、不改数据库，也不写任何平台数据。

示例：
  python3 scripts/model_compare.py --question-file /tmp/q.md \
      --models "deepseek/deepseek-chat,qwen/qwen-max"
  python3 scripts/model_compare.py --image ~/题目.png --models "model-a,model-b" --json
  python3 scripts/model_compare.py --list-models
  python3 scripts/model_compare.py --question "..." --models "a,b" --teacher 3
"""
import argparse
import base64
import itertools
import json
import mimetypes
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utilities import llm  # noqa: E402  与平台共用同一份网关调用与重试逻辑

# 数值（含小数、分数、百分比）用于粗略比较各模型结论是否落在同一组数字上。
_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?(?:\s*/\s*\d+(?:\.\d+)?)?")


def numbers(text):
    """抽取回答中的数值集合，用于跨模型比对（分母不同的分数按原样保留）。"""
    values = set()
    for raw in _NUMBER_RE.findall(text or ""):
        value = raw.replace(" ", "")
        try:
            values.add(round(float(value.split("/")[0]) / float(value.split("/")[1]), 6)
                       if "/" in value else round(float(value), 6))
        except (ValueError, ZeroDivisionError, IndexError):
            continue
    return values


def similarity(left, right):
    """两个数值集合的 Jaccard 重合度，0 表示毫无重合、1 表示数值完全一致。"""
    if not left and not right:
        return 1.0
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def question_content(question, image_path):
    """组装 OpenAI 兼容的 content：纯文本，或带图片的多模态数组。"""
    if not image_path:
        return question
    mime = mimetypes.guess_type(image_path)[0] or "image/png"
    with open(image_path, "rb") as handle:
        encoded = base64.b64encode(handle.read()).decode()
    return [
        {"type": "image_url", "image_url": {"url": "data:%s;base64,%s" % (mime, encoded)}},
        {"type": "text", "text": question or "请完整作答图片中的题目，并给出关键数值。"},
    ]


def ask_one(config, model, content, max_tokens, timeout):
    """问单个模型，返回统一结构；异常也转成结果，便于并排比较。"""
    started = time.perf_counter()
    try:
        reply, finish, error = llm.chat(config["api_url"], config["api_key"], model,
                                        content, max_tokens=max_tokens, timeout=timeout,
                                        stage="compare.model")
    except Exception as exc:  # 网络/网关异常不应中断整轮对比
        reply, finish, error = "", "", "%s: %s" % (type(exc).__name__, exc)
    return {
        "model": model,
        "reply": reply or "",
        "finish": finish or "",
        "error": error or "",
        "seconds": round(time.perf_counter() - started, 1),
        "numbers": sorted(numbers(reply)),
    }


def list_models(config):
    """打印网关当前可用的模型标识，方便复制到 --models。"""
    data = llm.get_json("%s/models" % config["api_url"].rstrip("/"), config["api_key"])
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        print(json.dumps(data, ensure_ascii=False, indent=2)[:2000])
        return
    for row in rows:
        print(row.get("id") if isinstance(row, dict) else row)


def main():
    parser = argparse.ArgumentParser(description="同一道题并发问多个模型并对比结论")
    parser.add_argument("--question", default="", help="题干文本")
    parser.add_argument("--question-file", default="", help="从文件读取题干")
    parser.add_argument("--image", default="", help="题目图片路径（多模态模型可直接看图）")
    parser.add_argument("--models", default="", help="逗号分隔的模型标识，至少两个")
    parser.add_argument("--teacher", type=int, default=None, help="用哪个老师的 AI 配置")
    parser.add_argument("--max-tokens", type=int, default=4000, help="单模型输出上限")
    parser.add_argument("--timeout", type=int, default=300, help="单模型超时秒数")
    parser.add_argument("--json", action="store_true", help="输出机器可读的 JSON")
    parser.add_argument("--list-models", action="store_true", help="只列出网关可用模型")
    args = parser.parse_args()

    config = llm.resolve_cli_config(args)
    if args.list_models:
        list_models(config)
        return 0

    models = [item.strip() for item in args.models.split(",") if item.strip()]
    if len(models) < 2:
        parser.error("--models 至少给两个模型，才能比较结论是否一致")
    question = args.question
    if args.question_file:
        with open(args.question_file, encoding="utf-8") as handle:
            question = handle.read()
    if not question and not args.image:
        parser.error("请提供 --question / --question-file / --image 之一")
    content = question_content(question.strip(), args.image)

    # 模型之间互不依赖，并发发起；网关限流时 llm.chat 自带重试。
    with ThreadPoolExecutor(max_workers=min(8, len(models))) as pool:
        results = list(pool.map(
            lambda name: ask_one(config, name, content, args.max_tokens, args.timeout), models))

    pairs = []
    for left, right in itertools.combinations(results, 2):
        pairs.append({
            "left": left["model"], "right": right["model"],
            "similarity": round(similarity(set(left["numbers"]), set(right["numbers"])), 3),
        })

    if args.json:
        print(json.dumps({"configured_model": config.get("model"), "results": results,
                          "pairs": pairs}, ensure_ascii=False, indent=2))
        return 0

    for index, item in enumerate(results, 1):
        print("=" * 72)
        print("[%d] %s  用时 %ss  结束原因 %s" % (index, item["model"], item["seconds"],
                                                item["finish"] or "-"))
        if item["error"]:
            print("失败：", item["error"])
        print("-" * 72)
        print(item["reply"] or "（无内容）")
        print()

    print("=" * 72)
    print("数值集合重合度（1 表示回答里出现的数值完全一致）：")
    for pair in sorted(pairs, key=lambda item: -item["similarity"]):
        print("  %.3f  %s ↔ %s" % (pair["similarity"], pair["left"], pair["right"]))
    grouped = {}
    for item in results:
        grouped.setdefault(tuple(item["numbers"]), []).append(item["model"])
    print("\n数值完全相同的分组：")
    for group in grouped.values():
        print("  - " + "、".join(group))
    print("\n提示：重合度只是数值层面的粗略参考，不能替代逐题核对；"
          "解析步骤是否成立仍需人工确认。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
