"""Stage-aware exam ETA, including independent stem/answer image matching."""
import copy
import time


STAGES = {
    "scope": ("识别题目结构", "exam_scope_text"),
    "answers": ("提取标准答案", "exam_answer_extract"),
    "stem_images": ("匹配试卷附图", "exam_images_stem"),
    "answer_images": ("匹配答案附图", "exam_images_answer"),
    "analysis": ("分析难度、解题步骤与标签", "exam_question_analysis"),
}


def stage_plan(exam_pages, answer_pages, mode="split"):
    answer_source_pages = answer_pages if mode == "split" else exam_pages
    items = [("scope", exam_pages + (answer_pages if mode == "split" else 0))]
    if answer_source_pages:
        items.append(("answers", answer_source_pages))
    items.append(("stem_images", exam_pages))
    if answer_source_pages:
        items.append(("answer_images", answer_source_pages))
        items.append(("analysis", exam_pages))
    return [{"key": key, "label": STAGES[key][0], "history_type": STAGES[key][1],
             "pages": max(1, int(pages or 0)), "status": "pending"} for key, pages in items]


def _fallback_seconds(stage):
    pages = max(1, int(stage.get("pages") or 1))
    return {"scope": 50 + 6 * pages, "answers": 45 + 10 * pages,
             "stem_images": 20 + 10 * pages, "answer_images": 20 + 4 * pages,
             "analysis": 45 * pages}.get(stage["key"], 30)


def remaining_eta(stages, estimate, subject="", model="", now=None):
    """Estimate only unfinished stages; queue waiting does not consume execution ETA.

    When a running stage exceeds its estimate, report an overrun rather than an
    invented zero-second countdown. Its completion will start a fresh next-stage ETA.
    """
    now = time.time() if now is None else now
    total, confidences, overdue, current = 0.0, [], False, ""
    for stage in stages or []:
        if not isinstance(stage, dict) or stage.get("key") not in STAGES:
            continue
        if stage.get("status") in ("done", "failed", "skipped"):
            continue
        seconds, confidence = estimate(stage.get("history_type") or STAGES[stage["key"]][1], subject, model, stage.get("pages"))
        if seconds is None:
            seconds, confidence = _fallback_seconds(stage), "low"
        seconds = max(0, float(seconds))
        if stage.get("status") == "running":
            current = stage.get("label") or STAGES[stage["key"]][0]
            elapsed = max(0, now - float(stage.get("started_at_epoch") or now))
            overdue = overdue or elapsed >= seconds
            seconds = max(0, seconds - elapsed)
        total += seconds
        confidences.append(confidence or "low")
    rank = {"low": 0, "medium": 1, "high": 2}
    confidence = min(confidences, key=lambda value: rank.get(value, 0)) if confidences else None
    return {"eta_seconds": None if overdue else round(total), "eta_confidence": confidence,
            "eta_overdue": overdue, "current_stage": current}


class ExamStageTracker:
    def __init__(self, operation, stages, subject, model, log_progress, record_history):
        self.operation = operation
        self.stages = copy.deepcopy(stages)
        self.subject, self.model = subject, model
        self.log_progress, self.record_history = log_progress, record_history
        self.active = None

    def _log(self, message, extra=None):
        metadata = {"eta_stages": self.stages, "pipeline_version": "exam_images_v1",
                    "current_stage": self.active or ""}
        metadata.update(extra or {})
        self.log_progress(self.operation, message, metadata)

    def start(self, key):
        stage = next(item for item in self.stages if item["key"] == key)
        stage.update(status="running", started_at_epoch=time.time())
        self.active = key
        self._log(stage["label"] + "…")

    def progress(self, message, details=None):
        if self.active and details:
            stage = next(item for item in self.stages if item["key"] == self.active)
            if details.get("input_pages"):
                stage["pages"] = details["input_pages"]
            stage.update({key: value for key, value in details.items()
                          if key in ("candidate_count", "matched_count", "ignored_formula_count")})
        self._log(message)

    def finish(self, key, status="done", record=True):
        stage = next(item for item in self.stages if item["key"] == key)
        duration = max(0, time.time() - stage.get("started_at_epoch", time.time()))
        stage.update(status=status, duration_seconds=round(duration, 2))
        if status == "done" and record:
            self.record_history(stage["history_type"], self.subject, self.model, stage["pages"],
                                stage.get("candidate_count") or 0, duration)
        self.active = None
        self._log(f"{stage['label']}{'完成' if status == 'done' else '结束'}（{duration:.1f} 秒）")
