"""测试考试答卷识别 prompt（新 IDENTIFY_REGIONS_PROMPT + 去彩色预处理）。

用法（在服务器容器内）：
  python3 test_exam_grading_vlm.py <答卷图片路径>

或直接跑：
  python3 test_exam_grading_vlm.py

  默认用 /tmp/test_answer.png（需要先上传或 base64 解码）。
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
    api = load_api_config()
    print(f"✅ API 配置: url={api['api_url'][:40]}..., model={api['model']}")

    img_path = sys.argv[1] if len(sys.argv) > 1 else "/tmp/test_answer.png"
    if not os.path.exists(img_path):
        print(f"❌ 图片不存在: {img_path}")
        print("请先把答卷图片上传到 /tmp/，然后：python3 test_exam_grading_vlm.py /tmp/你的图片.png")
        sys.exit(1)
    print(f"✅ 图片: {img_path}")

    # 预处理
    print("🔧 图像预处理（去彩色）...")
    b64_clean = preprocess_image(img_path)

    # 新 prompt
    from utilities.exam_grading import IDENTIFY_REGIONS_PROMPT
    questions = json.dumps([
        {"key": "q0_1", "no": "4(1)", "stem": "已知水的比热容 c水=4.2×10³J/(kg·℃)，天然气热值 q=4.2×10⁷J/m³。温度从 0℃ 升高到 40℃ 时水吸收的热量。",
         "options": ["A.水吸收的热量", "B.天然气完全燃烧放出的热量", "C.效率", "D.以上都不是"]},
        {"key": "q0_2", "no": "4(2)", "stem": "天然气完全燃烧放出的热量。",
         "options": []},
        {"key": "q0_3", "no": "4(3)", "stem": "加热效率 η = Q吸/Q放 × 100%。",
         "options": []},
    ], ensure_ascii=False, indent=2)
    prompt = IDENTIFY_REGIONS_PROMPT.format(questions=questions)
    print(f"📝 Prompt 长度: {len(prompt)} 字符")
    print("=" * 60)
    print(prompt)
    print("=" * 60)

    # 调用 VLM
    print("🤖 调用 VLM...")
    result = call_vlm(api["api_url"], api["api_key"], api["model"], b64_clean, prompt)
    print("\n" + "=" * 60)
    print("📋 VLM 返回：")
    print("=" * 60)
    print(result)
    print("=" * 60)


if __name__ == "__main__":
    main()
