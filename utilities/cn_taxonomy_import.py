"""cn-math-taxonomy → GradeLogy 知识图谱迁移包转换器。

读取 cn-math-taxonomy 仓库的 topics.json 和 dependencies.json，
按学科拆分后为每个学科生成独立的 GradeLogy 迁移包（scope=graph），
导入到 GradeLogy 后即为 11 张独立知识图谱。

使用方法::

    python3 utilities/cn_taxonomy_import.py \\
        --topics /path/to/topics.json \\
        --deps /path/to/dependencies.json \\
        --output /path/to/output_dir

输出目录下会生成 11 个 ZIP 文件，命名格式为
``<学科中文名>-CN-Math-Taxonomy.zip``。

学科 id 前缀自动探测；如需覆盖，使用 ``--prefix`` 参数传入
``旧前缀=学科中文名`` 形式，重复传入可覆盖自动探测结果。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import zipfile
from datetime import datetime, timezone, timedelta
from typing import Any


# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

FORMAT = "gradelogy-kg"
VERSION = 2
SCOPE = "graph"  # cn-math-taxonomy 没有原始资料，仅导出图谱本体

# 旧前缀 → (学科中文名, GradeLogy subject) 的默认映射
# 从 cn-math-taxonomy README / topics.json 样本推断；
# 实际运行时自动探测 topics.json 里的前缀，与以下表做合并。
_DEFAULT_PREFIX_MAP: dict[str, tuple[str, str]] = {
    "cnm": ("数学", "数学"),
    "cne": ("英语", "英语"),
    "cnc": ("语文", "语文"),
    "cnp": ("物理", "物理"),
    "cnch": ("化学", "化学"),
    "cnb": ("生物", "生物"),
    "cnh": ("历史", "历史"),
    "cng": ("地理", "地理"),
    "cnm": ("道德与法治", "道德与法治"),  # 如冲突会被自动覆盖
    "cns": ("科学", "科学"),
    "cnpo": ("思想政治", "思想政治"),
}

# cn-math-taxonomy 知识点 id 前缀正则：cn + 字母 + _
_TOPIC_ID_RE = re.compile(r"^(cn[a-z]+)_(.+)$")


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------

def _now_beijing() -> str:
    tz = timezone(timedelta(hours=8))
    return datetime.now(tz).isoformat(timespec="seconds")


def _normalize_name(name: str) -> str:
    """生成 normalized 字段：去空白、全半角统一、小写字母数字统一。

    GradeLogy 要求同一图谱内 (graph_id, normalized) 唯一。
    """
    name = name.strip()
    # 全角转半角（ASCII 范围）
    half = []
    for ch in name:
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E:
            half.append(chr(code - 0xFEE0))
        elif code == 0x3000:  # 全角空格
            half.append(" ")
        else:
            half.append(ch)
    name = "".join(half).lower()
    # 合并连续空白
    name = re.sub(r"\s+", "", name)
    return name


def _build_definition(topic: dict[str, Any]) -> str:
    """把 cn-math-taxonomy 的富文本字段拼成 GradeLogy definition。

    GradeLogy definition 是单段 TEXT，cn-math-taxonomy 有
    description / mastery_criteria / diagnostic_question / standards 多段，
    统一拼进一个 definition，便于后端展示和后续 LLM 消费。
    """
    parts = []
    if topic.get("description"):
        parts.append(topic["description"].strip())

    criteria = topic.get("mastery_criteria") or []
    if criteria:
        items = [c.strip() for c in criteria if c.strip()]
        if items:
            parts.append("掌握标准：" + "；".join(items))

    diag = topic.get("diagnostic_question") or {}
    if diag.get("question"):
        q = diag["question"].strip()
        a = diag.get("answer", "").strip()
        parts.append(f"诊断题：{q}" + (f"（答案：{a}）" if a else ""))

    return "\n\n".join(parts)


def _build_evidence(dep: dict[str, Any]) -> str:
    """dependencies.json 的 reason 直接当 evidence。"""
    return (dep.get("reason") or "").strip()


def _strength_to_confidence(strength: str | None) -> float:
    """hard → 1.0, soft → 0.6, 未知 → 0.7。"""
    return {"hard": 1.0, "soft": 0.6}.get((strength or "").lower(), 0.7)


def _standards_confidence(topic: dict[str, Any]) -> float:
    """从 standards[].confidence 推导节点 confidence。

    exact → 1.0, partial → 0.6, 无 standards → 0.8（cn-math-taxonomy
    的节点默认质量高，给个合理的默认值）。
    """
    standards = topic.get("standards") or []
    if not standards:
        return 0.8
    best = 0.0
    for s in standards:
        conf = (s.get("confidence") or "").lower()
        best = max(best, {"exact": 1.0, "partial": 0.6, "approx": 0.5}.get(conf, 0.7))
    return best if best > 0 else 0.8


def _dedupe_normalized(nodes: list[dict]) -> None:
    """同一图谱内 normalized 不能重复；重复的加后缀消歧。"""
    seen: dict[str, int] = {}
    for node in nodes:
        key = node["normalized"]
        if key in seen:
            seen[key] += 1
            node["normalized"] = f"{key}#{seen[key]}"
        else:
            seen[key] = 1


# ---------------------------------------------------------------------------
# 核心转换
# ---------------------------------------------------------------------------

def _detect_prefix_map(topics: list[dict]) -> dict[str, str]:
    """扫描 topics.json 的 id 前缀，返回 prefix → 学科中文名的映射。"""
    prefix_counts: dict[str, int] = {}
    for t in topics:
        m = _TOPIC_ID_RE.match(t["id"])
        if m:
            prefix_counts[m.group(1)] = prefix_counts.get(m.group(1), 0) + 1
    print(f"  检测到 {len(prefix_counts)} 个学科前缀：")
    for p, c in sorted(prefix_counts.items(), key=lambda x: -x[1]):
        print(f"    {p}: {c} 个知识点")
    return prefix_counts


def _make_node(seq_id: int, old_id: str, topic: dict, graph_id_ref: int) -> dict:
    """从 cn-math-taxonomy topic 生成一条 kg_nodes 记录。"""
    # category 拼 domain + grade + chapter，保留完整分层信息
    domain = topic.get("domain") or ""
    grade = topic.get("grade") or ""
    semester = topic.get("semester") or ""
    chapter = topic.get("chapter") or ""
    cat_parts = [p for p in (domain, f"{grade}年级" if grade else "",
                             f"{semester}学期" if semester else "", chapter) if p]
    category = " · ".join(cat_parts)

    # aliases 先留空，cn-math-taxonomy 没有同义词数据
    # 后续可从名称变体补充
    return {
        "id": seq_id,
        "graph_id": graph_id_ref,  # 占位值，import_graph 会重新分配
        "name": topic["name"].strip(),
        "normalized": _normalize_name(topic["name"]),
        "category": category,
        "definition": _build_definition(topic),
        "aliases": "",
        "source_materials": "",
        "confidence": _standards_confidence(topic),
        "created_at": _now_beijing(),
        "updated_at": _now_beijing(),
        # 给 import_graph 的 ID 重映射用：_make_id_map 会按 id 字段建映射
    }


def _make_edge(seq_id: int, src_seq: int, dst_seq: int, dep: dict,
               graph_id_ref: int) -> dict:
    """从 cn-math-taxonomy dependency 生成一条 kg_edges 记录。"""
    return {
        "id": seq_id,
        "graph_id": graph_id_ref,
        "src_id": src_seq,
        "dst_id": dst_seq,
        "relation": "prerequisite",
        "evidence": _build_evidence(dep),
        "source_materials": "",
        "confidence": _strength_to_confidence(dep.get("strength")),
        "created_at": _now_beijing(),
    }


def build_graph_data(
    topics: list[dict],
    deps: list[dict],
    subject_cn: str,
    subject_en: str,
) -> dict[str, Any]:
    """把一组 topics + deps 转成 GradeLogy import_graph 能吃的 data.json 结构。"""
    # 为每个 topic 分配整数 id
    old_to_new: dict[str, int] = {}
    new_to_old: dict[int, str] = {}
    seq = 1
    for t in topics:
        old_to_new[t["id"]] = seq
        new_to_old[seq] = t["id"]
        seq += 1

    # 生成 nodes
    nodes = []
    graph_id_ref = 1  # 占位；import_graph 会重新分配
    for t in topics:
        nodes.append(_make_node(old_to_new[t["id"]], t["id"], t, graph_id_ref))

    # 处理 normalized 重复
    _dedupe_normalized(nodes)

    # 筛选 deps（只保留两端都在本科目内的）
    nodes_by_old = {t["id"]: t for t in topics}
    filtered_deps = []
    skipped_cross = 0
    for d in deps:
        src_old = d["prerequisiteId"]
        dst_old = d["topicId"]
        if src_old not in old_to_new or dst_old not in old_to_new:
            skipped_cross += 1
            continue
        filtered_deps.append(d)

    if skipped_cross:
        print(f"    [注意] 跳过 {skipped_cross} 条跨学科依赖边")

    # 生成 edges，去重（同一 src/dst/relation 只保留一条）
    seen_edge_keys: set[tuple[int, int, str]] = set()
    edges = []
    edge_seq = 1
    for d in filtered_deps:
        src_seq = old_to_new[d["prerequisiteId"]]
        dst_seq = old_to_new[d["topicId"]]
        key = (src_seq, dst_seq, "prerequisite")
        if key in seen_edge_keys:
            continue
        seen_edge_keys.add(key)
        edges.append(_make_edge(edge_seq, src_seq, dst_seq, d, graph_id_ref))
        edge_seq += 1

    now = _now_beijing()
    graph_name = f"{subject_cn}-CN-Math-Taxonomy"
    grade_level = "K12"  # cn-math-taxonomy 覆盖小学到高中

    data: dict[str, Any] = {
        "graph": {
            "id": graph_id_ref,  # 占位
            "subject": subject_en,
            "name": graph_name,
            "description": (
                f"从 cn-math-taxonomy (topics.json + dependencies.json) 转换的"
                f"{subject_cn}学科知识图谱，覆盖小学到高中先修关系。"
            ),
            "grade_level": grade_level,
            "created_by": 0,
            "created_at": now,
            "updated_at": now,
        },
        "materials": [],
        "chunks": [],
        "nodes": nodes,
        "edges": edges,
        "audits": [],
        "members": [],
        "governance": {},
        "usage": {},
        "users": {},
    }

    print(f"    → {subject_cn}: {len(nodes)} 节点, {len(edges)} 边")
    return data


def _build_manifest(data: dict[str, Any], scope: str) -> dict[str, Any]:
    """构造 manifest.json。"""
    counts = {"knowledge_graphs": 1}
    for key, table in (("materials", "kg_materials"), ("chunks", "kg_chunks"),
                       ("nodes", "kg_nodes"), ("edges", "kg_edges"),
                       ("audits", "kg_audits"), ("members", "kg_members")):
        counts[table] = len(data.get(key, []))
    governance = data.get("governance") or {}
    usage = data.get("usage") or {}
    counts.update({
        "kg_category_maps": len(governance.get("category_maps") or []),
        "kg_dedup_runs": len(governance.get("dedup_runs") or []),
        "kg_dedup_groups": len(governance.get("dedup_groups") or []),
        "kg_relevance_runs": len(governance.get("relevance_runs") or []),
        "kg_cycle_runs": len(governance.get("cycle_runs") or []),
        "ai_operations": len(usage.get("operations") or []),
        "ai_usage_events": len(usage.get("events") or []),
    })

    # scope=graph 无材料，但 _validate_package 仍要求 materials 字段存在
    material_entries = []
    for row in data.get("materials", []):
        material_entries.append({
            "material_id": row["id"],
            "archive_path": f"files/{row['id']}/{row.get('filename', '')}",
            "size": row.get("size", 0),
            "sha256": row.get("sha256", ""),
        })

    return {
        "format": FORMAT,
        "version": VERSION,
        "scope": scope,
        "exported_at": _now_beijing(),
        "graph_id": data["graph"]["id"],
        "counts": counts,
        "materials": material_entries,
    }


def _build_metadata(data: dict[str, Any], source_version: str = "") -> dict[str, Any]:
    """构造 metadata.json（面向 LLM 的说明文件）。"""
    graph = data["graph"]
    return {
        "format": FORMAT,
        "version": VERSION,
        "scope": SCOPE,
        "subject": graph["subject"],
        "name": graph["name"],
        "grade_level": graph["grade_level"],
        "source": {
            "type": "cn-math-taxonomy",
            "repo": "https://github.com/xiaoyang111222/cn-math-taxonomy",
            "data_version": source_version or "main",
            "license": "CC BY-NC 4.0",
            "files_used": ["topics.json", "dependencies.json"],
        },
        "relation_semantics": {
            "prerequisite": "src_id 是 dst_id 的先修知识：学习 dst_id 之前应先掌握 src_id",
        },
        "field_mapping": {
            "kg_nodes.name": "cn-math-taxonomy topic.name",
            "kg_nodes.category": "topic.domain + topic.grade + topic.chapter 拼接",
            "kg_nodes.definition": "topic.description + mastery_criteria + diagnostic_question 拼接",
            "kg_nodes.confidence": "从 topic.standards[].confidence 推导（exact=1.0, partial=0.6）",
            "kg_edges.src_id": "dependencies.prerequisiteId 映射后的整数 id",
            "kg_edges.dst_id": "dependencies.topicId 映射后的整数 id",
            "kg_edges.relation": '固定 "prerequisite"',
            "kg_edges.evidence": "dependencies.reason",
            "kg_edges.confidence": "dependencies.strength 映射（hard=1.0, soft=0.6）",
        },
    }


def _build_readme(data: dict[str, Any], source_version: str = "") -> str:
    """构造 README.md（人类可读的说明文件）。"""
    graph = data["graph"]
    counts = {
        "nodes": len(data["nodes"]),
        "edges": len(data["edges"]),
    }
    lines = [
        f"# GradeLogy 知识图谱迁移包（cn-math-taxonomy 自动生成）",
        "",
        f"- **图谱名称**：{graph['name']}",
        f"- **学科**：{graph['subject']}",
        f"- **学段**：{graph['grade_level']}",
        f"- **节点数**：{counts['nodes']}",
        f"- **关系数**：{counts['edges']}",
        "",
        f"## 数据来源",
        "",
        f"本包由 `utilities/cn_taxonomy_import.py` 从 cn-math-taxonomy 自动转换生成。",
        f"- 仓库：https://github.com/xiaoyang111222/cn-math-taxonomy",
        f"- 数据版本：{source_version or 'main 分支最新'}",
        f"- 原始文件：`topics.json`（知识点） + `dependencies.json`（先修关系）",
        f"- 原始节点 id（如 `cnm_p001`）已在转换时重新分配为整数",
        "",
        f"## 导入注意事项",
        "",
        f"1. **scope=graph**：本包仅包含节点和先修关系，不含原始资料文件、文本块、题库。",
        f"2. **source_materials 全为空**：节点无原始材料来源，GradeLogy 的「图谱体检」中",
        f"   涉及材料溯源的入口将不可用。",
        f"3. **normalized 唯一性**：转换时已处理重复名称（加 `#序号` 后缀），",
        f"   同图谱内不会因 normalized 冲突导致导入失败。",
        f"4. **跨学科边已过滤**：导入前已跳过两端不在本学科内的依赖关系。",
        "",
        f"## 授权",
        "",
        f"cn-math-taxonomy 数据采用 CC BY-NC 4.0 授权（非商业免费、需署名）。",
    ]
    return "\n".join(lines)


def write_zip(output_path: str, data: dict[str, Any], source_version: str = "") -> None:
    """把 data.json + manifest.json + metadata.json + README.md 写入 ZIP。"""
    manifest = _build_manifest(data, SCOPE)
    metadata = _build_metadata(data, source_version)
    readme = _build_readme(data, source_version)

    with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("data.json", json.dumps(data, ensure_ascii=False, indent=2))
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        zf.writestr("metadata.json", json.dumps(metadata, ensure_ascii=False, indent=2))
        zf.writestr("README.md", readme)

    size = os.path.getsize(output_path)
    print(f"    ✓ 写入 {output_path}  ({size/1024:.1f} KB)")


# ---------------------------------------------------------------------------
# 学科映射
# ---------------------------------------------------------------------------

# 已知的 cn-math-taxonomy topic id 前缀 → 学科映射。
# 来源：topics.json 实测（4234 个知识点、11 个前缀）。
_FALLBACK_PREFIX_MAP: dict[str, tuple[str, str]] = {
    "cnm": ("数学", "数学"),             # cn-math, 883 节点
    "cnc": ("语文", "语文"),             # cn-chinese, 827 节点
    "cne": ("英语", "英语"),             # cn-english, 791 节点
    "cnp": ("物理", "物理"),             # cn-physics, 269 节点
    "cnd": ("道德与法治", "道德与法治"),  # cn-dao, 269 节点
    "cns": ("科学", "科学"),             # cn-science, 262 节点
    "cnh": ("历史", "历史"),             # cn-history, 254 节点
    "cnb": ("生物", "生物"),             # cn-biology, 201 节点
    "cng": ("地理", "地理"),             # cn-geography, 178 节点
    "cnz": ("思想政治", "思想政治"),      # cn-zhengzhi, 153 节点
    "cnk": ("化学", "化学"),             # cn-hua(k)xue, 147 节点
}


def _resolve_prefix_map(
    topics: list[dict],
    overrides: dict[str, str] | None = None,
) -> dict[str, tuple[str, str]]:
    """解析 id 前缀 → (学科中文名, GradeLogy subject) 的映射。

    优先级：用户 overrides > 自动探测 + fallback 补全。
    """
    # 1. 自动探测
    detected = _detect_prefix_map(topics)

    # 2. 合并 fallback（自动探测不到的前缀从 fallback 找）
    resolved: dict[str, tuple[str, str]] = {}
    for prefix in detected:
        if prefix in _FALLBACK_PREFIX_MAP:
            resolved[prefix] = _FALLBACK_PREFIX_MAP[prefix]
        else:
            # 未知前缀：用前两个字母 + 序号临时命名
            short = prefix[2:] if len(prefix) > 3 else prefix
            resolved[prefix] = (f"未知学科({prefix})", f"未知({short})")
            print(f"    [警告] 未识别的前缀 {prefix}，暂命名为 {resolved[prefix][0]}")

    # 3. 用户 overrides 覆盖
    if overrides:
        for prefix, cn_name in overrides.items():
            # 英文名默认取中文名，用户可以自己传 subject_en=xxx
            resolved[prefix] = (cn_name, cn_name)

    # 4. 处理冲突：如果有两个前缀映射到相同的学科中文名，后面的那个加序号
    seen_cn: dict[str, str] = {}
    for prefix in list(resolved.keys()):
        cn = resolved[prefix][0]
        if cn in seen_cn:
            # 冲突：给后者加后缀，保留第一个匹配的
            resolved[prefix] = (f"{cn}({prefix})", resolved[prefix][1])
            print(f"    [注意] 前缀 {prefix} 的学科 {cn} 与 {seen_cn[cn]} 冲突，"
                  f"改为 {resolved[prefix][0]}")
        else:
            seen_cn[cn] = prefix

    print(f"\n  最终学科映射：")
    for prefix, (cn, en) in sorted(resolved.items()):
        print(f"    {prefix} → {cn} ({en})")
    return resolved


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

def convert(
    topics_path: str,
    deps_path: str,
    output_dir: str,
    source_version: str = "",
    prefix_overrides: dict[str, str] | None = None,
    only_prefixes: set[str] | None = None,
) -> list[str]:
    """执行转换，返回生成的 ZIP 文件路径列表。"""
    print(f"\n加载 topics.json ({topics_path}) ...")
    topics = json.load(open(topics_path, encoding="utf-8"))
    print(f"  共 {len(topics)} 个知识点")

    print(f"\n加载 dependencies.json ({deps_path}) ...")
    deps = json.load(open(deps_path, encoding="utf-8"))
    print(f"  共 {len(deps)} 条先修关系")

    # 解析学科映射
    print("\n=== 学科前缀映射 ===")
    prefix_map = _resolve_prefix_map(topics, prefix_overrides)

    os.makedirs(output_dir, exist_ok=True)

    # 按前缀分组 topics
    grouped: dict[str, list[dict]] = {}
    for t in topics:
        m = _TOPIC_ID_RE.match(t["id"])
        if not m:
            print(f"  [警告] 无法识别 id 格式：{t['id']}，跳过")
            continue
        prefix = m.group(1)
        if only_prefixes and prefix not in only_prefixes:
            continue
        grouped.setdefault(prefix, []).append(t)

    # 过滤 deps：只保留两端都在 topics 里的（后面 build_graph_data 还会再筛一次）
    all_topic_ids = {t["id"] for t in topics}
    valid_deps = [d for d in deps
                  if d["prerequisiteId"] in all_topic_ids
                  and d["topicId"] in all_topic_ids]
    if len(valid_deps) != len(deps):
        print(f"\n  [提示] 过滤掉 {len(deps) - len(valid_deps)} 条"
              f"（引用了不存在知识点的）依赖关系")

    # 逐学科生成
    output_files = []
    for prefix, group_topics in sorted(grouped.items(), key=lambda x: x[0]):
        subject_cn, subject_en = prefix_map.get(prefix, (prefix, prefix))
        print(f"\n=== 转换 {subject_cn}（前缀 {prefix}） ===")
        data = build_graph_data(group_topics, valid_deps, subject_cn, subject_en)
        filename = f"{subject_cn}-CN-Math-Taxonomy.zip"
        zip_path = os.path.join(output_dir, filename)
        write_zip(zip_path, data, source_version)
        output_files.append(zip_path)

    print(f"\n{'='*60}")
    print(f"转换完成：共生成 {len(output_files)} 个迁移包")
    print(f"输出目录：{os.path.abspath(output_dir)}")
    for f in output_files:
        graph_name = os.path.basename(f).replace(".zip", "")
        print(f"  {graph_name}")
    return output_files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="cn-math-taxonomy → GradeLogy 知识图谱迁移包转换器",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例::

    python3 utilities/cn_taxonomy_import.py \\
        --topics /tmp/cn-taxonomy/data/topics.json \\
        --deps   /tmp/cn-taxonomy/data/dependencies.json \\
        --output /tmp/kg-import-zips

仅转换数学和英语::

    python3 utilities/cn_taxonomy_import.py \\
        --topics /tmp/topics.json --deps /tmp/deps.json \\
        --output /tmp/zips --prefix cnm cne
        """,
    )
    parser.add_argument("--topics", required=True, help="topics.json 路径")
    parser.add_argument("--deps", required=True, help="dependencies.json 路径")
    parser.add_argument("--output", required=True, help="输出目录")
    parser.add_argument("--source-version", default="",
                        help="cn-math-taxonomy 数据版本号，写入 metadata.json")
    parser.add_argument("--prefix", action="append", default=None,
                        dest="only_prefixes",
                        help="仅转换指定前缀的学科，重复传入可多选")
    parser.add_argument("--prefix-override", action="append", default=None,
                        help="覆盖前缀映射，格式为 '前缀=学科中文名'，"
                             "如 cnm=数学 （英文名默认等于中文名）")

    args = parser.parse_args(argv)

    overrides: dict[str, str] = {}
    for item in args.prefix_override or []:
        if "=" not in item:
            parser.error(f"--prefix-override 格式应为 '前缀=中文名'，实际：{item}")
        prefix, cn_name = item.split("=", 1)
        overrides[prefix.strip()] = cn_name.strip()

    only = set(args.only_prefixes) if args.only_prefixes else None

    try:
        convert(
            topics_path=args.topics,
            deps_path=args.deps,
            output_dir=args.output,
            source_version=args.source_version,
            prefix_overrides=overrides or None,
            only_prefixes=only,
        )
    except FileNotFoundError as exc:
        print(f"\n错误：文件不存在 — {exc}", file=sys.stderr)
        return 1
    except json.JSONDecodeError as exc:
        print(f"\n错误：JSON 解析失败 — {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"\n错误：{exc}", file=sys.stderr)
        import traceback
        traceback.print_exc()
        return 2

    return 0


if __name__ == "__main__":
    sys.exit(main())
