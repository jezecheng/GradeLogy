"""Shared request parsing for student system-bank and school-exam routes."""
from flask import abort, request


def filters():
    values = {key: request.args.get(key, "").strip()
              for key in ("q", "subject", "year", "exam_type")}
    if any("\x00" in value or len(value) > (200 if key == "q" else 40)
           for key, value in values.items()):
        abort(400, description="搜索条件无效或过长。")
    if values["year"] and (not values["year"].isdigit() or
                            not 1900 <= int(values["year"]) <= 2100):
        abort(400, description="年份须为 1900～2100 之间的四位数字。")
    return values


def wants_json():
    return request.accept_mimetypes.best == "application/json"
