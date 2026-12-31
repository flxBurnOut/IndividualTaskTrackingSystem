"""Service entry point for GUI, background and MCP business operations."""
from __future__ import annotations

import copy
import datetime as dt
import json
from pathlib import Path
import shutil
import sqlite3
import threading
from zoneinfo import ZoneInfo
from .schemas import BusinessError, TYPES
from .storage import Store, now
from . import academic_terms
from .core_contracts import ACADEMIC_COMMANDS, COMMANDS, RequestFields, date_value, time_value
from .core_commands import CommandOperations
from .core_records import RecordOperations
from .core_planning import PlanningOperations


class Core(CommandOperations, RecordOperations, PlanningOperations):
    def __init__(self, data_dir):
        self.store = Store(data_dir)
        self.root = self.store.root
        self.cancel_events = {}
        self._resources = None
        self._desktop_gateway = None
        self._desktop_gateway_lock = threading.Lock()
        self.callback_lookups = threading.BoundedSemaphore(2)
        self.native_poll_cursor = (None, 0)
        self.library_lock = threading.RLock()
        from .original_storage import FileActivity
        self.file_activity = FileActivity()
        from .extensions import ExtensionRegistry
        self.extensions = ExtensionRegistry()

    @property
    def desktop_gateway(self):
        with self._desktop_gateway_lock:
            if self._desktop_gateway is None:
                from .desktop_gateway import DesktopGateway
                self._desktop_gateway = DesktopGateway(self)
            return self._desktop_gateway

    @property
    def resources(self):
        with self.store.connect() as c:
            reserve = self.store.meta(c, 'settings')['reserve_bytes']
        if self._resources is None:
            from .resources import ResourceManager
            self._resources = ResourceManager(self.root, reserve_bytes=reserve)
        else:
            self._resources.reserve_bytes = reserve
        return self._resources

    def types(self, c):
        definitions = copy.deepcopy(TYPES)
        for row in c.execute("SELECT * FROM modules ORDER BY id"):
            manifest = json.loads(row["manifest"])
            for t in manifest.get("types", []):
                definitions[t["id"]] = {"fields": [], "parent_types": [None], "statuses": TYPES["task"]["statuses"], **t, "module": row["id"], "read_only": not row["enabled"]}
            for f in manifest.get("fields", []):
                if f["target_type"] in definitions:
                    definitions[f["target_type"]]["fields"].append({**f, "read_only": not row["enabled"]})
        return definitions

    def query(self, name, **p):
        if name in {'source_content','read_material','read_material_batch','material_image','next_context_step','open_resource','original_review'}:
            with self.store.connect() as c:
                from .original_storage import entity_row
                row=entity_row(c,p.get('source_id') or p.get('id'))
            with self.file_activity.hold(row['sha256'] if row else '*'):
                return self._query_entry(name,p)
        return self._query_entry(name,p)

    def _query_entry(self,name,p):
        p = RequestFields(p)
        for key in ('limit', 'offset', 'after'):
            if key in p and name in {'list', 'changes', 'jobs'}:
                try:
                    p[key] = int(p[key])
                except (TypeError, ValueError, OverflowError):
                    raise BusinessError('validation', f'{key} 需要整数。') from None
        if name=='backup_health':
            from .storage_cleanup import backup_status
            return {'health':backup_status(self,{})[0]}
        if name=='storage_overview':
            from .storage_cleanup import overview
            with self.store.connect() as c:
                return overview(self,c)
        if name=='upgrade_cleanup_preview':
            from .upgrade_storage import prune_snapshots,retain_count
            return prune_snapshots(self.root,retain_count(self.root))
        if name in {'storage_files','storage_file_preview','storage_cache','storage_residuals'}:
            from . import storage_cleanup as sc
            with self.store.connect() as c:
                if name=='storage_files': return sc.page(self,c,p)
                if name=='storage_file_preview': return sc.file_info(self,c,p)
                if name=='storage_cache': return sc.cache_summary(sc.cache_inventory(self,c))
                return sc.residuals(self,c)
        if name in {'backup_manifest', 'verify_backup', 'preview_backup_prune'}:
            from . import backup_v3
            if name == 'backup_manifest':
                return backup_v3.manifest_page(p['path'], p.get('section', 'originals'), p.get('offset', 0), p.get('limit', 40))
            if name == 'preview_backup_prune':
                return backup_v3.prune(self.resources, p['target_dir'], p.get('snapshots', []))
            report = self.resources.verify_backup(p['path'], sample=p.get('sample'))
            return {k: v for k, v in report.items() if k != 'manifest'}
        if name in {'candidate_actions','material_image'} and p.get('operation_id'):
            from .history_archive import restore_if_archived
            with self.store.lock, self.store.connect() as c:
                c.execute('BEGIN IMMEDIATE')
                restore_if_archived(self, c, p['operation_id'])
                from .context_service import _operation
                _operation(self,c,p['operation_id'])
                c.execute('UPDATE context_operations SET updated_at=? WHERE id=?',(now(),p['operation_id']))
                c.commit()
        if name=='candidate_actions':
            from .context_candidates import page
            return page(self,p)
        if name=='material_image':
            import base64
            from .materials import image_bytes
            if p.get('from_job'):
                from .context_history import image
                raw=image(self,p['operation_id'],p['from_job'],p['image_ref'])
            else:raw=image_bytes(self,p['operation_id'],p['image_ref'])
            mime='image/png'
            if len(raw)>1024*1024:
                from PIL import Image
                import io
                with Image.open(io.BytesIO(raw)) as original:
                    image=original.convert('RGB')
                    for quality in (90,80,65,50):
                        output=io.BytesIO();image.save(output,format='JPEG',quality=quality)
                        if output.tell()<=1024*1024:break
                    raw=output.getvalue();mime='image/jpeg'
                if len(raw)>1024*1024:raise BusinessError('image_budget','此图像仍超过视觉单批预算，原件已保留。')
            return {'mime_type':mime,'data':base64.b64encode(raw).decode('ascii')}
        from .context_service import QUERY_NAMES, handle as context_query
        if name in QUERY_NAMES:
            return context_query(self,name,p)

        if name=='conversation_targets':
            from .session_coordinator import candidate_threads
            return {**candidate_threads(self,p.get('conversation_id')),**self.query('state')}

        if name == 'library_destinations':
            from .library import destinations
            with self.library_lock:
                result = destinations(self, p)
                with self.store.connect() as c:
                    return {**result, **self.store.state(c)}
        if name == 'library_folder':
            from .library import browse
            result = browse(self,p)
            with self.store.connect() as c:return {**result,**self.store.state(c)}
        if name == 'codex_connection':
            return {**self.desktop_gateway.status(force=bool(p.get('force'))), **self.query('state')}
        if name == 'codex_models':
            from .model_catalog import list_models
            with self.store.connect() as c:
                settings = copy.deepcopy(self.store.meta(c, 'settings'))
            if 'executable' in p:
                settings['ai']['executable'] = p['executable']
            settings['_codex_project_dir'] = str(self.root/'Codex事务助手')
            result = list_models(settings)
            with self.store.connect() as c:
                return {**result, **self.store.state(c)}
        if name == 'source_content':
            from .sources import content
            result=content(self,p)
            with self.store.connect() as c:
                return {**result,**self.store.state(c)}
        if name == 'open_resource':
            from .workspace import open_resource
            result = open_resource(self, p)
            with self.store.connect() as c:
                return {**result, **self.store.state(c)}
        with self.store.connect() as c:
            c.execute("BEGIN")
            state = self.store.state(c)
            result = self._query(c, name, p)
            if name in {"state", "capabilities"}:
                result["change_cursor"] = self._last_change(c)
            c.rollback()
            return {**result, **state}

    @staticmethod
    def _last_change(c):
        return c.execute("SELECT max(coalesce((SELECT max(seq) FROM changes),0),coalesce((SELECT max(seq) FROM archived_changes),0))").fetchone()[0]

    def _query(self, c, name, p):
        if name=='change_review':
            from .change_review import preview
            return preview(self,c,p['id'])
        if name in {'plan_day','preview_plan_adjustment'}:
            from .plan_adjustment import board, adjust
            return board(self,c,p) if name=='plan_day' else adjust(self,c,p)
        if name == 'history_status':
            from .history_archive import status
            return status(self, c, p)
        if name == 'original_review':
            from .original_review import scan
            return scan(self,c,force=p.get('force') is True)
        if name == 'original_status':
            from .original_review import state
            return state(self,c,p)
        if name == 'academic_terms':
            return academic_terms.terms(c)
        if name == 'academic_preview':
            return academic_terms.preview(c,p)
        if name == 'entity_links':
            return self._links(c,p)
        if name == 'preview_task_batch':
            from .task_batches import preview
            return preview(self, c, p)
        if name == 'dashboard':
            from .dashboard import overview
            return overview(self,c,p)
        if name == 'habits_overview':
            from .habits import overview
            return overview(self,c,p)
        if name in {"timetables", "timetable_week"}:
            from .timetable import timetables, timetable_week
            return (timetables if name == "timetables" else timetable_week)(self, c, p)
        if name == "skills":
            from .skill_workflows import CATALOG, skill_context
            return {"items": [skill_context(k) for k in CATALOG]}
        if name == "recovery_summary":
            from .catchup import recovery_summary
            return recovery_summary(self, c, p)
        if name == 'daily_tasks':
            from .daily_flow import query_tasks
            return query_tasks(self, c, p)
        if name in {'recurring_rules', 'preview_recurring'}:
            from .recurring import query_rules, preview
            return (query_rules if name == 'recurring_rules' else preview)(self, c, p)
        if name == 'sources':
            from .sources import list_sources
            return list_sources(self,c,p)
        if name == 'conversation':
            from .conversations import query
            return query(self,c,p)
        if name in {'daily_review', 'weekly_review'}:
            from .reviews import query_daily, query_weekly
            return (query_daily if name == 'daily_review' else query_weekly)(self,c,p)
        if name == 'actual_feedback':
            from .reviews import query_actual_feedback
            return query_actual_feedback(self, c, p)
        if name == 'review_preferences':
            from .workspace import review_preferences
            return review_preferences(self,c)
        if name == 'workspace_tasks':
            from .task_views import workspace_tasks
            return workspace_tasks(self,c,p)
        if name == 'task_pool':
            from .task_views import task_pool
            return task_pool(self,c,p)
        if name == 'object_workspace':
            from .workspace import object_workspace
            return object_workspace(self,c,p)
        if name in self.extensions.queries:
            definition = self.extensions.queries[name]
            self.extensions.validate(definition, p)
            return definition.handler(self, c, p)
        if name == "state":
            counts = {r[0]: r[1] for r in c.execute("SELECT type,count(*) FROM entities WHERE archived=0 GROUP BY type")}
            settings = self.store.meta(c, "settings")
            return {"schema_version": self.store.meta(c, "schema_version"), "counts": counts, "provider": {"kind": "codex_app_server", "configured": bool(settings["ai"].get("enabled"))}, "data_dir": str(self.root), "sqlite_version": sqlite3.sqlite_version}
        if name == "capabilities":
            modules = [dict(r) for r in c.execute("SELECT * FROM modules")]
            for m in modules:
                m["manifest"] = json.loads(m["manifest"])
            return {"api_version": 1, "types": list(self.types(c).values()), "commands": COMMANDS + list(self.extensions.commands), "code_extensions": self.extensions.describe(),
                    "workflows": [dict(w, module_id=m["id"]) for m in modules if m["enabled"] for w in m["manifest"].get("workflows", [])], "modules": modules}
        if name == "list":
            if 'include_path' in p and type(p['include_path']) is not bool:
                raise BusinessError('validation', '是否显示完整位置需要布尔值。')
            limit = max(1, min(500, int(p.get("limit", 100))))
            offset = max(0, int(p.get("offset", 0)))
            clauses, args = ["archived=?"], [int(bool(p.get("archived", False)))]
            types = p.get("types") or ([p["type"]] if p.get("type") else [])
            if types:
                if len(types) > 50:
                    raise BusinessError("limit", "类型筛选过多。")
                clauses.append("type IN (" + ",".join("?" for _ in types) + ")")
                args.extend(types)
            if 'term_scope' in p or not types or {'course','timetable'}.intersection(types):
                clause, values = academic_terms.scope_filter(c,p.get('term_scope'))
                clauses.append(clause)
                args.extend(values)
            if "parent_id" in p:
                clauses.append("parent_id IS ?")
                args.append(p["parent_id"])
            if p.get("status"):
                clauses.append("status=?")
                args.append(p["status"])
            if p.get("exclude_statuses"):
                excluded = p["exclude_statuses"][:20]
                clauses.append("status NOT IN (" + ",".join("?" for _ in excluded) + ")")
                args.extend(excluded)
            if p.get("search"):
                clauses.append("(title LIKE ? ESCAPE '\\' OR data LIKE ? ESCAPE '\\')")
                pattern = "%" + str(p["search"])[:200].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                args.extend([pattern, pattern])
            where = " AND ".join(clauses)
            total = c.execute("SELECT count(*) FROM entities WHERE " + where, args).fetchone()[0]
            rows = c.execute("SELECT * FROM entities WHERE " + where + " ORDER BY updated_at DESC,id LIMIT ? OFFSET ?", [*args, limit, offset])
            if p.get('include_path'):
                from .presentation import Presenter
                presenter, items, size = Presenter(self, c), [], 0
                for row in rows:
                    entity = self.store.entity(row)
                    entity.update(presenter.location_path(entity))
                    cost = len(json.dumps(entity, ensure_ascii=False).encode('utf-8'))
                    if items and size + cost > 512000: break
                    items.append(entity); size += cost
                return {'items': items, 'total': total, 'next_offset': offset + len(items) if offset + len(items) < total else None}
            return {"items": [self.store.entity(r) for r in rows], "total": total, "next_offset": offset + limit if offset + limit < total else None}
        if name == "get":
            from .presentation import Presenter
            entity = self.store.get(c,p["id"])
            if entity['type'] in ('course','timetable'):
                entity.update(academic_terms.describe(c,entity['id']))
            if p.get('include_path') is True:
                entity.update(Presenter(self, c).location_path(entity))
            if p.get('display') and entity['type'] in {'task','event','milestone','assessment'}:
                entity = Presenter(self,c).entity(entity)
            if p.get('display') and entity['type']=='task':
                from .task_views import state as task_state
                entity['completion_state']=task_state(self,c,entity['id'])
            children = self._query(c, "list", {"parent_id": entity["id"], "limit": 100})
            history = [dict(r) for r in c.execute("SELECT seq,revision,action,request_id,created_at FROM all_changes WHERE entity_id=? ORDER BY seq DESC LIMIT 30", (p["id"],))]
            links = self._links(c,{'id':entity['id'],'limit':p.get('links_limit',500),'offset':p.get('links_offset',0),
                                  'links_revision':p.get('links_revision',self.store.meta(c,'revision'))})
            return {'entity':entity,'children':children['items'],'children_total':children['total'],'history':history,
                    'links':links['items'],'links_total':links['total'],'links_next_offset':links['next_offset'],'links_revision':links['links_revision']}
        if name == "changes":
            if p.get("epoch") and p["epoch"] != self.store.meta(c, "epoch"):
                return {"items": [], "cursor": self._last_change(c), "reset_required": True}
            after = max(0, int(p.get("after", 0)))
            limit = max(1, min(500, int(p.get("limit", 100))))
            items = [dict(r) for r in c.execute("SELECT seq,revision,entity_id,action,created_at FROM all_changes WHERE seq>? ORDER BY seq LIMIT ?", (after, limit))]
            return {"items": items, "cursor": items[-1]["seq"] if items else after, "reset_required": False}
        if name == 'operation':
            row = c.execute('SELECT * FROM io_operations WHERE request_id=?', (p['request_id'],)).fetchone()
            if not row:
                return {'found': False}
            operation = dict(row)
            for key in ('payload', 'result', 'error'):
                operation[key] = json.loads(operation[key]) if operation[key] else None
            return {'found': True, 'operation': operation}
        if name == "receipt":
            r = c.execute("SELECT * FROM all_receipts WHERE request_id=?", (p["request_id"],)).fetchone()
            if not r:
                return {"found": False}
            return {"found": True, "receipt": {"request_id": r["request_id"], "result": json.loads(r["result"]), "revision": r["revision"], "epoch": r["epoch"]}}
        if name in {"today", "plan_context"}:
            day = p.get("date") or self.today(c)
            context = self.plan_context(c, day, p.get("mode", "standard"))
            if name == "plan_context":
                return context
            plans = [self.store.entity(r) for r in c.execute("SELECT * FROM entities WHERE type='plan' AND archived=0 AND json_extract(data,'$.date')=? ORDER BY updated_at DESC,rowid DESC LIMIT 20", (day,))]
            from .reviews import _latest_plan
            current_plan = _latest_plan(self,c,day)
            notices = [self.store.entity(r) for r in c.execute("SELECT * FROM entities WHERE type='notification' AND archived=0 AND (json_extract(data,'$.seen') IS NULL OR json_extract(data,'$.seen')=0) ORDER BY created_at DESC LIMIT 30")]
            return {"date": day, "tasks": context["tasks"], "events": context["hard_events"], "plans": plans,
                    "current_plan_id": current_plan['id'] if current_plan else None,
                    "current_plan_version": current_plan['version'] if current_plan else None,
                    "notifications": notices, "counts": context["coverage"], "unknowns": context["unknowns"]}
        if name == "review":
            return self.review(c, p["start"], p["end"])
        if name == 'assistant_activity':
            counts = {row['status']: row['total'] for row in c.execute("SELECT status,count(*) AS total FROM jobs WHERE status IN ('queued','running','awaiting_review') GROUP BY status")}
            from .change_review import cards
            return {'active': counts.get('queued', 0) + counts.get('running', 0),
                    'awaiting_review': counts.get('awaiting_review', 0),
                    'changes':cards(self,c) if counts.get('awaiting_review') else []}
        if name == "jobs":
            limit = max(1, min(100, int(p.get('limit', 30))))
            offset = max(0, int(p.get('offset', 0)))
            where, args = (' WHERE status=?', [p['status']]) if p.get('status') else ('', [])
            total = c.execute('SELECT count(*) FROM jobs' + where, args).fetchone()[0]
            sql = "SELECT id,kind,status,epoch,snapshot_revision,generation,created_at,updated_at,substr(json_extract(input,'$.prompt'),1,300) AS prompt,substr(json_extract(input,'$.title'),1,300) AS title,substr(json_extract(result,'$.summary'),1,500) AS summary,substr(json_extract(error,'$.message'),1,500) AS error_message FROM jobs"
            items = []
            for row in c.execute(sql + where + ' ORDER BY created_at DESC LIMIT ? OFFSET ?', [*args, limit, offset]):
                value = dict(row)
                value['input'] = {'prompt': value.pop('prompt') or '', 'title': value.pop('title') or ''}
                value['result'] = {'summary': value.pop('summary') or ''}
                value['error'] = {'message': value.pop('error_message')} if value.get('error_message') else None
                value['detail_required'] = True
                items.append(value)
            return {'items': items, 'total': total, 'next_offset': offset + limit if offset + limit < total else None}
        if name == "job":
            row = c.execute('SELECT * FROM jobs WHERE id=?', (p['id'],)).fetchone()
            if not row:
                raise BusinessError('not_found', '作业不存在。')
            value = dict(row)
            for key in ['input', 'result', 'error']:
                value[key] = json.loads(value[key]) if value[key] else None
            if value['status']=='awaiting_review' and (value['result'] or {}).get('actions'):
                from .change_review import preview
                try:
                    value['has_change_review']=preview(self,c,value['id'])['complete']
                except BusinessError:
                    value['has_change_review']=False
            return {'job': value}
        if name == "settings":
            return {"settings": self.store.meta(c, "settings"), "modules": self._query(c, "capabilities", {})["modules"]}
        if name in {'learning_summary', 'assessment_summary', 'collection_summary', 'project_summary', 'coverage_gaps'}:
            from .domains import query_domain
            return query_domain(self, c, name, p)
        if name == "warnings":
            from .planning import warning_query
            return warning_query(self,c,p)
        if name == "diagnostics":
            return {"database_bytes": self.store.path.stat().st_size, "wal_bytes": Path(str(self.store.path) + "-wal").stat().st_size if Path(str(self.store.path) + "-wal").exists() else 0,
                    "disk_free_bytes": shutil.disk_usage(self.root).free, "sqlite_version": sqlite3.sqlite_version,
                    "unfinished_file_operations": c.execute("SELECT count(*) FROM io_operations WHERE status != 'committed'").fetchone()[0],
                    "pending_jobs": c.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0], "schema_version": self.store.meta(c, "schema_version")}
        raise BusinessError("unknown_query", "未注册的查询。", {"name": name})

    def today(self, c):
        return dt.datetime.now(ZoneInfo(self.store.meta(c, "settings")["timezone"])).date().isoformat()
