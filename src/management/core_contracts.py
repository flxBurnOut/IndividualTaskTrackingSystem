"""Business command registry and input field validation."""
from __future__ import annotations

import datetime as dt
from .schemas import BusinessError


ACADEMIC_COMMANDS = ['create_academic_term', 'update_academic_term', 'delete_academic_term',
                     'assign_academic_term', 'switch_academic_term', 'undo_academic_switch', 'mark_academic_cleanup']
COMMANDS = ACADEMIC_COMMANDS + ['register_original', "create_task_batch", "split_task", "attach_conversation", "reset_conversation_delivery", "correct_recovery_scope", "set_task_completion", "revise_plan", "delete_task", "restore_task", "apply_timetable", "set_recovery_task", "record_recovery_progress", "add_to_plan", "set_recurring_rule", "materialize_recurring", "add_source", "send_message", "submit_daily_review", "set_review_preferences", "attach_local_file", "create", "update", "move", "archive", "link", "unlink", "record_feedback", "create_plan",
            "create_checkin", "respond_checkin", "save_review", "settings", "configure_codex", "connect_codex", "install_module", "disable_module",
            "create_job", "cancel_job", "resume_context_operation", "apply_proposal", "promote_checklist", "run_workflow", "undo",
            "import_asset", "refile_source", "create_notebook_from_pdf", "create_bundle", "create_artifact_job", "backup", "prune_backup", "restore_backup", "export_asset", "adopt_artifact"]
COMMANDS += ['archive_history', 'restore_context_read', 'abandon_export', 'resolve_original','storage_file','clear_material_cache','clean_residual','rehearse_backup']


COMMANDS += ['adjust_plan','undo_plan_adjustment','review_change']


def date_value(value, label="日期"):
    try:
        return dt.date.fromisoformat(value)
    except (TypeError, ValueError):
        raise BusinessError("validation", f"{label}需要有效日期，如 2026-09-22。")


def time_value(value):
    try:
        t = dt.time.fromisoformat(value)
        if t.tzinfo or t.second or t.microsecond:
            raise ValueError()
        return t.hour * 60 + t.minute
    except (TypeError, ValueError):
        raise BusinessError("validation", "时间格式应为小时:分钟，如 09:30。")


class RequestFields(dict):
    """A missing field on the caller's payload is a validation error."""
    def __missing__(self, key):
        raise BusinessError('validation', f'缺少请求字段 {key}。')
