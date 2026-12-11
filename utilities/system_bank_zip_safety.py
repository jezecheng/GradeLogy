"""Pure ZIP container and manifest validation for system-bank packages."""

import json
import math
import stat
import zipfile

from utilities.system_bank_errors import PackageError, PackageSafetyError

MANIFEST_VERSIONS = {"1.0", "1.1"}
MAX_MANIFEST_BYTES = 5 * 1024 * 1024
MAX_MEMBERS = 4096


def safe_member(name):
    if not isinstance(name, str) or not name or len(name) > 512 or \
            any(char in name for char in ("\\", ":")) or name.startswith("/") or \
            any(ord(char) < 32 or ord(char) == 127 for char in name):
        raise PackageSafetyError("ZIP 包含不安全的文件路径")
    if any(part in ("", ".", "..") for part in name.rstrip("/").split("/")):
        raise PackageSafetyError("ZIP 包含不安全的文件路径")
    return name


def members(archive, max_extract_bytes, *, max_members=MAX_MEMBERS):
    infos = archive.infolist()
    if len(infos) > max_members:
        raise PackageSafetyError(f"ZIP 文件数不能超过 {max_members}")
    result, total = {}, 0
    for info in infos:
        # orig_filename retains NUL text that ZipInfo.filename may truncate.
        safe_member(info.orig_filename)
        name = info.filename
        if name in result:
            raise PackageSafetyError("ZIP 包含重复的文件路径")
        mode = stat.S_IFMT(info.external_attr >> 16)
        if mode not in (0, stat.S_IFREG, stat.S_IFDIR):
            raise PackageSafetyError("ZIP 不能包含符号链接或特殊文件")
        if mode == stat.S_IFDIR and not info.is_dir():
            raise PackageSafetyError("ZIP 目录不能伪装成普通文件")
        if info.flag_bits & 1:
            raise PackageSafetyError("不支持加密 ZIP，请先解密后导入")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise PackageSafetyError("不支持此 ZIP 压缩方式")
        total += info.file_size
        if total > max_extract_bytes:
            raise PackageSafetyError("ZIP 解压后的总大小超过限制")
        if info.file_size > 1024 * 1024 and info.file_size > max(1, info.compress_size) * 1000:
            raise PackageSafetyError("ZIP 文件解压比例异常")
        result[name] = info
    return result


def _unique_json_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise PackageSafetyError("manifest.json 包含重复字段")
        result[key] = value
    return result


def _invalid_json_constant(_):
    raise PackageSafetyError("manifest.json 不能包含 NaN 或 Infinity")


def _json_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise PackageSafetyError("manifest.json 的数字必须是有限值")
    return number


def _single_manifest(value):
    if isinstance(value, dict) and "format" in value:
        raise PackageSafetyError("单卷包不能声明集合或未知 format；不支持嵌套集合")
    if not isinstance(value, dict) or not isinstance(value.get("version"), str) or \
            value["version"] not in MANIFEST_VERSIONS:
        raise PackageSafetyError("仅支持 GradeLogy 1.0 / 1.1 试卷 ZIP 包")


def manifest(archive, member_map, *, identify=False,
             max_manifest_bytes=MAX_MANIFEST_BYTES):
    member = member_map.get("manifest.json")
    if member is None or member.is_dir():
        raise PackageSafetyError("ZIP 根目录缺少 manifest.json；普通总 ZIP 不能导入，请制作带集合清单的包")
    if member.file_size > max_manifest_bytes:
        raise PackageSafetyError("manifest.json 超过 5MB 限制")
    try:
        value = json.loads(archive.read(member).decode("utf-8-sig"),
                           object_pairs_hook=_unique_json_pairs,
                           parse_constant=_invalid_json_constant, parse_float=_json_float)
        json.dumps(value, ensure_ascii=False, sort_keys=True,
                   separators=(",", ":"), allow_nan=False).encode("utf-8")
    except PackageError:
        raise
    except (UnicodeError, ValueError, RecursionError, TypeError):
        raise PackageSafetyError("manifest.json 必须是有效的 UTF-8 JSON") from None
    if identify:
        if not isinstance(value, dict):
            raise PackageSafetyError("manifest.json 必须是对象")
        return value
    _single_manifest(value)
    return value
