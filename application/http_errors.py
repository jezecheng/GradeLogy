"""Shared HTML error responses for registered application routes."""
from flask import g, request


def register_error_handlers(registry, *, render_template, logger, security_logger):
    @registry.errorhandler(400)
    def bad_request(error):
        message = getattr(error, "description", "") or "请求无效。"
        return render_template("error.html", code=400, msg=message), 400

    @registry.errorhandler(413)
    def too_large(error):
        security_logger.warning("上传内容过大 method=%s path=%s size=%s ip=%s",
                                request.method, request.path, request.content_length or 0,
                                request.remote_addr or "-")
        message = getattr(error, "description", "") or "上传内容过大。"
        return render_template("error.html", code=413, msg=message), 413

    @registry.errorhandler(403)
    def forbidden(_error):
        user = g.get("user")
        security_logger.warning("访问拒绝 user=%s method=%s path=%s ip=%s",
                                f"{user['username']}#{user['id']}" if user else "-",
                                request.method, request.path, request.remote_addr or "-")
        return render_template("error.html", code=403, msg="你没有访问该页面的权限。"), 403

    @registry.errorhandler(404)
    def not_found(_error):
        return render_template("error.html", code=404, msg="页面或资源不存在。"), 404

    @registry.errorhandler(500)
    def internal_error(_error):
        logger.exception("500 Internal Server Error")
        return render_template(
            "error.html", code=500,
            msg="服务器遇到内部错误，请稍后重试或联系管理员。"), 500
