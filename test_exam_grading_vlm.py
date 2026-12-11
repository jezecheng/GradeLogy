"""RETIRED: disabled legacy VLM probe; do not run against application data.

The historical script queried an obsolete ``ai_config`` table and could send a
local answer-sheet image to a configured external model. Its CLI is intentionally
disabled. See the phase-7 legacy inventory before considering any replacement.
"""
import sys
import os
import json
import base64
import io
import sqlite3
import requests
from PIL import Image, ImageFilter

DATA_DIR = os.environ.get("DATA_DIR", os.path.join(os.path.dirname(__file__), "data"))
DB_PATH = os.path.join(DATA_DIR, "gradelogy.db")


def load_api_config():
    conn = sqlite3.connect(DB_PATH); conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT api_url, api_key, model FROM ai_config LIMIT 1").fetchone()
    if not row:
        print("❌ 数据库里没找到 ai_config")
        sys.exit(1)
    return dict(row)


def preprocess_image(path):
    """去彩色 + 增强手写。"""
    img = Image.open(path).convert("RGB")
    hsv = img.convert("HSV")
    _h, s, _v = hsv.split()
    colored_mask = s.point(lambda x: 255 if x >= 25 else 0)
    colored_mask = colored_mask.filter(ImageFilter.MaxFilter(3))
    white = Image.new("RGB", img.size, (255, 255, 255))
    clean = Image.composite(white, img, colored_mask)
    buf = io.BytesIO(); clean.save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


def call_vlm(api_url, api_key, model, b64_image, prompt_text):
    url = api_url.rstrip("/") + "/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "max_tokens": 1500,
        "messages": [
            {"role": "system", "content": "你是答卷手写文字识别专家，请严格遵守三条铁律。"},
            {"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64_image}"}},
                {"type": "text", "text": prompt_text},
            ]},
        ],
    }
    resp = requests.post(url, headers=headers, json=payload, timeout=120)
    if resp.status_code != 200:
        print(f"❌ API 返回 {resp.status_code}: {resp.text[:500]}")
        sys.exit(1)
    data = resp.json()
    content = data["choices"][0]["message"]["content"]
    return content


def main():
    raise SystemExit(
        "此历史 VLM 探针已停用：它依赖过期数据库配置并可能上传答卷图像；"
        "请勿运行。详情见 planning/legacy-exam-grading-inventory-2026-12-11.md。")


if __name__ == "__main__":
    main()
