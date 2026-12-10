"""GradeLogy 内置知识图谱种子。

把 cn-math-taxonomy 的 11 学科知识图谱作为系统内置内容，
启动时检测、首次灌入、后续重启自动跳过（幂等）。

**设计决策**：

- 种子触发时机：``app.initialize_app`` → ``init_db`` 完成后
  （此时表结构已就绪，但还没进入用户请求阶段）。
- 幂等检测：查询 ``knowledge_graphs`` 中是否存在任何一张名称
  以 ``-CN-Math-Taxonomy`` 结尾的图谱。只要有一张就认为已经灌过，
  全部跳过。这是「首次启动灌入」的语义——11 张要么全在，要么全不在。
- Owner 查找：优先 ``role='admin'`` 的第一个活跃用户，退而求其次
  ``role='teacher'`` 的第一个活跃用户；DB 里还没账号就打 warning 跳过，
  等用户建好 admin 账号重启再灌。
- 临时 ZIP：每次运行都在 ``tempfile.mkdtemp`` 里重新转换
  （转换速度 < 1 秒），用完即删。项目内保留原始 topics.json /
  dependencies.json 快照，不保留中间 ZIP。
- 失败不阻塞：任何异常只打 ``kg_log`` 日志，不向上抛出，
  种子失败不影响 GradeLogy 启动。
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import traceback
from typing import Any

from . import kg_transfer
from .cn_taxonomy_import import convert as _cn_convert

kg_log = logging.getLogger("kg.seed")

# 原始数据快照位置（相对于 GradeLogy 项目根目录）
_SNAPSHOT_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "third_party", "cn-math-taxonomy",
)
_TOPICS_PATH = os.path.join(_SNAPSHOT_DIR, "topics.json")
_DEPS_PATH = os.path.join(_SNAPSHOT_DIR, "dependencies.json")
_SNAPSHOT_INFO_PATH = os.path.join(_SNAPSHOT_DIR, "SNAPSHOT.json")

# 图谱名称后缀（cn_taxonomy_import 会自动拼出形如 数学-CN-Math-Taxonomy 的名称）
_GRAPH_NAME_SUFFIX = "-CN-Math-Taxonomy"

# 用户已手动清空 CN-Math-Taxonomy 全部 11 张内置图谱，认为它们无价值且会过期。
# 把这个开关设为 False 即可彻底禁用种子自动灌入；恢复 True 可随时重新启用。
_AUTO_SEED_ENABLED: bool = False


def _load_snapshot_info() -> dict[str, Any]:
    """读取快照元信息；缺失时返回空 dict。"""
    try:
        with open(_SNAPSHOT_INFO_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _has_any_seeded_graphs(db) -> bool:
    """knowledge_graphs 里是否已经存在任何一张 '-CN-Math-Taxonomy' 图谱？"""
    row = db.execute(
        "SELECT 1 FROM knowledge_graphs WHERE name LIKE ? LIMIT 1",
        (f"%{_GRAPH_NAME_SUFFIX}",)).fetchone()
    return row is not None


def _find_owner(db) -> int | None:
    """找合适的 owner：admin 优先 → teacher 兜底；都没有返回 None。"""
    row = db.execute(
        "SELECT id FROM users WHERE active=1 AND role='admin' "
        "ORDER BY id ASC LIMIT 1").fetchone()
    if row is not None:
        return row["id"]
    row = db.execute(
        "SELECT id FROM users WHERE active=1 AND role='teacher' "
        "ORDER BY id ASC LIMIT 1").fetchone()
    if row is not None:
        return row["id"]
    return None


def _convert_temp_zips() -> tuple[list[str], str]:
    """调 cn_taxonomy_import.convert，在临时目录生成 11 个迁移包。

    返回 (ZIP 路径列表, snapshot_version)。
    """
    info = _load_snapshot_info()
    version = info.get("version", "unknown")

    if not os.path.exists(_TOPICS_PATH) or not os.path.exists(_DEPS_PATH):
        raise FileNotFoundError(
            f"cn-math-taxonomy 快照缺失：请检查 "
            f"{_TOPICS_PATH} 和 {_DEPS_PATH}")

    tmpdir = tempfile.mkdtemp(prefix="kg_seed_")
    zips = _cn_convert(
        topics_path=_TOPICS_PATH,
        deps_path=_DEPS_PATH,
        output_dir=tmpdir,
        source_version=version,
    )
    return zips, version


def seed_cn_taxonomy_graphs(db, upload_dir: str) -> dict[str, Any]:
    """首次启动灌入 cn-math-taxonomy 的 11 张内置知识图谱。

    返回结构化结果 dict，方便调用方打日志：
        {"skipped": bool, "owner_id": int|None, "imported": int,
         "errors": [str,...], "snapshot_version": str,
         "reason": str}
    """
    info = _load_snapshot_info()
    snapshot_version = info.get("version", "unknown")
    result: dict[str, Any] = {
        "skipped": True,
        "owner_id": None,
        "imported": 0,
        "errors": [],
        "snapshot_version": snapshot_version,
        "reason": "",
    }

    # 用户主动禁用（手动清空过一次，不想再自动灌回来）
    if not _AUTO_SEED_ENABLED:
        result["reason"] = (
            "用户已禁用（_AUTO_SEED_ENABLED=False），跳过种子 "
            f"(version={snapshot_version})")
        kg_log.info("cn-math-taxonomy 种子已禁用：%s", result["reason"])
        return result

    # 幂等检测
    if _has_any_seeded_graphs(db):
        result["reason"] = (
            f"已存在 '*-CN-Math-Taxonomy' 图谱，跳过种子 "
            f"(version={snapshot_version})")
        kg_log.info("cn-math-taxonomy 种子跳过：%s", result["reason"])
        return result

    # owner 查找
    owner_id = _find_owner(db)
    if owner_id is None:
        result["reason"] = (
            "未找到 admin 或 teacher 账号，种子延后。"
            "请先创建至少一个教师账号并重启 GradeLogy。")
        kg_log.warning("cn-math-taxonomy 种子延后：%s", result["reason"])
        return result
    result["owner_id"] = owner_id

    # 检查快照文件
    if not os.path.exists(_TOPICS_PATH):
        result["errors"].append(f"快照缺失：{_TOPICS_PATH}")
        kg_log.error("cn-math-taxonomy 快照缺失：%s", _TOPICS_PATH)
        return result

    # 转换 + 导入
    tmpdir = None
    try:
        zips, _ = _convert_temp_zips()
        tmpdir = os.path.dirname(zips[0]) if zips else None
        kg_log.info(
            "cn-math-taxonomy 开始灌入：owner_id=%s, version=%s, 共 %d 张图谱",
            owner_id, snapshot_version, len(zips))

        for zip_path in zips:
            graph_name = os.path.basename(zip_path).replace(".zip", "")
            try:
                kg_transfer.import_graph(
                    db=db,
                    package_path=zip_path,
                    upload_dir=upload_dir,
                    owner_id=owner_id,
                    name=graph_name,
                )
                result["imported"] += 1
                kg_log.info("  ✓ %s 导入成功", graph_name)
            except kg_transfer.KGTransferError as exc:
                # 单张失败不中断整体流程
                msg = f"{graph_name}: {exc}"
                result["errors"].append(msg)
                kg_log.error("  ✗ %s", msg)
            except Exception as exc:
                msg = f"{graph_name}: {exc}"
                result["errors"].append(msg)
                kg_log.exception("  ✗ %s", msg)

        db.commit()
        result["skipped"] = False
        kg_log.info(
            "cn-math-taxonomy 种子完成：导入 %d/%d 张，失败 %d",
            result["imported"], len(zips), len(result["errors"]))

    except Exception as exc:
        result["errors"].append(f"转换阶段异常: {exc}")
        kg_log.exception("cn-math-taxonomy 种子转换阶段异常：%s", exc)
    finally:
        # 清理临时 ZIP 目录
        if tmpdir and os.path.isdir(tmpdir):
            import shutil
            try:
                shutil.rmtree(tmpdir, ignore_errors=True)
            except Exception:
                pass

    return result
