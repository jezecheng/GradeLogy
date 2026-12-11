"""Teacher HTTP adapters for building and downloading course backup packages."""

import logging
import os

from flask import abort, flash, g, redirect, send_file, url_for

from utilities import course_export

log = logging.getLogger("gradelogy.system")


def register(registry, role_required, *, own_course, prune_exports,
             export_dir, export_lectures, upload_dir, now, filename_pattern):
    @registry.route("/course/<oid:cid>/export", methods=["POST"])
    @role_required("teacher", "admin")
    def course_export_start(cid):
        """Build a course zip, returning it immediately and retaining it for 24 hours."""
        course = own_course(cid)
        prune_exports()
        os.makedirs(export_dir(), exist_ok=True)
        stamp = now().strftime("%Y%m%d_%H%M%S")
        name, suffix = f"course_{cid}_{stamp}.zip", 2
        path = os.path.join(export_dir(), name)
        while os.path.exists(path):
            name = f"course_{cid}_{stamp}_{suffix}.zip"
            path = os.path.join(export_dir(), name)
            suffix += 1
        try:
            written, missing = course_export.build_course_zip(
                path, course["name"], export_lectures(cid), upload_dir())
        except Exception:  # noqa: BLE001
            log.exception("课程备份导出失败 course=%s", cid)
            try:
                os.remove(path)
            except OSError:
                pass
            flash("导出失败，请稍后重试")
            return redirect(url_for("course_detail", cid=cid))
        log.info("课程备份导出 course=%s files=%s missing=%s operator=%s",
                 cid, written, missing, g.user["username"])
        download = f"{course_export.safe_component(course['name'], '课程')}_课程备份_{stamp}.zip"
        return send_file(path, as_attachment=True, download_name=download)

    @registry.route("/course/<oid:cid>/export/<name>")
    @role_required("teacher", "admin")
    def course_export_file(cid, name):
        """Download a retained package only when its embedded course id matches the URL."""
        course = own_course(cid)
        match = filename_pattern.fullmatch(name or "")
        if not match or int(match.group(1)) != cid:
            abort(404)
        path = os.path.join(export_dir(), name)
        if not os.path.isfile(path):
            abort(404)
        download = (f"{course_export.safe_component(course['name'], '课程')}"
                    f"_课程备份_{match.group(2)}.zip")
        return send_file(path, as_attachment=True, download_name=download)
