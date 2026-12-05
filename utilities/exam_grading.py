"""AI 批改功能模块。

提供答卷批改的核心功能：
1. 图像预处理（消除批改痕迹、增强手写对比度）
2. 移除原有批改痕迹（检测 + 图像预处理）
3. 识别答卷中各题作答区域
4. 与标准答案对比评分
5. 生成每道题的详细点评
6. 生成完整批改报告
"""

import io
import json
import os
import hashlib
import logging
from PIL import Image, ImageFilter, ImageEnhance

import numpy as np

from utilities import llm

logger = logging.getLogger(__name__)


# —— 图像预处理：消除批改痕迹 ——

def remove_colored_marks_pil(images):
    """消除批改痕迹（彩色像素 → 浅黄覆盖），同时增强手写对比度。

    学生答卷的手写**默认只可能是黑笔**；其他任何颜色（红、粉、蓝、绿、紫）
    都是批改痕迹（勾叉、分数、圈画、评语）或干扰色。

    新方案对比原白色覆盖：
    - 原方案：直接用白色覆盖 → 红笔消除了，但覆盖区域边缘可能丢失部分字迹
    - 新方案：彩色区域 → 浅黄混合覆盖（保留底层纹理）+ 全图对比度增强 + 锐化
    - 效果：红笔变浅黄（VLM 不容易被吸引），黑笔字迹更清晰

    Args:
        images: PIL Image 列表（RGB）

    Returns:
        list: 处理后的 PIL Image 列表（彩色痕迹弱化成浅黄，对比度提升）
    """
    result = []
    for img in images:
        # 1. 识别彩色像素（HSV 饱和度 S >= 25）
        hsv = img.convert("HSV")
        _h, s, _v = hsv.split()
        colored_mask = s.point(lambda x: 255 if x >= 25 else 0)
        colored_mask = colored_mask.filter(ImageFilter.MaxFilter(3))

        # 2. 彩色区域 → 浅黄混合覆盖（保留底层纹理 70% + 浅黄 30%）
        light_yellow = Image.new("RGB", img.size, (255, 248, 200))
        dimmed = Image.blend(img, light_yellow, 0.3)
        out = Image.composite(dimmed, img, colored_mask)

        # 3. 全图对比度增强 + 锐化（让铅笔/黑笔字迹更清晰）
        out = ImageEnhance.Contrast(out).enhance(1.5)
        out = out.filter(ImageFilter.SHARPEN)

        result.append(out)

    return result


def enhance_handwriting(images):
    """增强手写对比度：灰度化 + 自适应对比度 + 轻模糊去噪。
    
    Args:
        images: PIL Image 列表
    
    Returns:
        list: 增强后的 PIL Image 列表
    """
    result = []
    for img in images:
        # 对比度增强
        enhancer = ImageEnhance.Contrast(img)
        img = enhancer.enhance(1.35)  # +35% 对比度
        
        # 轻度锐化让字迹更清晰
        img = img.filter(ImageFilter.UnsharpMask(radius=1.2, percent=110, threshold=2))
        
        result.append(img)
    
    return result


# —— 答卷版面预扫描 + 切分 ——

def _detect_center_column(gray_arr):
    """在灰度图上找"左右栏中缝"（白色竖直通道）。

    原理：整张答卷的黑色像素密度分布沿 x 轴有明显的双峰
    （左栏内容区 + 右栏内容区），中间夹着一段密度极低的白色通道。

    关键修正：先锁定"有效内容区"（排除左右装订边的大片空白），
    然后在内容范围内找白色通道，选最宽的那个。

    Returns:
        tuple|None: (mid_x, content_left_end, content_right_start)
        找不到中缝时返回 None
    """
    h, w = gray_arr.shape
    mask = gray_arr < 90  # 黑色印刷体阈值
    col_density = mask.sum(axis=0) / h

    # 1. 找有效内容区边界（装订边空白 → 有实际内容的过渡点）
    # 内容左边界：从左往右，密度首次连续超过 threshold 的位置
    # 内容右边界：从右往左，密度首次连续超过 threshold 的位置
    threshold = 0.008
    run_len = 10  # 连续 N 列都超过才确认

    content_left = None
    for x in range(w):
        if col_density[x] > threshold:
            # 检查接下来 run_len 列都 > threshold
            if x + run_len < w and all(col_density[x:x+run_len] > threshold):
                content_left = x
                break

    content_right = None
    for x in range(w - 1, -1, -1):
        if col_density[x] > threshold:
            if x - run_len >= 0 and all(col_density[x-run_len+1:x+1] > threshold):
                content_right = x
                break

    if content_left is None or content_right is None or content_right - content_left < 100:
        return None  # 内容区太窄或没找到

    # 2. 在内容区内部找白色通道（连续低密度列）
    #    排除掉内容区的左右边界各 10px，避免边界噪声
    search_start = content_left + 20
    search_end = content_right - 20

    in_white = False
    white_start = 0
    white_channels = []

    for x in range(search_start, search_end):
        if col_density[x] < 0.005:
            if not in_white:
                in_white = True
                white_start = x
        else:
            if in_white:
                in_white = False
                width = x - white_start
                if width > 20:
                    white_channels.append((white_start, x, width))
    if in_white:
        width = search_end - white_start
        if width > 20:
            white_channels.append((white_start, search_end, width))

    if not white_channels:
        return None

    # 3. 选在内容区中间位置的最宽白色通道
    #    过滤：中心位置必须在内容区的 25%-75% 范围内
    mid_content = (content_left + content_right) / 2
    best = None
    best_score = -1

    for ws, we, ww in white_channels:
        channel_mid = (ws + we) / 2
        # 位置分数：越靠近内容中心越好，越宽越好
        position_penalty = abs(channel_mid - mid_content) / (content_right - content_left)
        width_score = ww / (content_right - content_left)
        score = width_score - position_penalty * 0.5
        if score > best_score:
            best_score = score
            best = (ws, we)

    if not best:
        return None

    mid_x = (best[0] + best[1]) // 2
    logger.info(f"[prescan] 中缝检测: mid_x={mid_x}, 通道={best}, 内容区=[{content_left},{content_right}]")
    return mid_x, best[0], best[1]


def _find_score_bars(gray_arr):
    """扫描灰度图上所有分数栏位置（空心正方形特征）。

    分数栏特征：
    1. 一行里有 >=6 个规则宽度的黑色竖线段（正方形的左右边框）
    2. 连续 >=2 行都有此特征（正方形有上下边框）
    3. 黑色段宽度变异系数 <0.5（印刷体特征，手写宽度差异大）

    Returns:
        list: [{"center_y", "start_y", "end_y", "x_min", "x_max", "center_x", "segments"}, ...]
    """
    h, w = gray_arr.shape
    mask = gray_arr < 90
    bars = []
    y = 0

    while y < h:
        row = mask[y]

        # 提取这一行所有黑色段（宽度 2-20px = 空心正方形的边框粗细）
        segs = []
        in_seg = False
        seg_start = 0
        for x in range(w):
            if row[x] and not in_seg:
                in_seg = True
                seg_start = x
            elif not row[x] and in_seg:
                in_seg = False
                sw = x - seg_start
                if 2 <= sw <= 20:
                    segs.append((seg_start, sw))
        if in_seg:
            sw = w - seg_start
            if 2 <= sw <= 20:
                segs.append((seg_start, sw))

        # 分数栏行的最低条件
        if len(segs) >= 6:
            widths = [s[1] for s in segs]
            mean_w = np.mean(widths)
            cv = np.std(widths) / mean_w if mean_w > 0 else 999

            # 连续行验证
            match_rows = 1
            for dy in range(1, 5):
                if y + dy >= h:
                    break
                row2 = mask[y + dy]
                segs2 = []
                in_s2 = False
                for x in range(w):
                    if row2[x] and not in_s2:
                        in_s2 = True
                        ss = x
                    elif not row2[x] and in_s2:
                        in_s2 = False
                        sw2 = x - ss
                        if 2 <= sw2 <= 20:
                            segs2.append((ss, sw2))
                if len(segs2) >= 6:
                    match_rows += 1
                else:
                    break

            if match_rows >= 2 and cv < 0.5:
                if not bars or y - bars[-1]["center_y"] > 15:
                    seg_xs = [s[0] for s in segs]
                    end_y = y + match_rows - 1
                    bars.append({
                        "start_y": y,
                        "end_y": end_y,
                        "center_y": (y + end_y) // 2,
                        "x_min": min(seg_xs),
                        "x_max": max(seg_xs),
                        "center_x": (min(seg_xs) + max(seg_xs)) // 2,
                        "segments": len(segs),
                    })
                y += match_rows
                continue
        y += 1

    return bars


def _derive_boxes_from_bars(bars, top_start, bottom_end):
    """从一排分数栏位置推导大题框边界。

    逻辑：每道大题框的顶边 = 上一个分数栏的中心y（或top_start），
    底边 = 下一个分数栏的中心y（或bottom_end）- 间隙。

    过滤：框高 < 40px 的视为噪声丢弃。

    Returns:
        list: [{"y", "h", "top_bar_y", "bottom_bar_y"}, ...]
    """
    ys = sorted([b["center_y"] for b in bars])
    if not ys:
        return []

    # 构建 y 序列：顶部起点 + 所有分数栏中心 + 底部终点
    box_ys = [top_start] + ys + [bottom_end]

    boxes = []
    for i in range(len(box_ys) - 1):
        top = box_ys[i] - 2
        bot = box_ys[i + 1] - 5
        h_px = bot - top
        if h_px >= 40:
            boxes.append({
                "y": top,
                "h": h_px,
                "top_bar_y": box_ys[i],
                "bottom_bar_y": box_ys[i + 1],
            })
    return boxes


def prescan_and_split(images, upscale=3):
    """对答卷图像做版面预扫描 + 自动切分。

    处理流程：
    1. 用 scale=upscale 把原图放大（让分数栏在检测时有足够像素）
    2. 在放大图上找左右栏中缝（白色竖直通道）
    3. 在每栏内独立扫描分数栏（空心正方形特征）
    4. 从分数栏位置推导大题框边界
    5. 把放大图切分成多张子图（左栏、右栏等）
    6. 坐标映射回原图尺寸

    Args:
        images: PIL Image 列表（原图，RGB）
        upscale: 放大倍数（默认3，让分数栏在检测时有足够像素）

    Returns:
        list|None: 切分后的子图列表，每项是：
        {
            "image": PIL Image (放大后的子图),
            "orig_bbox": [x, y, w, h],  # 子图在原图上的位置
            "local_bboxes": [...]  # 预扫描找到的大题框（局部坐标）
        }
        预扫描失败时返回 None（让调用方 fallback 到原图模式）
    """
    all_splits = []
    success = True

    for page_idx, img in enumerate(images):
        w_orig, h_orig = img.size

        # 放大
        scale = upscale
        big = img.resize((w_orig * scale, h_orig * scale), Image.LANCZOS)
        gray = np.array(big.convert("L"))
        H, W = gray.shape

        # 1. 找左右栏中缝
        mid_info = _detect_center_column(gray)

        if mid_info:
            mid_x, col_left_end, col_right_start = mid_info

            # 分左右栏独立扫描
            left_arr = gray[:, :mid_x]
            right_arr = gray[:, mid_x:]

            left_bars = _find_score_bars(left_arr)
            # 右栏的分数栏 x 需要加 mid_x 偏移
            right_bars = _find_score_bars(right_arr)
            for b in right_bars:
                b["x_min"] += mid_x
                b["x_max"] += mid_x
                b["center_x"] += mid_x

            logger.info(f"[prescan] 第{page_idx}页双栏: 中缝x={mid_x}, "
                        f"左栏{len(left_bars)}个分数栏, 右栏{len(right_bars)}个分数栏")

            # 推导左栏大题框
            # 左栏 x 范围：去掉左边装订边
            left_x1 = 80  # scale=3 下装订边大约 80px
            left_x2 = col_left_end + 10
            if left_bars:
                left_boxes = _derive_boxes_from_bars(left_bars, top_start=240, bottom_end=H - 10)
                all_splits.append({
                    "page_index": page_idx,
                    "image": big.crop((left_x1, 0, left_x2, H)),
                    "orig_bbox": [
                        int(left_x1 / scale), 0,
                        int((left_x2 - left_x1) / scale),
                        int(H / scale),
                    ],
                    "offset_x": left_x1,
                    "offset_y": 0,
                    "scale": scale,
                    "column": "left",
                    "boxes": left_boxes,
                })

            # 右栏 x 范围
            right_x1 = col_right_start - 5
            right_x2 = W - 80
            if right_bars:
                right_boxes = _derive_boxes_from_bars(right_bars, top_start=240, bottom_end=H - 10)
                # 右栏 boxes 的 y 坐标已经是大图全局坐标，不用再改
                all_splits.append({
                    "page_index": page_idx,
                    "image": big.crop((right_x1, 0, right_x2, H)),
                    "orig_bbox": [
                        int(right_x1 / scale), 0,
                        int((right_x2 - right_x1) / scale),
                        int(H / scale),
                    ],
                    "offset_x": right_x1,
                    "offset_y": 0,
                    "scale": scale,
                    "column": "right",
                    "boxes": right_boxes,
                })

        else:
            # 单栏模式：整张图作为一个子图
            bars = _find_score_bars(gray)
            logger.info(f"[prescan] 第{page_idx}页单栏: {len(bars)}个分数栏")
            boxes = _derive_boxes_from_bars(bars, top_start=240, bottom_end=H - 10)
            all_splits.append({
                "page_index": page_idx,
                "image": big,
                "orig_bbox": [0, 0, w_orig, h_orig],
                "offset_x": 0,
                "offset_y": 0,
                "scale": scale,
                "column": "single",
                "boxes": boxes,
            })

    # 如果没切出任何有效子图，返回 None 让上层 fallback
    if not all_splits:
        return None

    return all_splits


# —— Prompt ——

# 移除批改痕迹的 prompt（辅助确认）
REMOVE_MARKS_PROMPT = """你是一个答卷分析助手。请快速扫描这张答卷，判断是否存在老师批改痕迹。

批改痕迹包括（红色/粉色/绿色/紫色墨水）：
- 勾(√)、叉(×)、圈画
- 分数标注（如 "-2"、"+3"、"5/10"）
- 老师的批注或评语
- 评分符号或等级标记

请返回 JSON：
{{
  "has_marks": true/false,
  "marks_summary": "一句话描述，如 '多处红笔勾叉和分数标注' 或 '未发现明显批改痕迹'",
  "writing_legibility": "清晰/一般/较差 —— 学生字迹是否容易辨认"
}}"""

# 题目区域识别 prompt —— 红线强化：只提取学生书写、宁空不编
IDENTIFY_REGIONS_PROMPT = """你是答卷手写文字识别专家。你的唯一任务是：从答卷页面图像中找到学生**手写**的作答内容，转写成文字。

═══════════════════════════════════════════════════════════════
【三条铁律 —— 违反任何一条即判定失败】
═══════════════════════════════════════════════════════════════

铁律 1 —— 印刷体 ≠ 学生答案：
  答卷上同时存在【印刷体题干/选项/提示语】和【学生手写作答】。
  印刷体（试卷本身印好的文字）**绝对不是**学生答案，一律忽略！
  只有黑色的、手写的（字迹有起伏、有潦草感）才是学生写的。
  反例：题干印着"同种电荷相互排斥" → 这是印刷体，不是学生答案。

铁律 2 —— 宁空不编：
  如果某道题在答卷上**找不到明确的黑色手写内容**，
  返回 student_answer: ""（空字符串），completeness: "空白"。
  **绝对禁止**：
  ✗ 根据题干内容脑补学生可能写了什么
  ✗ 从标准答案里抄知识点当作学生答案
  ✗ 从相邻题目的印刷体选项里摘出字母当作学生选择
  ✗ 把批改痕迹的勾叉当作学生答案

铁律 3 —— 彩色 = 干扰，一律忽略：
  答卷上所有非黑色的痕迹（红/粉/蓝/绿/紫）都是批改痕迹或干扰，
  全部忽略，不要识别为学生书写。

═══════════════════════════════════════════════════════════════

已知本次考试的题目结构：
{questions}

请逐个定位每道题（含每一个小问）的**黑色手写**作答区域，返回 JSON：
{{
  "regions": [
    {{
      "question_key": "题目key，如 q0.1 或 q7_1",
      "question_no": "题号，如 1(1)",
      "found": true/false,
      "student_answer": "学生黑色手写的实际内容，转文字。找不到则留空字符串",
      "answer_type": "文字/公式/图形/混合/空白",
      "completeness": "完整/部分/空白",
      "notes": "识别备注，如 '字迹模糊'、'答案在装订线旁'、'未找到手写'、'疑似摘抄印刷体已忽略'"
    }}
  ],
  "marks_detected": true/false,
  "overall_notes": "整体识别备注（20字以内）"
}}

【常见题型定位提示】
- 选择题：学生在选项括号/横线处手写的 A/B/C/D 字母（黑色手写）
- 填空题：学生在横线上填写的黑色手写内容
- 计算题：学生写的公式、代入数据、计算过程、最终结果
- 作图题：学生画的电路图/光路图/受力图（黑色手绘线条）"""

# 单题批改 prompt
GRADE_QUESTION_PROMPT = """你是考试批改老师。请对照标准答案，批改学生的作答。

题目信息：
- 题号：{question_no}
- 题干：{stem}
- 标准答案：{standard_answer}
- 满分：{full_score}
{scoring_points}

学生作答：
{student_answer}

请进行批改并返回 JSON：
{{
  "score": 得分（数字，0 到满分之间），
  "max_score": 满分,
  "is_correct": true/false（是否完全正确）,
  "is_partial": true/false（是否部分正确）,
  "scoring_details": [
    {{
      "point": "得分点描述",
      "max_score": 该点满分,
      "earned": 该点得分,
      "reason": "给分/扣分原因"
    }}
  ],
  "comment": "详细点评（包含：正确的地方、错误分析、改进建议，2-4句话）",
  "error_type": "错误类型（如：计算错误/概念错误/步骤遗漏/表达不清/完全正确/空白）",
  "key_feedback": "一句话核心反馈（给学生看的）"
}}

批改原则：
1. 客观公正，按评分点逐项评分
2. 对部分正确的答案合理给分
3. 点评要具体，指出错在哪里、为什么错
4. 鼓励学生，指出值得肯定的地方
5. 空白或无关作答给 0 分
"""

# 批量批改 prompt（一次处理多题）
BATCH_GRADE_PROMPT = """你是考试批改老师。请对照标准答案，批改学生的多道题目作答。

考试题目和学生作答：
{questions_and_answers}

请对每道题进行批改并返回 JSON：
{{
  "results": [
    {{
      "question_key": "题目key",
      "score": 得分,
      "max_score": 满分,
      "is_correct": true/false,
      "is_partial": true/false,
      "scoring_details": [
        {{"point": "得分点", "max_score": 分值, "earned": 得分, "reason": "原因"}}
      ],
      "comment": "详细点评（2-4句话）",
      "error_type": "错误类型",
      "key_feedback": "一句话核心反馈"
    }}
  ],
  "total_score": 总得分,
  "total_max": 总满分,
  "overall_comment": "整体评价（3-5句话，包含优点、主要问题、改进方向）"
}}

批改原则：
1. 客观公正，按评分点逐项评分
2. 对部分正确的答案合理给分
3. 点评要具体，指出错在哪里、为什么错
4. 鼓励学生，指出值得肯定的地方
5. 空白或无关作答给 0 分
"""


def _image_part(mime, data):
    """Create image content part for VLM."""
    import base64
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(data).decode()}"}}


def load_answer_sheet(path):
    """加载答卷图像，返回 PIL Image 列表（PDF 转为多页图像）。
    
    使用系统已有的 pdfium 库处理 PDF。
    """
    from .pdfgrade import pdf_page_count, render_page_jpeg
    
    images = []
    if path.lower().endswith('.pdf'):
        # 使用 pdfium 渲染 PDF
        page_count = pdf_page_count(path)
        if not page_count:
            raise ValueError("无法读取 PDF 文件或文件为空")
        
        for page_no in range(1, page_count + 1):
            jpeg_data = render_page_jpeg(path, page_no, scale=1.5, quality=90)
            if jpeg_data:
                img = Image.open(io.BytesIO(jpeg_data))
                images.append(img)
            else:
                raise ValueError(f"无法渲染 PDF 第 {page_no} 页")
    else:
        # 直接加载图片
        img = Image.open(path)
        img.load()
        images.append(img)
    
    return images


def detect_grading_marks(images, api_url, api_key, model, usage_hook=None):
    """检测答卷上的批改痕迹。
    
    Returns:
        dict: {"has_marks": bool, "marks": [...], "student_writing_analysis": str}
    """
    content = [{"type": "text", "text": REMOVE_MARKS_PROMPT}]
    
    for i, img in enumerate(images[:3]):  # 最多检查前3页
        output = io.BytesIO()
        img.convert("RGB").save(output, format="JPEG", quality=85)
        content.append({"type": "text", "text": f"答卷第 {i+1} 页："})
        content.append(_image_part("image/jpeg", output.getvalue()))
    
    reply, finish, error = llm.chat(api_url, api_key, model, content, max_tokens=4096,
                                    usage_hook=usage_hook, stage="grading.detect_marks")
    
    if error:
        return {"has_marks": False, "marks": [], "error": error}
    
    result = llm.extract_json(reply)
    if not isinstance(result, dict):
        return {"has_marks": False, "marks": [], "error": "解析失败"}
    
    return result


# —— 两层定位 Prompt ——

# 第一层：大题框定位 —— 只找位置，不识别内容
LOCATE_BOXES_PROMPT = """你是答卷版面分析专家。任务：在答卷页面上，找到每道**大题**的答题区域。

═══════════════════════════════════════════════════════════════
【大题框的视觉识别锚点 —— 必须同时满足至少2个】
═══════════════════════════════════════════════════════════════

【锚点1 —— 顶部分数栏】（90%的大题都有，最稳定）
  • 位置：大题框的最顶部，紧贴框的上边框
  • 形状：横向排列的**空心正方形**（黑印刷体描边，内部留白）
  • 数字规则：正方形**上方印刷着从右向左递减的整数**——
    最右侧永远是「0」，往左依次是「1」「2」...「N」
    N是本题满分（可能是6、8、10等，看数字的最大值）
  • 批改痕迹：红笔的「-N」减分标记，写在最右侧「0」的上方

【锚点2 —— 左上角印刷体题号】（所有大题都有）
  • 位置：框的左上角，紧贴左侧和顶部边框
  • 格式：`[阿拉伯数字].([小阿拉伯数字])` 如「4.(1)」；
    只有1小问时就是 `[阿拉伯数字].` 如「6.」
  • 特征：黑印刷体、规整宋体/黑体、无连笔、笔画粗细均匀

【锚点3 —— 黑色实线边框】（所有大题都有）
  • 整个大题区域被 1-2px 粗的黑印刷体实线矩形包围
  • 相邻大题框之间有白色间隙，不会直接贴合

【反例 —— 约10%的大题没有分数栏！】
  • 这些大题通常**紧邻上一道大题的正下方**，顶边就是上一题的底边
  • 此时只能靠「左上角题号 + 黑色实线边框」两个锚点来识别
  • 绝对不能漏！因为题号列表里仍然有这道题

═══════════════════════════════════════════════════════════════
【布局模式检测】
═══════════════════════════════════════════════════════════════

答卷可能是以下任何一种布局，先扫描全图判断：
  • 单栏：所有大题上下排列，贯穿页面全宽
  • 双栏：左栏有N道题，右栏有N道题，左右两栏同时从上往下开始
  • 拼接图：多张答题卡页面竖向拼成一张长图（如4页→1张），页面之间有明显的分数栏数字重置

═══════════════════════════════════════════════════════════════
【输出要求】
═══════════════════════════════════════════════════════════════

已知本题卷的大题列表：
{major_questions}

你需要找到每道大题框的边界 (bounding box)，格式为 [x, y, w, h]：
  • x, y: 大题框左上角坐标（像素，相对于整张图像）
  • w, h: 大题框的宽度和高度（像素）

边界判定规则：
  • 顶边：分数栏顶边 → 没有分数栏时用印刷体题号的顶边
  • 左边：黑色实线框的左边 → 一般紧贴答题卡的左边缘或双栏分界
  • 右边：黑色实线框的右边
  • 底边：下一道大题框的顶边 → 没有下一题时看黑色实线框的底边或分数栏底边

请返回 JSON：
{{
  "pages": [
    {{
      "page_index": 0,
      "image_size": [宽, 高],
      "layout_mode": "单栏/双栏/拼接图",
      "boxes": [
        {{
          "question_no": "4",
          "question_title": "计算题（共8分）",
          "bbox": [x, y, w, h],
          "has_score_bar": true,
          "notes": "锚点来源：分数栏+题号+边框"
        }}
      ]
    }}
  ],
  "layout_notes": "整体布局描述（如：'双栏各5题，拼接图含2页'、'单栏10题正常单页'）"
}}

如果某道大题找不到明确的框，bbox 返回 null，notes 里说明原因。
答题卡上的「选择题填涂区」如果是表格形式，也视为一个大题框。"""

# 第二层：大题框内识别 —— 只看裁好的局部图
IDENTIFY_IN_BOX_PROMPT = """你是答卷手写文字识别专家。这张图片是从答卷上**裁切**下来的某道大题的答题区域。

═══════════════════════════════════════════════════════════════
【三条铁律 —— 违反任何一条即判定失败】
═══════════════════════════════════════════════════════════════

铁律 1 —— 印刷体 ≠ 学生答案：
  印刷体（试卷本身印好的文字、题号、标题）**绝对不是**学生答案，一律忽略！
  只有黑色的、手写的才是学生写的。
  反例：题号"4."或标题"计算题" → 这是印刷体，不是学生答案。

铁律 2 —— 宁空不编：
  找不到明确的黑色手写内容 → 返回空字符串。
  **绝对禁止**：从题干/标准答案里抄内容当作学生答案。

铁律 3 —— 彩色 = 干扰：
  所有非黑色痕迹（红/粉/蓝/绿/紫）都是批改痕迹，一律忽略。

═══════════════════════════════════════════════════════════════

当前大题的小问结构：
{subquestions}

请逐个定位每个小问的**黑色手写**作答，返回 JSON：
{{
  "regions": [
    {{
      "question_key": "小问 key，如 q0_4_1",
      "question_no": "小问题号，如 4(1)",
      "found": true/false,
      "student_answer": "学生黑色手写的实际内容，转文字。找不到则留空",
      "answer_type": "文字/公式/图形/混合/空白",
      "completeness": "完整/部分/空白",
      "notes": "识别备注（如：字迹模糊、框太小看不清等）"
    }}
  ],
  "marks_detected": true/false,
  "overall_notes": "整体备注"
}}

最后一条红线：
- 如果这张裁出来的图片太小、内容太少、或完全看不清 → 所有小问都返回 found=false，notes 里说明原因（不要脑补下面其他框里的内容！）"""


def _flatten_questions(questions):
    """把题目结构拍平成小问列表。"""
    flat = []
    for q in questions:
        q_key = q.get("key") or q.get("no")
        q_no = q.get("source_no") or q.get("no")
        parts = q.get("subquestions") or []
        if parts:
            for i, p in enumerate(parts):
                flat.append({
                    "key": p.get("key") or f"{q_key}.{i+1}",
                    "no": p.get("source_no") or p.get("no") or f"{q_no}({i+1})",
                    "stem": (p.get("stem") or "")[:80],
                    "parent_key": q_key,
                    "parent_no": q_no,
                })
        else:
            flat.append({"key": q_key, "no": q_no, "stem": (q.get("stem") or "")[:80], "parent_key": None})
    return flat


def _major_questions_summary(questions):
    """构建大题列表（用于第一层定位）。"""
    majors = []
    for q in questions:
        q_key = q.get("key") or q.get("no")
        q_no = q.get("source_no") or q.get("no")
        parts = q.get("subquestions") or []
        sub_count = len(parts) if parts else 0
        majors.append({
            "question_key": q_key,
            "question_no": q_no,
            "subquestions_count": sub_count,
            "subquestions": [
                {"key": p.get("key") or f"{q_key}.{i+1}", "no": p.get("source_no") or p.get("no") or f"{q_no}({i+1})"}
                for i, p in enumerate(parts)
            ] if parts else []
        })
    return majors


def _crop_box(img, bbox):
    """从 PIL Image 上裁 bbox 区域，加 5% padding。"""
    if not bbox or len(bbox) != 4:
        return None
    x, y, w, h = bbox
    pad_x = int(w * 0.05)
    pad_y = int(h * 0.05)
    x1 = max(0, x - pad_x)
    y1 = max(0, y - pad_y)
    x2 = min(img.width, x + w + pad_x)
    y2 = min(img.height, y + h + pad_y)
    return img.crop((x1, y1, x2, y2))


def identify_answer_regions(images, questions, api_url, api_key, model, usage_hook=None):
    """识别答卷中各题的作答区域和内容（两层定位）。

    第一层：用 VLM 在整页上定位每道**大题**的答题框（bbox）。
    第二层：把每个大题框裁出来，单独发给 VLM 识别里面所有小问的学生作答。

    这样做的好处：
    - 每次 VLM 只处理一个大题的局部图，认知负担小
    - 大图被切成小图后，局部细节（字迹）更清晰
    - 避免一次性处理太多题目导致 token 耗尽
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    flat_questions = _flatten_questions(questions)
    major_summary = _major_questions_summary(questions)

    # ===== 第一层：大题框定位 =====
    locate_prompt = LOCATE_BOXES_PROMPT.format(
        major_questions=json.dumps(major_summary, ensure_ascii=False, indent=2)
    )

    # --- 分支 A：预扫描切分 + 多张小图分别定位 ---
    splits = None
    try:
        splits = prescan_and_split(images, upscale=3)
    except Exception as e:
        logger.warning(f"[prescan] 预扫描异常，走原图模式: {e}")

    all_boxes = []
    layout_notes = []

    if splits:
        logger.info(f"[prescan] 切分成功: {len(splits)} 张子图，开始分别定位")

        for split_idx, split in enumerate(splits):
            sub_img = split["image"]
            offset_x = split["offset_x"]
            offset_y = split["offset_y"]
            scale = split["scale"]
            page_idx = split["page_index"]
            column = split["column"]
            page_img = images[page_idx]
            orig_w, orig_h = page_img.size

            sub_content = [{"type": "text", "text": locate_prompt}]
            buf = io.BytesIO()
            sub_img.convert("RGB").save(buf, format="JPEG", quality=90)
            hint = (
                f"答卷第 {page_idx+1} 页 · "
                f"{'左栏' if column=='left' else ('右栏' if column=='right' else '整页')}"
                f"（子图尺寸 {sub_img.width}×{sub_img.height}，"
                f"原图 {orig_w}×{orig_h}，"
                f"全局偏移 (+{offset_x//scale}, +{offset_y//scale})px）："
            )
            sub_content.append({"type": "text", "text": hint})
            sub_content.append(_image_part("image/jpeg", buf.getvalue()))

            sub_usage_hook = usage_hook
            reply, finish, error = llm.chat(
                api_url, api_key, model, sub_content, max_tokens=65536,
                usage_hook=sub_usage_hook,
                stage=f"grading.locate_boxes.split_{split_idx}",
            )

            if error:
                logger.warning(f"[prescan] 子图{split_idx}定位失败: {error}")
                continue

            sub_result = llm.extract_json(reply)
            if not isinstance(sub_result, dict):
                continue
            if sub_result.get("layout_notes"):
                layout_notes.append(str(sub_result["layout_notes"]))

            for page in sub_result.get("pages", []):
                for box in page.get("boxes", []):
                    box_local = box.get("bbox")
                    if not box_local:
                        continue
                    lx, ly, lw, lh = box_local
                    # 子图局部坐标 → 大图全局坐标 → 原图坐标
                    gx_big = lx + offset_x
                    gy_big = ly + offset_y
                    gx_orig = gx_big // scale
                    gy_orig = gy_big // scale
                    gw_orig = lw // scale
                    gh_orig = lh // scale

                    all_boxes.append({
                        "question_key": box.get("question_key") or box.get("question_no"),
                        "question_no": box.get("question_no"),
                        "bbox": [gx_orig, gy_orig, gw_orig, gh_orig],
                        "page_index": page_idx,
                    })

    else:
        # --- 分支 B：原图模式（预扫描未启用或失败）---
        logger.info("[prescan] 未切分，走原图定位模式")

        locate_content = [{"type": "text", "text": locate_prompt}]
        for i, img in enumerate(images):
            buf = io.BytesIO()
            img.convert("RGB").save(buf, format="JPEG", quality=85)
            locate_content.append({"type": "text", "text": f"答卷第 {i+1} 页（{img.width}×{img.height}）："})
            locate_content.append(_image_part("image/jpeg", buf.getvalue()))

        reply, finish, error = llm.chat(api_url, api_key, model, locate_content, max_tokens=65536,
                                        usage_hook=usage_hook, stage="grading.locate_boxes")
        if error:
            return {"regions": [], "error": f"大题框定位失败：{error}"}

        locate_result = llm.extract_json(reply)
        if not isinstance(locate_result, dict):
            return {"regions": [], "error": "大题框定位解析失败"}
        if locate_result.get("layout_notes"):
            layout_notes.append(str(locate_result["layout_notes"]))

        page_boxes = locate_result.get("pages", [])
        for page in page_boxes:
            page_idx = page.get("page_index", 0)
            for box in page.get("boxes", []):
                all_boxes.append({
                    "question_key": box.get("question_key") or box.get("question_no"),
                    "question_no": box.get("question_no"),
                    "bbox": box.get("bbox"),
                    "page_index": page_idx,
                })

    if not all_boxes:
        # 兜底：如果没定位到大题框，退回到单页多题模式
        return _identify_all_at_once(images, flat_questions, api_url, api_key, model, usage_hook)

    # ===== 第二层：每个大题框独立识别 =====
    # 构建大题 → 小问映射
    major_to_subs = {}
    for fq in flat_questions:
        parent = fq.get("parent_key")
        key = parent or fq["key"]
        major_to_subs.setdefault(key, []).append(fq)

    all_regions = []

    def _process_box(box_info):
        """处理单个大题框：裁图 + VLM 识别。"""
        box_key = box_info["question_key"]
        page_idx = box_info["page_index"]
        bbox = box_info["bbox"]

        if page_idx >= len(images) or not bbox:
            return []

        page_img = images[page_idx]
        cropped = _crop_box(page_img, bbox)
        if cropped is None:
            return []

        subs = major_to_subs.get(box_key) or []
        if not subs:
            return []

        subs_desc = json.dumps([
            {"key": s["key"], "no": s["no"], "stem_preview": s["stem"]}
            for s in subs
        ], ensure_ascii=False, indent=2)

        box_prompt = IDENTIFY_IN_BOX_PROMPT.format(subquestions=subs_desc)
        buf = io.BytesIO()
        cropped.convert("RGB").save(buf, format="JPEG", quality=90)
        content = [
            {"type": "text", "text": box_prompt},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{__import__('base64').b64encode(buf.getvalue()).decode()}"}},
        ]

        reply2, finish2, error2 = llm.chat(api_url, api_key, model, content, max_tokens=16384,
                                           usage_hook=usage_hook, stage="grading.identify_in_box")

        if error2:
            # 失败时标记所有小问为空白
            return [{
                "question_key": s["key"], "question_no": s["no"],
                "found": False, "student_answer": "", "answer_type": "空白",
                "completeness": "空白", "notes": f"识别失败：{error2}"
            } for s in subs]

        result2 = llm.extract_json(reply2)
        if isinstance(result2, dict):
            return result2.get("regions", [])
        return []

    # 并行处理所有大题框
    with ThreadPoolExecutor(max_workers=min(3, len(all_boxes))) as pool:
        futures = {pool.submit(_process_box, b): b for b in all_boxes}
        for future in as_completed(futures):
            try:
                regions = future.result()
                all_regions.extend(regions)
            except Exception as e:
                box = futures[future]
                for subs in major_to_subs.get(box["question_key"], []):
                    all_regions.append({
                        "question_key": subs["key"], "question_no": subs["no"],
                        "found": False, "student_answer": "", "answer_type": "空白",
                        "completeness": "空白", "notes": f"处理异常：{e}"
                    })

    # 确保所有小问都有结果（没框的 → 兜底为空）
    result_keys = {r["question_key"] for r in all_regions}
    for fq in flat_questions:
        if fq["key"] not in result_keys:
            all_regions.append({
                "question_key": fq["key"], "question_no": fq["no"],
                "found": False, "student_answer": "", "answer_type": "空白",
                "completeness": "空白", "notes": "未找到对应大题框"
            })

    return {
        "regions": all_regions,
        "overall_notes": "；".join(dict.fromkeys(layout_notes)) or "两层定位完成",
        "boxes_located": len(all_boxes),
        "total_questions": len(flat_questions),
    }


def _identify_all_at_once(images, flat_questions, api_url, api_key, model, usage_hook=None):
    """兜底：单层模式 —— 没定位到大题框时退回到整页一次性识别。"""
    prompt = IDENTIFY_REGIONS_PROMPT.format(questions=json.dumps(
        [{"key": fq["key"], "no": fq["no"], "stem_preview": fq["stem"]} for fq in flat_questions],
        ensure_ascii=False, indent=2
    ))
    content = [{"type": "text", "text": prompt}]
    for i, img in enumerate(images):
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="JPEG", quality=85)
        content.append({"type": "text", "text": f"答卷第 {i+1} 页："})
        content.append(_image_part("image/jpeg", buf.getvalue()))

    reply, finish, error = llm.chat(api_url, api_key, model, content, max_tokens=16384,
                                    usage_hook=usage_hook, stage="grading.identify_regions_fallback")
    if error:
        return {"regions": [], "error": error}

    result = llm.extract_json(reply)
    if not isinstance(result, dict):
        return {"regions": [], "error": "解析失败"}
    return result


def grade_questions_batch(questions, student_answers, api_url, api_key, model, usage_hook=None):
    """批量批改多道题目。
    
    Args:
        questions: [{key, no, stem, answer, full_score, scoring_points}, ...]
        student_answers: {question_key: student_answer_text, ...}
        
    Returns:
        dict: {"results": [...], "total_score": N, "total_max": N, "overall_comment": str}
    """
    # 构建批改输入
    qa_list = []
    for q in questions:
        key = q.get("key")
        qa_list.append({
            "question_key": key,
            "question_no": q.get("no") or q.get("source_no"),
            "stem": q.get("stem", ""),
            "standard_answer": q.get("answer", ""),
            "full_score": q.get("full_score") or 0,
            "scoring_points": q.get("scoring_points") or [],
            "student_answer": student_answers.get(key, "（未作答）")
        })
    
    prompt = BATCH_GRADE_PROMPT.format(
        questions_and_answers=json.dumps(qa_list, ensure_ascii=False, indent=2)
    )
    
    content = [{"type": "text", "text": prompt}]
    
    reply, finish, error = llm.chat(api_url, api_key, model, content, max_tokens=32768,
                                    usage_hook=usage_hook, stage="grading.batch_grade")
    
    if error:
        return {"results": [], "error": error}
    
    result = llm.extract_json(reply)
    if not isinstance(result, dict):
        return {"results": [], "error": "解析失败"}
    
    return result


def generate_grading_report(exam, student, questions, grading_result, regions_result):
    """生成完整的批改报告。
    
    Returns:
        dict: 批改报告数据
    """
    results = grading_result.get("results") or []
    regions = regions_result.get("regions") or []
    
    # 构建题目批改详情
    question_details = []
    result_map = {r.get("question_key"): r for r in results}
    region_map = {r.get("question_key"): r for r in regions}
    
    for q in questions:
        q_key = q.get("key")
        parts = q.get("subquestions") or []
        
        if parts:
            # 母题
            parent_detail = {
                "key": q_key,
                "no": q.get("source_no") or q.get("no"),
                "stem": q.get("stem"),
                "is_parent": True,
                "subquestions": []
            }
            for i, p in enumerate(parts):
                p_key = p.get("key") or f"{q_key}.{i+1}"
                result = result_map.get(p_key, {})
                region = region_map.get(p_key, {})
                parent_detail["subquestions"].append({
                    "key": p_key,
                    "no": p.get("source_no") or p.get("no") or f"({i+1})",
                    "stem": p.get("stem"),
                    "standard_answer": p.get("answer"),
                    "full_score": p.get("full_score") or 0,
                    "student_answer": region.get("student_answer", ""),
                    "score": result.get("score", 0),
                    "is_correct": result.get("is_correct", False),
                    "is_partial": result.get("is_partial", False),
                    "comment": result.get("comment", ""),
                    "key_feedback": result.get("key_feedback", ""),
                    "error_type": result.get("error_type", ""),
                    "scoring_details": result.get("scoring_details", [])
                })
            question_details.append(parent_detail)
        else:
            # 独立题目
            result = result_map.get(q_key, {})
            region = region_map.get(q_key, {})
            question_details.append({
                "key": q_key,
                "no": q.get("source_no") or q.get("no"),
                "stem": q.get("stem"),
                "standard_answer": q.get("answer"),
                "full_score": q.get("full_score") or 0,
                "student_answer": region.get("student_answer", ""),
                "score": result.get("score", 0),
                "is_correct": result.get("is_correct", False),
                "is_partial": result.get("is_partial", False),
                "comment": result.get("comment", ""),
                "key_feedback": result.get("key_feedback", ""),
                "error_type": result.get("error_type", ""),
                "scoring_details": result.get("scoring_details", []),
                "is_parent": False
            })
    
    # 统计信息
    total_score = grading_result.get("total_score", 0)
    total_max = grading_result.get("total_max", 0)
    correct_count = sum(1 for r in results if r.get("is_correct"))
    partial_count = sum(1 for r in results if r.get("is_partial") and not r.get("is_correct"))
    wrong_count = len(results) - correct_count - partial_count
    
    # 确保 exam 是 dict（可能是 sqlite3.Row）
    exam_dict = dict(exam) if hasattr(exam, 'keys') else exam
    student_dict = dict(student) if hasattr(student, 'keys') else student
    
    return {
        "exam_id": exam_dict.get("id"),
        "exam_name": exam_dict.get("title", ""),
        "student_id": student_dict.get("id"),
        "student_name": student_dict.get("display_name", ""),
        "total_score": total_score,
        "total_max": total_max,
        "score_percentage": round(total_score / total_max * 100, 1) if total_max > 0 else 0,
        "correct_count": correct_count,
        "partial_count": partial_count,
        "wrong_count": wrong_count,
        "total_questions": len(results),
        "overall_comment": grading_result.get("overall_comment", ""),
        "question_details": question_details,
        "regions_notes": regions_result.get("overall_notes", ""),
        "created_at": None  # 由调用方设置
    }


def run_grading_pipeline(exam, student, questions, answer_sheet_path, api_url, api_key, model, usage_hook=None):
    """执行完整的批改流程。
    
    Args:
        exam: 考试记录
        student: 学生记录
        questions: 题目结构列表
        answer_sheet_path: 答卷文件路径
        
    Returns:
        tuple: (report_dict, error_message)
    """
    # 1. 加载答卷
    try:
        images = load_answer_sheet(answer_sheet_path)
    except Exception as e:
        return None, f"加载答卷失败：{e}"
    
    if not images:
        return None, "答卷文件为空"
    
    # 2. 检测批改痕迹（用原图检测，用于记录是否需要消除）
    marks_result = detect_grading_marks(images, api_url, api_key, model, usage_hook=usage_hook)
    
    # 3. 图像预处理：消除红笔批改痕迹 + 增强手写对比度
    #    detect_grading_marks 用原图检测（看有没有批改），
    #    identify_answer_regions 用干净图识别（避免批改痕迹干扰）
    has_marks = marks_result.get("has_marks", False) if isinstance(marks_result, dict) else False
    processed_images = images
    if has_marks:
        processed_images = remove_colored_marks_pil(images)
    processed_images = enhance_handwriting(processed_images)
    
    # 4. 识别作答区域（用预处理后的干净图像）
    regions_result = identify_answer_regions(processed_images, questions, api_url, api_key, model, usage_hook=usage_hook)
    if regions_result.get("error"):
        return None, f"识别作答区域失败：{regions_result['error']}"
    
    # 4. 构建题目列表和学生作答映射
    flat_questions = []
    student_answers = {}
    
    for q in questions:
        q_key = q.get("key") or q.get("no")
        parts = q.get("subquestions") or []
        if parts:
            for i, p in enumerate(parts):
                p_key = p.get("key") or f"{q_key}.{i+1}"
                flat_questions.append({
                    "key": p_key,
                    "no": p.get("source_no") or p.get("no") or f"{q.get('source_no', q_key)}({i+1})",
                    "stem": f"{q.get('stem', '')}\n\n{p.get('stem', '')}".strip(),
                    "answer": p.get("answer", ""),
                    "full_score": p.get("full_score") or 0,
                    "scoring_points": p.get("scoring_points") or []
                })
        else:
            flat_questions.append({
                "key": q_key,
                "no": q.get("source_no") or q.get("no"),
                "stem": q.get("stem", ""),
                "answer": q.get("answer", ""),
                "full_score": q.get("full_score") or 0,
                "scoring_points": q.get("scoring_points") or []
            })
    
    # 从识别结果中提取学生作答
    for region in regions_result.get("regions", []):
        key = region.get("question_key")
        if key and region.get("found"):
            student_answers[key] = region.get("student_answer", "")
    
    # 5. 批量批改
    grading_result = grade_questions_batch(flat_questions, student_answers, api_url, api_key, model, usage_hook=usage_hook)
    if grading_result.get("error"):
        return None, f"批改失败：{grading_result['error']}"
    
    # 6. 生成报告
    report = generate_grading_report(exam, student, questions, grading_result, regions_result)
    report["marks_detected"] = marks_result.get("has_marks", False)
    report["marks_info"] = marks_result.get("marks", [])
    
    return report, None
