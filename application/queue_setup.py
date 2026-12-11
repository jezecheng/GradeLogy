"""Per-app background queue construction; task behavior remains in domain services."""
import threading

from grading_service import GradingQueue
from utilities.ai_task_queue import AiTaskQueue


def configure_queues(application, *, get_db, close_db, get_setting,
                     start_operation, finish_operation, run_grading_job,
                     offpeak_block):
    def run_job(*args):
        with application.app_context():
            return run_grading_job(*args)

    application.extensions["kg_state"] = {
        "build_lock": threading.Lock(), "schedule_lock": threading.Lock(), "enqueued": set()}
    application.extensions["grading_queue"] = GradingQueue(
        get_db=get_db, get_setting=get_setting,
        start_operation=start_operation, finish_operation=finish_operation,
        run_job=run_job, app_context=application.app_context, offpeak_block=offpeak_block)
    application.extensions["ai_task_queue"] = AiTaskQueue(
        get_db=get_db, close_db=close_db,
        start_operation=start_operation, finish_operation=finish_operation,
        app_context=application.app_context)
