"""HTTP adapters for knowledge-graph migration package import/export."""

import logging
import os
import tempfile
import zipfile

from flask import (flash, g, redirect, request, send_file, url_for)

kg_log = logging.getLogger("gradelogy.kg")


def register(registry, role_required, *, get_db, kg_graph, kg_transfer,
             upload_dir, archive_dir, export_dir, data_dir, max_restore_mb,
             temporary_global_access, safe_component):
    @registry.route("/knowledge-graphs/<oid:gid>/export")
    @role_required("teacher", "admin")
    def knowledge_graph_export(gid):
        """Export either graph structure or a full migration package."""
        if temporary_global_access():
            graph = kg_graph(gid, edit=True)
        else:
            graph = kg_graph(gid, manage=True)
        scope = "graph" if request.args.get("scope") == "graph" else "full"
        os.makedirs(export_dir(), exist_ok=True)
        fd, path = tempfile.mkstemp(prefix=f"kg_{gid}_", suffix=".zip", dir=export_dir())
        os.close(fd)
        try:
            kg_transfer.export_graph(get_db(), gid, upload_dir(), path, scope=scope,
                                     archive_dir=archive_dir())
        except Exception:  # noqa: BLE001 partial exports must not remain on disk
            kg_log.exception("知识图谱迁移包导出失败 user=%s#%s graph=%s scope=%s",
                             g.user["username"], g.user["id"], gid, scope)
            try:
                os.remove(path)
            except OSError:
                pass
            flash("知识图谱导出失败，请查看知识图谱日志")
            return redirect(url_for("knowledge_graph_detail", gid=gid))
        kg_log.info("导出知识图谱迁移包 user=%s#%s graph=%s scope=%s package=%s",
                    g.user["username"], g.user["id"], gid, scope, os.path.basename(path))
        suffix = "_知识图谱.zip" if scope == "graph" else "_完整迁移包.zip"
        download = f"{safe_component(graph['subject'], '知识图谱')}{suffix}"
        response = send_file(path, as_attachment=True, download_name=download)
        response.call_on_close(lambda: os.remove(path) if os.path.exists(path) else None)
        return response

    @registry.route("/knowledge-graphs/import", methods=["POST"])
    @role_required("teacher", "admin")
    def knowledge_graph_import():
        """Always create a new graph; never overwrite an existing graph."""
        name = request.form.get("name", "").strip()[:80]
        if not name:
            flash("请为新导入的知识图谱命名")
            return redirect(url_for("knowledge_graphs"))
        package = request.files.get("package")
        if not package or not package.filename:
            flash("请选择知识图谱迁移包")
            return redirect(url_for("knowledge_graphs"))
        if not package.filename.lower().endswith(".zip"):
            flash("迁移包必须是 ZIP 文件")
            return redirect(url_for("knowledge_graphs"))
        tmp = tempfile.NamedTemporaryFile(
            prefix=".kg_import_", suffix=".zip", dir=data_dir(), delete=False)
        package_path = tmp.name
        try:
            size = 0
            with tmp:
                while True:
                    chunk = package.stream.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    limit_mb = max_restore_mb()
                    if size > limit_mb * 1024 * 1024:
                        raise ValueError(f"迁移包超过 {limit_mb}MB 限制")
                    tmp.write(chunk)
            result = kg_transfer.import_graph(
                get_db(), package_path, upload_dir(), g.user["id"], name=name)
        except (ValueError, zipfile.BadZipFile) as exc:
            kg_log.warning("知识图谱迁移包导入被拒绝 user=%s#%s file=%s error=%s",
                           g.user["username"], g.user["id"], package.filename, exc)
            flash(f"知识图谱导入失败：{exc}")
            return redirect(url_for("knowledge_graphs"))
        except Exception:  # noqa: BLE001 don't expose internal paths in the UI
            kg_log.exception("知识图谱迁移包导入异常 user=%s#%s file=%s",
                             g.user["username"], g.user["id"], package.filename)
            flash("知识图谱导入失败，请检查迁移包或查看知识图谱日志")
            return redirect(url_for("knowledge_graphs"))
        finally:
            try:
                os.remove(package_path)
            except OSError:
                pass
        graph = kg_graph(result["graph_id"])
        kg_log.info("导入知识图谱迁移包 user=%s#%s new_graph=%s file=%s",
                    g.user["username"], g.user["id"], graph["id"], package.filename)
        flash(f"已导入知识图谱「{graph['name']}」，未自动调用 AI")
        return redirect(url_for("knowledge_graph_detail", gid=graph["id"]))
