"""Business command admission, preparation and transactional execution."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from .schemas import BusinessError, RESERVED_TYPES, validate_manifest
from .ai_commands import CANDIDATE_COMMANDS
from .storage import Store, encode, new_id, now
from . import academic_terms
from .core_contracts import ACADEMIC_COMMANDS, COMMANDS, RequestFields


class CommandOperations:
    def command(self, name, payload, *, request_id, epoch, expected_revision):
        # Library publication and path changes share a dedicated lock. Ordinary
        # business writes stay responsive, while a late materialize cannot
        # recreate a previous path during a refile operation.
        if name in {'clear_material_cache','clean_residual'}:
            with self.file_activity.hold('*',write=True), self.library_lock:
                return self._command(name,payload,request_id=request_id,epoch=epoch,expected_revision=expected_revision)
        if name == 'abandon_export':
            with self.library_lock:
                return self._command(name, payload, request_id=request_id, epoch=epoch, expected_revision=expected_revision)
        if name in {'refile_source', 'backup', 'export_asset', 'resolve_original','storage_file'}:
            from .original_storage import command_access
            with self.store.connect() as c:
                replay = c.execute('SELECT 1 FROM all_receipts WHERE request_id=?',(request_id,)).fetchone()
            if replay:
                with self.library_lock:
                    return self._command(name,payload,request_id=request_id,epoch=epoch,expected_revision=expected_revision)
            with command_access(self, name, payload), self.library_lock:
                return self._command(name, payload, request_id=request_id, epoch=epoch, expected_revision=expected_revision)
        if name in {'add_source', 'import_asset','register_original'}:
            with self.library_lock:
                return self._command(name, payload, request_id=request_id, epoch=epoch, expected_revision=expected_revision)
        return self._command(name, payload, request_id=request_id, epoch=epoch, expected_revision=expected_revision)

    def _file_receipt(self, name, receipt):
        if name == 'export_asset':
            with self.store.connect() as c:
                row = c.execute('SELECT payload FROM io_operations WHERE request_id=? AND status=?',
                                (receipt['request_id'], 'committed')).fetchone()
            if row:
                from .atomic_export import finish
                finish(self.resources, json.loads(row[0]), receipt['epoch'])
        if name in {'storage_file','clear_material_cache'}:
            from . import storage_cleanup as sc
            result=(sc.finish if name=='storage_file' else sc.finish_cache)(self,receipt['request_id'])
            return {**receipt,'file_cleanup':result}
        if name in {'add_source', 'import_asset', 'register_original'}:
            from .original_storage import finish_import
            finish_import(self, receipt['request_id'])
        if name == 'refile_source':
            from .library import finish_refile
            return {**receipt, 'archive_cleanup': finish_refile(self, receipt['request_id'])}
        return receipt

    def _command(self, name, payload, *, request_id, epoch, expected_revision):
        if name not in COMMANDS and name not in self.extensions.commands or not isinstance(payload, dict):
            raise BusinessError("unknown_command", "未注册的业务操作。")
        payload = RequestFields(payload)
        if not isinstance(request_id, str) or not 8 <= len(request_id) <= 128:
            raise BusinessError("request_id", "操作需要稳定的请求编号，以避免重复保存。")
        try:
            encoded = encode({"command": name, "payload": payload})
        except (TypeError, ValueError) as error:
            raise BusinessError("validation", "输入包含不可保存的数值或字段格式；本次未写入。") from error
        if len(encoded.encode()) > (1024 * 1024 if name in {'send_message','add_source'} else 256 * 1024):
            raise BusinessError("request_limit", "请求过大，请将大内容存为资料附件。")
        fingerprint = hashlib.sha256(encoded.encode()).hexdigest()

        io_command = name in {"abandon_export","register_original","resolve_original","add_source", "import_asset", "refile_source", "backup", "prune_backup", "restore_backup", "export_asset",
                              "storage_file","clear_material_cache","clean_residual","rehearse_backup"}

        def check(c, *, check_revision=True):
            state = self.store.state(c)
            if epoch != state["epoch"]:
                raise BusinessError("epoch_conflict", "数据空间已经恢复或切换，请重新读取。", state)
            old = c.execute("SELECT * FROM all_receipts WHERE request_id=?", (request_id,)).fetchone()
            if old:
                if old["fingerprint"] != fingerprint:
                    raise BusinessError("idempotency_conflict", "同一请求编号用于不同内容；未保存。")
                return {"request_id": request_id, "result": json.loads(old["result"]), "epoch": old["epoch"], "revision": old["revision"], "replayed": True}
            if check_revision and (type(expected_revision) is not int or expected_revision != state["revision"]):
                scoped=False
                if name=='apply_proposal' and type(expected_revision) is int:
                    candidate=c.execute("SELECT input FROM jobs WHERE id=?",(payload.get('id'),)).fetchone()
                    scoped=bool(candidate and json.loads(candidate[0]).get('context_operation_id'))
                if not scoped:
                    from .record_concurrency import allow_local
                    scoped = allow_local(self, c, name, payload, expected_revision, state["revision"])
                if not scoped:raise BusinessError("revision_conflict", "其他入口已更新资料。请重新读取后保留你的编辑并核对，再保存。", state)
            return None

        prepared = None
        with self.store.lock, self.store.connect() as c:
            operation = c.execute('SELECT * FROM io_operations WHERE request_id=?', (request_id,)).fetchone() if io_command else None
            resumable_file = bool(name in {'refile_source', 'export_asset'} and operation and operation['status'] in {'preparing', 'needs_reconciliation'})
            previous = check(c, check_revision=not (operation and operation['status'] == 'ready') and not resumable_file)
            if previous:
                return self._file_receipt(name, previous)
            if operation:
                if operation['fingerprint'] != fingerprint:
                    raise BusinessError('idempotency_conflict', '同一请求编号用于不同文件操作。')
                if operation['status'] == 'ready':
                    prepared = json.loads(operation['result'])
                elif not resumable_file:
                    raise BusinessError('operation_pending', '此文件操作已有执行记录，请先查询回执和操作状态；不会自动重复处理。', {'request_id': request_id, 'status': operation['status']})
            elif io_command:
                stamp = now()
                c.execute('INSERT INTO io_operations VALUES (?,?,?,?,?,?,?,?,?)', (request_id, fingerprint, name, 'preparing', encode(payload), None, None, stamp, stamp))
        # Long I/O retains a durable intent, without blocking ordinary writes.
        if prepared is None:
            try:
                prepared = self._prepare(name, RequestFields(payload, _operation_id=request_id))
                if io_command:
                    with self.store.connect() as c:
                        c.execute("UPDATE io_operations SET status='ready',result=?,updated_at=? WHERE request_id=?", (encode(prepared), now(), request_id))
            except Exception as error:
                if io_command:
                    with self.store.connect() as c:
                        c.execute("UPDATE io_operations SET status='needs_reconciliation',error=?,updated_at=? WHERE request_id=?", (encode({'code': getattr(error, 'code', 'internal_error'),
                                'message': getattr(error, 'message', '操作未完成，请核对诊断记录。')}), now(), request_id))
                raise
        with self.store.lock, self.store.connect() as c:
            try:
                c.execute("BEGIN IMMEDIATE")
                previous = check(c, check_revision=not io_command)
                if previous:
                    c.rollback()
                    return self._file_receipt(name, previous)
                result = self._dispatch(c, name, payload, request_id, prepared)
                revision = self.store.meta(c, "revision")
                if name not in {'archive_history','restore_context_read'}:
                    revision += 1
                    self.store.set_meta(c, "revision", revision)
                c.execute("INSERT INTO receipts VALUES (?,?,?,?,?,?,?)", (request_id, fingerprint, epoch, name, encode(result), revision, now()))
                if io_command:
                    c.execute("UPDATE io_operations SET status='committed',updated_at=? WHERE request_id=?", (now(), request_id))
                if name=='refile_source' or name=='storage_file' and prepared['mode']!='restore':
                    from .original_storage import delete_access
                    from .library import ROOT_NAME,relative
                    rel=prepared['old_relative_path'] if name=='refile_source' else prepared['relative_path']
                    with delete_access(self.root/ROOT_NAME/relative(rel)):
                        c.commit()
                else:
                    c.commit()
            except BusinessError:
                c.rollback()
                raise
            except sqlite3.Error as error:
                c.rollback()
                raise BusinessError("storage_error", "本次未确认保存成功。请检查磁盘或稍后按原请求编号查询回执。", {"reason": str(error)[:200]}) from error
            receipt = {"request_id": request_id, "result": result, "epoch": epoch, "revision": revision, "replayed": False}
        return self._file_receipt(name, receipt)

    def _prepare(self, name, p):
        if name=='storage_file':
            from .storage_cleanup import prepare_file
            return prepare_file(self,p)
        if name=='clear_material_cache':
            from .storage_cleanup import cache_inventory
            if p.get('confirm') is not True: raise BusinessError('confirmation_required','请先确认缓存清理预览。')
            with self.store.connect() as c: return cache_inventory(self,c)
        if name=='clean_residual':
            from .storage_cleanup import clean_residual
            return clean_residual(self,p)
        if name=='rehearse_backup':
            from .storage_maintenance import rehearse
            return rehearse(self.resources,p['path'],p['work_parent'],expected_epoch=self.query('state')['epoch'])
        if name=='resolve_original':
            from .original_review import prepare_resolution
            return prepare_resolution(self,p)
        if name=='register_original':
            from .original_review import prepare
            return prepare(self,p)
        if name == 'cancel_job':
            from .desktop_queue import prepare_cancel
            prepare_cancel(self, p['id'])
            return None
        if name == 'connect_codex':
            if set(p) - {'_operation_id'}:
                raise BusinessError('validation', '连接不接受额外业务参数。')
            config = self.query('settings')['settings']['ai']
            if not config.get('enabled'):
                raise BusinessError('ai_not_configured', '请先启用 Codex 协助并保存设置。')
            from .codex_project import ensure_project, require_ready_project
            project = require_ready_project(ensure_project(self.root, config), self.root/'Codex事务助手')
            return {'project': project, 'connection': self.desktop_gateway.connect()}
        if name=='attach_conversation':
            from .session_coordinator import prepare_attachment
            return prepare_attachment(self,p)

        if name == 'configure_codex':
            config = p.get('ai')
            fields = {'enabled', 'executable', 'model', 'timeout_seconds'}
            if set(p) - {'ai', '_operation_id'} or not isinstance(config, dict) or not fields.issubset(config) or set(config) - (fields | {'execution_mode'}):
                raise BusinessError('validation', '请提供完整的 Codex 协助设置。')
            if type(config['enabled']) is not bool:
                raise BusinessError('validation', 'Codex 协助开关需要明确开启或关闭。')
            for field, limit in (('executable', 4096), ('model', 256)):
                value = config[field]
                if not isinstance(value, str) or len(value) > limit or any(ord(char) < 32 for char in value):
                    raise BusinessError('validation', 'Codex 程序位置或模型名称格式无效。')
            if type(config['timeout_seconds']) is not int or not 10 <= config['timeout_seconds'] <= 900:
                raise BusinessError('validation', 'AI 超时范围为 10 到 900 秒。')
            if config.get('execution_mode', 'background') not in {'background', 'desktop_shared'}:
                raise BusinessError('validation', '请选择有效的 Codex 使用方式。')
            config = copy.deepcopy(config)
            if config['enabled']:
                from .codex_workspace import prepare_workspace, WorkspaceError
                from .codex_project import project_binding
                try:
                    prepared_workspace = prepare_workspace(self.root)
                except WorkspaceError as error:
                    raise BusinessError('codex_project_incomplete', str(error)) from error
                project = project_binding(prepared_workspace['workspace']) or {
                    **prepared_workspace, 'status': 'prepared', 'name': 'Codex事务助手'}
            else:
                project = {'status': 'disabled', 'name': 'Codex事务助手'}
            return {'ai': config, 'codex_project': project}
        if name == 'add_source':
            from .sources import prepare
            return prepare(self,p)
        if name == 'refile_source':
            from .library import prepare_refile
            return prepare_refile(self, p)
        if name == 'send_message':
            from .sources import prepare_context
            return prepare_context(self,p)
        if name == 'attach_local_file':
            from .workspace import prepare_local_file
            return prepare_local_file(p)
        # Filesystem and long I/O happen before BEGIN, outside the application lock.
        if name == "import_asset":
            from .library import prepare, subdirectory, ensure_same_destination, materialize
            from .sources import _owner, existing_import
            if p.get('library_subdir') is not None: subdirectory(p['library_subdir'])
            with self.store.connect() as c: _owner(self,c,p.get('owner_id'))
            data = self.resources.import_file(p["path"], original=True)
            with self.store.connect() as c:
                existing=existing_import(self,c,p,data['sha256'])
                if existing:
                    ensure_same_destination(self,c,existing,p.get('library_subdir'))
                    materialize(self,existing)
                    return {**data,'_existing_id':existing['id']}
            published = prepare(self,data,Path(p['path']).name,p.get('owner_id'),library_subdir=p.get('library_subdir'))
            return {**data,'path':'原文件/'+published['relative_path'],
                    'library_relative_path':published['relative_path'], 'library_subdir':published['subdir'],
                    'source_owner_id':p.get('owner_id'), '_library':published}
        if name == "backup":
            from .backup_originals import select_assets
            from . import __version__
            backup = self.resources.create_backup(self.store.path, select_assets, app_lock=self.store.lock,
                target_dir=p.get('target_dir'), include_cache=p.get('include_cache') is True,
                include_references=p.get('include_references') is True,
                metadata={"app_version": __version__, "operation_id": p.get("_operation_id")})
            return {key: value for key, value in backup.items() if key != 'manifest'}
        if name == 'prune_backup':
            from .backup_v3 import prune
            if p.get('confirm') is not True:
                raise BusinessError('confirmation_required', '请确认预览中要删除的快照和无引用对象。')
            return prune(self.resources, p['target_dir'], p.get('snapshots', []), apply=True)
        if name == "restore_backup":
            target = Path(p["target_dir"]).resolve()
            if target == self.root or self.root in target.parents:
                raise BusinessError("validation", "恢复位置必须是当前数据空间之外的新目录。")
            result = self.resources.restore_backup(p["path"], target)
            result['report'].pop('manifest', None)
            restored = Store(target, allow_pending_restore=True)
            with restored.connect() as c:
                c.execute("BEGIN IMMEDIATE")
                restored.set_meta(c, "epoch", new_id())
                c.execute("UPDATE jobs SET status='cancelled',generation=generation+1,error=? WHERE status IN ('queued','running','awaiting_review')", (encode({"message": "恢复后需重新创建或核对作业。"}),))
                from .conversations import reset_after_restore
                reset_after_restore(c)
                # Existing configured schedules must be deliberately re-enabled after restore.
                for row in c.execute("SELECT id,data FROM entities WHERE type IN ('schedule','recurring_rule')").fetchall():
                    restored_data = json.loads(row['data'])
                    restored_data['enabled'] = False
                    restored_data['restore_review_required'] = True
                    c.execute('UPDATE entities SET data=?,version=version+1 WHERE id=?', (encode(restored_data), row['id']))
                c.commit()
            marker = target / 'restore_pending.json'
            if marker.exists():
                marker.rename(target / 'restore_reconciled.json')
            return {"target_dir": str(target), "report": result, "message": "已恢复到新的数据空间；从启动器选择该目录后使用。"}
        if name in {"export_asset", "abandon_export"}:
            with self.store.connect() as c:
                e = self.store.get(c, p["id"])
                epoch = self.store.meta(c, 'epoch')
            if e["type"] not in {"asset", "artifact", "bundle"}:
                raise BusinessError("validation", "此记录不是可导出的资料。")
            from .atomic_export import run
            return run(self.resources, p, e, epoch, abandon=name == 'abandon_export')
        return None

    def _dispatch(self, c, name, p, rid, prepared=None):
        if name == 'archive_history':
            from .history_archive import archive, archive_history
            limit = p.get('limit', 100)
            return {'reads': archive(self, c, limit), **archive_history(c, limit)}
        if name == 'restore_context_read':
            from .history_archive import restore
            return restore(self, c, p['operation_id'])
        if name in {'storage_file','clear_material_cache'}:
            from . import storage_cleanup as sc
            return sc.apply_file(self,c,p,rid,prepared) if name=='storage_file' else sc.reset_cache(self,c,rid,prepared)
        if name in {'clean_residual','rehearse_backup'}:
            if name=='rehearse_backup':
                from .storage_cleanup import selected_backup
                from .resources import _write_json, _digest
                path,_=selected_backup(self,{'snapshot':p['path']},required=True)
                if _digest(path/'manifest.json')[0]!=prepared['manifest_sha256']:
                    raise BusinessError('storage_changed','快照已变化，请重新演练。')
                _write_json(self.root/'verified-backup.json',{'snapshot':str(path)},replace=True)
            self.store.change(c,rid,name)
            return prepared
        if name=='resolve_original':
            from .original_review import apply_resolution
            return apply_resolution(self,c,p,rid,prepared)
        if name=='register_original':
            from .original_review import register
            return register(self,c,p,rid,prepared)
        if name in ACADEMIC_COMMANDS:
            return academic_terms.command(self,c,name,p,rid)
        if name in {'create_task_batch', 'split_task'}:
            from .task_batches import apply
            return apply(self, c, p, rid, mode='split' if name == 'split_task' else 'create')
        if name == 'connect_codex':
            settings = self.store.meta(c, 'settings')
            settings['codex_project'] = copy.deepcopy(prepared['project'])
            self.store.set_meta(c, 'settings', settings)
            return prepared['connection']
        if name=='attach_conversation':
            from .session_coordinator import attach
            return attach(self,c,p,rid,prepared)
        if name=='reset_conversation_delivery':
            from .session_coordinator import reset_delivery
            return reset_delivery(self,c,p,rid)

        if name == 'configure_codex':
            result = self._dispatch(c, 'settings', {'settings': {'ai': prepared['ai']}}, rid)
            project = prepared['codex_project']
            if project['status'] in {'ready', 'prepared'}:
                result['settings']['codex_project'] = copy.deepcopy(project)
                self.store.set_meta(c, 'settings', result['settings'])
            # Disabling internal assistance leaves the independent dialogue project connected.
            return {**result, 'codex_project': project}
        if name in {"delete_task", "restore_task"}:
            from .tasks_delete import delete_task, restore_task
            return (delete_task if name == "delete_task" else restore_task)(self, c, p, rid)
        if name == "apply_timetable":
            from .timetable import apply_timetable
            return apply_timetable(self, c, p, rid)
        if name == "correct_recovery_scope":
            from .catchup import correct_recovery_scope
            return correct_recovery_scope(self,c,p,rid)
        if name in {"set_recovery_task", "record_recovery_progress"}:
            from .catchup import set_recovery_task, record_recovery_progress
            return (set_recovery_task if name == "set_recovery_task" else record_recovery_progress)(self, c, p, rid)
        if name == 'add_to_plan':
            from .daily_flow import add_to_plan
            return add_to_plan(self, c, p, rid)
        if name in {'set_recurring_rule', 'materialize_recurring'}:
            from .recurring import set_rule, materialize
            return (set_rule if name == 'set_recurring_rule' else materialize)(self, c, p, rid)
        if name == 'add_source':
            from .sources import add
            return add(self,c,p,rid,prepared)
        if name == 'refile_source':
            from .library import apply_refile
            return apply_refile(self, c, p, rid, prepared)
        if name == 'send_message':
            from .conversations import send
            return send(self,c,p,rid,prepared)
        if name == 'set_task_completion':
            from .reviews import set_task_completion
            return set_task_completion(self,c,p,rid)
        if name in {'adjust_plan','undo_plan_adjustment'}:
            from .plan_adjustment import adjust, undo
            return (adjust if name=='adjust_plan' else undo)(self,c,p,rid)
        if name == 'revise_plan':
            from .daily_flow import revise_plan
            return revise_plan(self,c,p,rid)
        if name == 'submit_daily_review':
            from .reviews import submit_daily
            return submit_daily(self,c,p,rid)
        if name == 'set_review_preferences':
            from .workspace import set_review_preferences
            return set_review_preferences(self,c,p,rid)
        if name == 'attach_local_file':
            from .workspace import attach_local_file
            return attach_local_file(self,c,p,rid,prepared)
        if name in self.extensions.commands:
            definition = self.extensions.commands[name]
            self.extensions.validate(definition, p)
            return definition.handler(self, c, p, rid)
        if name == "create":
            data = p.get("data") or {}
            if p.get("type") == "event" and any(k in data for k in ("timetable_id", "timetable_row_key", "semester_start", "semester_end", "teaching_weeks", "timetable_enabled", "week_numbering", "recess_weeks")):
                raise BusinessError("dedicated_command", "课表固定时段请通过每周课表登记，保证教学周与来源一致。")
            if p.get("type") == "task" and (data.get("task_kind") == "catchup" or any(k.startswith("catchup_") for k in data)):
                raise BusinessError("dedicated_command", "补课与补欠请通过专用登记流程创建，以保留依据和进度。")
            if p.get('type') == 'timetable' and p.get('parent_id') is None and p.get('status', 'active') == 'active':
                from .timetable import validate_timetable_metadata
                metadata = validate_timetable_metadata(data)
                title = p.get('title')
                if not isinstance(title, str) or not title.strip() or len(title) > 300:
                    raise BusinessError('validation', '请填写有效的课表名称。')
                if metadata.get('semester_start') and metadata.get('semester_end'):
                    matches = c.execute("SELECT * FROM entities WHERE type='timetable' AND archived=0 AND status='active' AND trim(title)=? COLLATE NOCASE AND json_extract(data,'$.semester_start')=? AND json_extract(data,'$.semester_end')=? ORDER BY created_at,id LIMIT 2", (title.strip(), metadata['semester_start'], metadata['semester_end'])).fetchall()
                    if len(matches) > 1:
                        raise BusinessError('timetable_duplicate_container', '存在多份同名同范围的课表，请从课表名称菜单选择原课表更新。')
                    if matches:
                        return {'entity': self.store.entity(matches[0]), 'reused': True}
            if p["type"] in RESERVED_TYPES:
                raise BusinessError("dedicated_command", "此类型需要使用对应业务流程创建。")
            return {"entity": self._create(c, p, rid)}
        if name == "update":
            old = self._versioned(c, p)
            if old["type"] in {"feedback", "asset", "artifact", "bundle", "review", "checkin", "plan", "recurring_rule"}:
                raise BusinessError("immutable", "该记录有证据或版本含义；请新增反馈或使用专用流程，原版本会保留。")
            patch = p["patch"]
            updates = patch.get("data") or {}
            if old["type"] == "timetable" and any(k in updates and updates[k] != old["data"].get(k) for k in ("semester_start", "semester_end", "timezone", "week_numbering", "recess_weeks")):
                if c.execute("SELECT 1 FROM entities WHERE type='event' AND json_extract(data,'$.timetable_id')=? LIMIT 1", (old['id'],)).fetchone():
                    raise BusinessError("dedicated_command", "已有课表时段；请通过每周课表同步调整学期范围，避免时段与课表不一致。")
            if old["type"] == "event" and old["data"].get("timetable_id") and any(k in updates and updates[k] != old["data"].get(k) for k in ("date", "recurrence", "until", "timezone", "hard", "time_kind")):
                raise BusinessError("dedicated_command", "课表的星期、学期范围和时区请在每周课表中修改，保证固定框架保持一致。")
            if old["type"] == "event" and any(k in updates and updates[k] != old["data"].get(k) for k in ("timetable_id", "timetable_row_key", "semester_start", "semester_end", "teaching_weeks", "timetable_enabled", "timetable_weekday", "week_numbering", "recess_weeks")):
                raise BusinessError("dedicated_command", "课表教学周和系列归属请通过每周课表调整。")
            if old["type"] == "task" and (any(k.startswith("catchup_") for k in updates) or updates.get("task_kind") == "catchup" and old["data"].get("task_kind") != "catchup"):
                raise BusinessError("dedicated_command", "补欠范围和计量设置请使用专用登记流程修改。")
            if old["type"] == "task" and old["data"].get("catchup_enabled") and "completion_gate" in updates and updates["completion_gate"] != old["data"].get("completion_gate"):
                raise BusinessError("completion_gate", "已登记的补欠完成条件会保留，请另建不同范围的任务，避免旧进度被误用。")
            if set(patch) - {"title", "status", "data"}:
                raise BusinessError("validation", "归属请通过移动操作修改。")
            new = copy.deepcopy(old)
            new.update({k: v for k, v in patch.items() if k != "data"})
            new["data"].update(patch.get("data", {}))
            if new['type'] in ('course','timetable'):
                if 'term_id' in p:
                    academic_terms.assign(c,new['id'],p['term_id'])
                period = academic_terms.member(c,new['id'])
                if period:
                    new = academic_terms.course_fields(new,academic_terms.term(c,period))
            if new['type']=='course' and old['status']!=new['status'] and academic_terms.describe(c,new['id']).get('course_closed'):
                raise BusinessError('course_closed','请从学期管理撤销结课后再修改课程状态。')
            for f in self.types(c)[old['type']].get('fields', []):
                if f.get('read_only') and new['data'].get(f['id']) != old['data'].get(f['id']):
                    raise BusinessError('read_only', '该字段所属模块未启用，原内容仍然保留。')
            self._validate(c, new)
            return {"entity": self._save(c, old, new, rid, "update")}
        if name == "move":
            old = self._versioned(c, p)
            if old["type"] == "recurring_rule":
                raise BusinessError("dedicated_command", "准备规则的归属跟随关联节点，请通过固定准备事项编辑。")
            new = {**old, "parent_id": p.get("parent_id")}
            self._validate(c, new)
            return {"entity": self._save(c, old, new, rid, "move")}
        if name == "archive":
            old = self._versioned(c, p)
            if p.get("archived") and c.execute("SELECT 1 FROM entities WHERE parent_id=? AND archived=0 LIMIT 1", (old["id"],)).fetchone():
                raise BusinessError("active_children", "请先处理仍可见的子项；归档不会自动隐藏它们。")
            if p.get('archived') and c.execute("SELECT 1 FROM entities WHERE type='event' AND archived=0 AND status NOT IN ('done','cancelled') AND json_extract(data,'$.owner_id')=? LIMIT 1", (old['id'],)).fetchone():
                raise BusinessError('active_events', '此事项还有未结束的关联日程，请先独立处理日程；不会随归档自动取消。')
            if p.get('archived') and old['type'] == 'timetable' and c.execute("SELECT 1 FROM entities WHERE type='event' AND archived=0 AND status NOT IN ('done','cancelled') AND json_extract(data,'$.timetable_id')=? AND json_extract(data,'$.timetable_enabled') IS NOT 0 LIMIT 1", (old['id'],)).fetchone():
                raise BusinessError('active_events', '课表仍有启用的固定时段，请先在课表中停用或结束这些时段，再归档。')
            new = {**old, "archived": bool(p["archived"])}
            if not new["archived"]:
                self._validate(c, new)
            return {"entity": self._save(c, old, new, rid, "archive")}
        if name == "promote_checklist":
            old = self._versioned(c, p)
            if old["type"] != "checklist":
                raise BusinessError("validation", "只能将清单项提升为任务。")
            new = {**old, "type": "task", "data": {**old["data"], "promoted_from": "checklist"}}
            return {"entity": self._save(c, old, new, rid, "promote")}
        if name == "link":
            a, b = self.store.get(c, p["source_id"]), self.store.get(c, p["target_id"])
            self._ensure_mutable(c, a)
            self._ensure_mutable(c, b)
            kind = p["kind"]
            if kind not in {"depends_on", "references", "evidence", "supports", "contributes", "supersedes", "uses"} or a["id"] == b["id"]:
                raise BusinessError("validation", "关联类型或目标无效。")
            if kind == "depends_on":
                if a["type"] in {"checklist", "milestone"} or b["type"] == "checklist":
                    raise BusinessError("validation", "清单项没有独立依赖；请先提升为任务。")
                cycle = c.execute("WITH RECURSIVE reach(id) AS (SELECT target_id FROM links WHERE source_id=? AND kind='depends_on' UNION SELECT l.target_id FROM links l JOIN reach r ON l.source_id=r.id WHERE l.kind='depends_on') SELECT 1 FROM reach WHERE id=?", (b["id"], a["id"])).fetchone()
                if cycle:
                    raise BusinessError("cycle", "依赖形成循环，未保存。")
            id = new_id()
            try:
                c.execute("INSERT INTO links VALUES (?,?,?,?,?)", (id, a["id"], b["id"], kind, now()))
            except sqlite3.IntegrityError:
                raise BusinessError("duplicate", "这项关联已经存在。")
            self.store.change(c, rid, "link", after={"id": a["id"], "target_id": b["id"], "link_id": id})
            return {"id": id}
        if name == "unlink":
            row = c.execute("SELECT * FROM links WHERE id=?", (p["id"],)).fetchone()
            if not row:
                raise BusinessError("not_found", "关联不存在。")
            c.execute("DELETE FROM links WHERE id=?", (p["id"],))
            self.store.change(c, rid, "unlink", before={"id": row["source_id"], "target_id": row["target_id"], "link_id": p["id"]})
            return {"id": p["id"]}
        if name == "record_feedback":
            return {"entity": self.feedback(c, p, rid)}
        if name == "create_plan":
            return {"entity": self.create_plan(c, p, rid)}
        if name == "create_checkin":
            from .reviews import legacy_checkin
            return legacy_checkin(self,c,p,rid)
        if name == "respond_checkin":
            checkin = self.store.get(c, p["id"])
            if checkin["type"] != "checkin":
                raise BusinessError("validation", "需要回答对应的询问记录。")
            questions = {q["id"]: q for q in checkin["data"]["questions"]}
            results = []
            seen = set()
            for a in p["answers"]:
                if a["question_id"] not in questions or a["question_id"] in seen:
                    raise BusinessError("validation", "回答编号不属于这一轮询问，或同一项重复出现。")
                seen.add(a["question_id"])
                results.append(self.feedback(c, {"target_id": questions[a["question_id"]]["target_id"], "business_date": checkin["data"]["date"], "dimensions": a["dimensions"], "source_text": p.get("source_text", ""), "checkin_id": checkin["id"], "question_id": a["question_id"]}, rid))
            return {"entities": results, "business_date": checkin["data"]["date"]}
        if name == "save_review":
            metrics = self.review(c, p["start"], p["end"])
            return {"entity": self._create(c, {"type": "review", "title": p.get("title") or f"{p['start']} 至 {p['end']} 回顾", "data": {"start": p["start"], "end": p["end"], "content": p.get("text", ""), "snapshot": metrics}}, rid)}
        if name == "settings":
            old = self.store.meta(c, "settings")
            value = copy.deepcopy(old)
            value.setdefault("favorites", [])
            from .appearance import DEFAULT_APPEARANCE, normalize_appearance
            value.setdefault("appearance", copy.deepcopy(DEFAULT_APPEARANCE))
            if 'show_assistants' not in old.get('appearance', {}):
                value['appearance']['show_assistants'] = bool(old.get('ai', {}).get('enabled'))
            from .chart_preferences import normalize_chart_preferences, validate_chart_preferences
            value["charts"] = normalize_chart_preferences(value.get("charts"))
            from .timetable import normalize_timetable_defaults
            value.setdefault("timetable_defaults", normalize_timetable_defaults({}))
            updates = p["settings"]
            if not isinstance(updates,dict):
                raise BusinessError("validation","系统设置需要键值对象。")
            if "codex_project" in updates:
                raise BusinessError("validation", "对话项目连接信息由配置流程维护，请重新保存 Codex 协助设置。")
            if set(updates) - set(value):
                raise BusinessError("validation", "未知的系统设置。")
            for k, v in updates.items():
                if k == "appearance":
                    value[k] = normalize_appearance(v, current=value[k])
                elif k == "timetable_defaults":
                    if not isinstance(v, dict):
                        raise BusinessError("validation", "课表设置格式无效。")
                    value[k] = normalize_timetable_defaults({**value[k], **v})
                elif k == "charts":
                    value[k] = validate_chart_preferences(v, current=value[k])
                elif k == "ai":
                    if not isinstance(v, dict) or set(v) - (set(value["ai"]) | {"execution_mode"}):
                        raise BusinessError("validation", "AI 设置无效。")
                    if v.get("execution_mode", "background") not in {"background", "desktop_shared"}:
                        raise BusinessError("validation", "请选择有效的 Codex 使用方式。")
                    value[k].update(v)
                else:
                    value[k] = v
            try:
                ZoneInfo(value["timezone"])
            except (ZoneInfoNotFoundError, TypeError, ValueError):
                raise BusinessError("validation", "未知时区。")
            try:
                timeout = int(value["ai"]["timeout_seconds"])
                page_size = int(value['page_size'])
                context_chars = int(value['context_characters'])
                reserve_bytes = int(value['reserve_bytes'])
            except (ValueError, TypeError, OverflowError) as error:
                raise BusinessError("validation","超时、分页、上下文预算和磁盘保留空间需要整数。") from error
            if not 10 <= timeout <= 900:
                raise BusinessError("validation", "AI 超时范围为 10 到 900 秒。")
            if not isinstance(value['favorites'], list) or len(value['favorites']) > 1000 or any(not isinstance(x, str) or len(x) > 128 for x in value['favorites']):
                raise BusinessError('validation', '收藏应为有限的记录编号列表。')
            if not 1 <= page_size <= 500 or not 4096 <= context_chars <= 48000:
                raise BusinessError('validation', '分页或上下文预算超出支持范围。')
            if reserve_bytes < 1024 ** 3:
                raise BusinessError("validation", "磁盘保留空间不得低于 1 GiB。")
            self.store.set_meta(c, "settings", value)
            self.store.change(c, rid, "settings")
            return {"settings": value}
        if name == "install_module":
            m = validate_manifest(p["manifest"], self.types(c))
            old = c.execute("SELECT * FROM modules WHERE id=?", (m["id"],)).fetchone()
            if old and m["version"] <= old["version"]:
                raise BusinessError("version", "新模块版本必须高于已安装版本。")
            if old:
                prior = json.loads(old["manifest"])
                for field in prior.get('fields', []):
                    if field not in m.get('fields', []):
                        raise BusinessError('migration_required', '移除或改变已有扩展字段需要显式迁移。')
                old_types = {t["id"]: t for t in prior.get("types", [])}
                for key, t in old_types.items():
                    new_t = next((x for x in m.get("types", []) if x["id"] == key), None)
                    if new_t is None or any(f not in new_t.get("fields", []) for f in t.get("fields", [])):
                        raise BusinessError("migration_required", "删除或修改已有类型结构需要显式迁移；本次未改动数据。")
            c.execute("INSERT INTO modules VALUES (?,?,1,?) ON CONFLICT(id) DO UPDATE SET version=excluded.version,enabled=1,manifest=excluded.manifest", (m["id"], m["version"], encode(m)))
            self.store.change(c, rid, "install_module")
            return {"module": m}
        if name == "disable_module":
            if not c.execute("SELECT 1 FROM modules WHERE id=?", (p["id"],)).fetchone():
                raise BusinessError("not_found", "模块不存在。")
            c.execute("UPDATE modules SET enabled=0 WHERE id=?", (p["id"],))
            self.store.change(c, rid, "disable_module")
            return {"id": p["id"], "read_only": True}
        if name == "run_workflow":
            row = c.execute("SELECT manifest FROM modules WHERE id=? AND enabled=1", (p["module_id"],)).fetchone()
            if not row:
                raise BusinessError("not_found", "模块未启用。")
            w = next((w for w in json.loads(row[0]).get("workflows", []) if w["id"] == p["workflow_id"]), None)
            if not w:
                raise BusinessError("not_found", "工作流不存在。")
            payload = {**w.get("defaults", {}), **p.get("input", {})}
            if "data" in w.get("defaults", {}):
                payload["data"] = {**w["defaults"]["data"], **p.get("input", {}).get("data", {})}
            return self._dispatch(c, w["action"], payload, rid)
        if name == 'create_notebook_from_pdf':
            source = self.store.get(c, p['asset_id'])
            if source['type'] not in {'asset', 'artifact'}:
                raise BusinessError('validation', '请选择已导入的 PDF 资料。')
            pages = p['pages']
            if not isinstance(pages, list) or not 1 <= len(pages) <= 20 or any(type(n) is not int or n < 1 for n in pages):
                raise BusinessError('validation', '页码应为最多 20 个正整数。')
            value = {'kind': 'pdf_notebook', 'title': p.get('title') or source['title'] + ' 练习', 'relative_path': p.get('relative_path', '练习.ipynb'), 'content': '', 'pages': pages, 'source_sha256': source['data']['sha256'], 'source_versions': [{'id': source['id'], 'version': source['version'], 'sha256': source['data']['sha256']}]}
            return {'job': self.create_job(c, 'create_artifact_job', value, rid)}
        if name in {"create_job", "create_artifact_job"}:
            if name == 'create_job' and p.get('kind') == 'ai':
                internal={'source_owner_scope','analyze_materials','context_operation_id','context','scope_title','ai_config','previous_operation','execution_owner','conversation_id','conversation_scope','provider_thread_id','provider_project_path','provider_contract','history','local_images','source_versions','source_ids','plan_baseline','note_workflow'}
                if (internal | {'desktop_transport', 'desktop_delivery','desktop_managed'}) & set(p.get('input') or {}):
                    raise BusinessError('proposal_scope','会话与图片输入必须由正式讨论入口根据已保存资料建立。')
            return {"job": self.create_job(c, name, p, rid)}
        if name=='resume_context_operation':
            from .context_driver import resume
            return resume(self,c,p,rid)
        if name == "cancel_job":
            job = self._job(c, p["id"])
            if job["status"] not in {"queued", "running", "awaiting_review"}:
                raise BusinessError("job_state", "作业已结束，无法取消。")
            if job['status'] == 'running':
                from .desktop_queue import active_dispatch
                queued = active_dispatch(c, job)
                if queued and queued['reason_code'] != 'queue_withdrawn':
                    raise BusinessError('desktop_stop_in_codex', 'Codex 正在接管此轮，请在原对话中停止。')
            c.execute("UPDATE jobs SET status='cancelled',generation=generation+1,updated_at=? WHERE id=?", (now(), p["id"]))
            if job['status'] == 'queued' and not c.execute("""SELECT 1 FROM desktop_dispatches
                    WHERE job_id=? AND state IN ('sending','uncertain','acknowledged')
                    AND coalesce(reason_code,'')!='queue_withdrawn'""", (job['id'],)).fetchone():
                from .session_coordinator import settle
                settle(c, job['id'], 'reconciled', {'code': 'cancelled_before_dispatch'})
            event = self.cancel_events.get(p["id"])
            if event:
                event.set()
            from .conversations import update_job
            update_job(self,c,job,"cancelled")
            from .conversation_progress import finish
            finish(c, job["id"])
            self.store.change(c, rid, "cancel_job")
            return {"id": p["id"], "status": "cancelled"}
        if name=='review_change':
            from .change_review import decide
            return decide(self,c,p,rid)
        if name == "apply_proposal":
            job = self._job(c, p["id"])
            from .conversations import validate_current_proposal,mark_applied
            validate_current_proposal(self,c,job)
            if job["status"] != "awaiting_review" or job["epoch"] != self.store.meta(c, "epoch"):
                raise BusinessError("job_state", "候选已失效、取消或处理。")
            value=json.loads(job['input'])
            if value.get('context_operation_id'):
                from .context_service import _operation,validate
                validate(self,c,_operation(self,c,value['context_operation_id']),json.loads(job['result']))
            elif job["snapshot_revision"] != self.store.meta(c, "revision"):
                raise BusinessError("stale_proposal", "推理后业务资料已经变化，请重新生成候选。原候选已保留。")
            candidate=json.loads(job['result'])
            if value.get('context_operation_id') and candidate.get('action_manifest'):
                from .context_candidates import iter_actions
                actions=iter_actions(c,value['context_operation_id'])
            else:
                actions=candidate.get('actions',[])
                if len(actions)>30:raise BusinessError('limit','候选操作数量过多。')
            results = [];results_total=0
            adopted_note_id = None
            for action in actions:
                if action["command"] not in CANDIDATE_COMMANDS:
                    raise BusinessError("proposal_scope", "候选含有未授权的操作。")
                from .sources import apply_source_action
                if json.loads(job['input']).get('plan_requested'):
                    from .plan_assistance import apply as apply_daily_plan
                    applied=apply_daily_plan(self,c,job,action,rid)
                else:
                    applied=apply_source_action(self,c,job,action,rid)
                if value.get('note_workflow') is not None and results_total == 0:
                    entity = applied.get('entity') or {}
                    if entity.get('type') == 'note':
                        adopted_note_id = entity['id']
                results_total+=1
                if len(results)<30:
                    if len(encode(applied).encode('utf-8'))>8000:
                        entity=applied.get('entity') or {}
                        applied={'entity_ref':entity.get('id'),'version':entity.get('version')}
                    if len(encode(results+[applied]).encode('utf-8'))<16000:results.append(applied)
            if adopted_note_id and results_total == 1:
                candidate['adopted_note_id'] = adopted_note_id
                c.execute("UPDATE jobs SET status='applied',result=?,updated_at=? WHERE id=?",
                          (encode(candidate), now(), p["id"]))
            else:
                c.execute("UPDATE jobs SET status='applied',updated_at=? WHERE id=?", (now(), p["id"]))
            mark_applied(self,c,job)
            return {"results": results, "results_total":results_total, "job_id": p["id"], "details_query":{"name":"changes","request_id":rid}}
        if name == "import_asset":
            from .sources import _owner, existing_import
            from .library import register, location, ensure_same_destination
            _owner(self,c,p.get('owner_id'))
            existing=existing_import(self,c,p,prepared['sha256'])
            if existing:
                return {'entity':existing,'reused':True,'library':ensure_same_destination(self,c,existing,p.get('library_subdir'))}
            if prepared.get('_existing_id'):
                raise BusinessError('entity_conflict','原资料已变化，请重新核对后导入。')
            data = {**{key:value for key,value in prepared.items() if not key.startswith('_')}, "original_name": Path(p["path"]).name, "source_text": p.get("source_text", "")}
            entity = self._create(c, {"type": "asset", "title": p.get("title") or Path(p["path"]).name, "data": data}, rid)
            if p.get("owner_id"):
                self._dispatch(c, "link", {"source_id": p["owner_id"], "target_id": entity["id"], "kind": "uses"}, rid)
            if prepared.get('_library'): register(c, entity, prepared['_library'])
            return {"entity": entity, 'reused':False, 'library':location(self,c,entity)}
        if name == "create_bundle":
            entries, paths = [], set()
            for item in p["entries"]:
                path = str(item["path"]).replace("\\", "/")
                if not path or path.startswith("/") or ":" in path or any(part in {"", ".", ".."} for part in path.split("/")) or path.casefold() in paths:
                    raise BusinessError("validation", "资料包包含无效或重复的相对路径。")
                paths.add(path.casefold())
                e = self.store.get(c, item["asset_id"])
                if e["type"] not in {"asset", "artifact"}:
                    raise BusinessError("validation", "包成员必须是已有资料版本。")
                entries.append({"path": path, "asset_id": e["id"], "sha256": e["data"]["sha256"], "size": e["data"]["size"]})
            return {"entity": self._create(c, {"type": "bundle", "title": p["title"], "data": {"entries": entries}}, rid)}
        if name in {"backup", "prune_backup", "restore_backup", "export_asset", "abandon_export"}:
            self.store.change(c, rid, name)
            return prepared
        if name == "adopt_artifact":
            old = self._versioned(c, p)
            if old["type"] != "artifact" or not old["data"].get("sha256"):
                raise BusinessError("validation", "只有已固化的成果版本可采纳。")
            return {"entity": self._save(c, old, {**old, "data": {**old["data"], "adopted_at": now()}}, rid, "adopt_artifact")}
        if name == "undo":
            return self.undo(c, p, rid)
        raise BusinessError("unknown_command", "此操作尚未注册。")
