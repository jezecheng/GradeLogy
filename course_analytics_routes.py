"""HTTP adapter for published course learning analytics."""

from flask import jsonify, request

from utilities import course_learning_analytics


def register(registry, role_required, *, get_db, own_course):
    @registry.route("/course/<oid:cid>/trend.json")
    @role_required("teacher", "admin")
    def course_trend(cid):
        own_course(cid)
        student_id = request.args.get("student_id", type=int)
        return jsonify(course_learning_analytics.course_trend(get_db(), cid, student_id))

    @registry.route("/course/<oid:cid>/radar.json")
    @role_required("teacher", "admin")
    def course_radar_json(cid):
        own_course(cid)
        student_id = request.args.get("student_id", type=int)
        return jsonify(course_learning_analytics.course_radar(get_db(), cid, student_id))
