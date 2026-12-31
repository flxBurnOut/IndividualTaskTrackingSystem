"""Business record validation, relationships, feedback and undo."""
from __future__ import annotations

import copy
import json
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from .schemas import BusinessError, TYPES, validate_dimensions
from .ai_commands import CANDIDATE_COMMANDS
from .storage import encode, new_id, now
from . import academic_terms
from .core_contracts import date_value, time_value


class RecordOperations:
    def _links(self, c, p):
        identifier = p['id']
        self.store.get(c,identifier)
        limit, offset = p.get('limit',100), p.get('offset',0)
        if type(limit)!=int or not 1<=limit<=500 or type(offset)!=int or offset<0:
            raise BusinessError('validation','关联分页范围无效。')
        revision = self.store.meta(c,'revision')
        if p.get('links_revision',revision)!=revision:
            raise BusinessError('revision_conflict','关联列表已更新，请从第一页重新读取。')
        where = ' WHERE l.source_id=? OR l.target_id=?'
        total = c.execute('SELECT count(*) FROM links l'+where,(identifier,identifier)).fetchone()[0]
        rows = c.execute("""SELECT l.*,a.title AS source_title,b.title AS target_title,
            CASE WHEN l.source_id=? THEN b.title ELSE a.title END AS other_title FROM links l
            JOIN entities a ON a.id=l.source_id JOIN entities b ON b.id=l.target_id"""+where+
            ' ORDER BY l.id LIMIT ? OFFSET ?',(identifier,identifier,identifier,limit,offset))
        items = [dict(row) for row in rows]
        return {'items':items,'total':total,'links_revision':revision,'next_offset':offset+len(items) if offset+len(items)<total else None}

    def _versioned(self, c, p):
        old = self.store.get(c, p['id'])
        self._ensure_mutable(c, old)
        if p.get('version') != old['version']:
            raise BusinessError('entity_conflict', f"「{old['title']}」已被修改，请重新读取并核对你的编辑。",
                                {'id': old['id'], 'current_version': old['version']})
        return old

    def _create(self, c, p, rid):
        timestamp = now()
        entity = {'id': new_id(), 'type': p['type'], 'title': p['title'], 'parent_id': p.get('parent_id'), 'status': p.get('status', 'active'), 'archived': False, 'data': copy.deepcopy(p.get('data', {})), 'version': 1, 'created_at': timestamp, 'updated_at': timestamp}
        term_id=None
        if entity['type'] in ('course','timetable'):
            term_id=academic_terms.resolve_new(c,entity['data'],p.get('term_id'),'term_id' in p)
            if term_id:entity=academic_terms.course_fields(entity,academic_terms.term(c,term_id))
        self._validate(c, entity)
        c.execute('INSERT INTO entities VALUES (?,?,?,?,?,?,?,?,?,?)', (entity['id'], entity['type'], entity['title'], entity['parent_id'], entity['status'], 0, encode(entity['data']), 1, timestamp, timestamp))
        if entity['type'] in ('course','timetable'):
            academic_terms.assign(c,entity['id'],term_id)
        self.store.change(c, rid, 'create', after=entity)
        return entity

    def _save(self, c, old, new, rid, action):
        new = copy.deepcopy(new)
        new['version'], new['updated_at'] = old['version'] + 1, now()
        c.execute('UPDATE entities SET type=?,title=?,parent_id=?,status=?,archived=?,data=?,version=?,updated_at=? WHERE id=?', (new['type'], new['title'], new['parent_id'], new['status'], int(new['archived']), encode(new['data']), new['version'], new['updated_at'], old['id']))
        self.store.change(c, rid, action, old, new)
        return new

    def _validate(self, c, e):
        definition = self.types(c).get(e['type'])
        if not definition:
            raise BusinessError('unknown_type', '业务类型未注册；请先安装对应模块。')
        if definition.get('read_only'):
            raise BusinessError('read_only', '所属模块未启用；历史资料仍可读取。')
        if not isinstance(e['title'], str) or not e['title'].strip() or len(e['title']) > 300:
            raise BusinessError('validation', '标题不能为空，且应不超过 300 字符。')
        e['title'] = e['title'].strip()
        if e['status'] not in definition.get('statuses', TYPES['task']['statuses']):
            raise BusinessError('validation', '未知的状态。')
        if not isinstance(e['data'], dict) or len(encode(e['data']).encode()) > 128 * 1024:
            raise BusinessError('limit', '单条记录过大，请将大内容作为资料附件保存。')
        for f in definition.get('fields', []):
            value = e['data'].get(f['id'])
            if value is None or value == '':
                if f.get('required'):
                    raise BusinessError('validation', '请填写' + f['label'] + '。')
                continue
            kind, valid = f.get('type', 'text'), True
            if kind in {'text', 'multiline'}:
                valid = isinstance(value, str) and len(value) <= 60000
            elif kind == 'selection':
                valid = isinstance(value, str) and len(value) <= 200 or isinstance(value, list) and len(value) <= 30 and all(isinstance(x,str) and 0<len(x)<=100 for x in value)
            elif kind == 'integer':
                valid = type(value) is int and value >= 0
            elif kind == 'number':
                valid = type(value) in (float, int) and value >= 0
            elif kind == 'boolean':
                valid = type(value) is bool
            elif kind == 'choice':
                valid = value in f.get('options', [])
            elif kind == 'date':
                date_value(value, f['label'])
            elif kind == 'time':
                time_value(value)
            if not valid:
                raise BusinessError('validation', f['label'] + '的值不符合字段格式。')
        parent = self.store.get(c, e['parent_id']) if e.get('parent_id') else None
        if (parent['type'] if parent else None) not in definition['parent_types']:
            raise BusinessError('parent_type', '此对象不能放在选择的父级下。')
        if parent and parent['archived']:
            raise BusinessError('archived_parent', '父级已归档，请先恢复父级。')
        depth, cursor, seen = 0, parent, {e['id']}
        while cursor:
            if cursor['id'] in seen:
                raise BusinessError('cycle', '移动会形成父子循环。')
            seen.add(cursor['id'])
            depth += 1
            if depth >= 32:
                raise BusinessError('depth', '层级超过 32 层，请简化归属或使用关联。')
            cursor = self.store.get(c, cursor['parent_id']) if cursor['parent_id'] else None
        height = c.execute('WITH RECURSIVE d(id,n) AS (SELECT id,1 FROM entities WHERE parent_id=? UNION ALL SELECT e.id,d.n+1 FROM entities e JOIN d ON e.parent_id=d.id WHERE d.n<33) SELECT coalesce(max(n),0) FROM d', (e['id'],)).fetchone()[0]
        if depth + height >= 32:
            raise BusinessError('depth', '移动后的整个分支超过层级限制。')
        data = e['data']
        if e['type'] == 'timetable':
            from .timetable import validate_timetable_metadata
            validate_timetable_metadata(data)
        if e['type'] in {'event', 'schedule'} and data.get('timezone'):
            try:
                ZoneInfo(data['timezone'])
            except (ZoneInfoNotFoundError,TypeError,ValueError):
                raise BusinessError('validation', '时区无效。')
        if e['type'] == 'event':
            if data.get('timetable_id') and data.get('start') and data.get('end') and data['start'] == data['end']:
                raise BusinessError('timetable_time', '课表开始和结束不能相同；请明确时段，不能视为全天。')
            if data.get('owner_id'):
                owner = self.store.get(c, data['owner_id'])
                if owner['type'] not in {'domain', 'project', 'course', 'activity', 'phase'} or owner['archived']:
                    raise BusinessError('event_owner', '请选择仍在使用的领域、项目、课程、活动或阶段作为事件归属。')
            if data.get('until') and data.get('date') and data['until'] < data['date']:
                raise BusinessError('validation', '重复结束日期不能早于开始日期。')
            if data.get('exceptions'):
                if not isinstance(data['exceptions'], dict) or len(data['exceptions']) > 366:
                    raise BusinessError('validation', '周期例外需要按日期记录。')
                for day, exception in data['exceptions'].items():
                    date_value(day)
                    if not isinstance(exception, dict) or set(exception) - {'cancelled', 'start', 'end', 'personal_choice', 'replacement_target_id'}:
                        raise BusinessError('validation', '周期例外格式无效。')
                    if 'cancelled' in exception and type(exception['cancelled']) is not bool:
                        raise BusinessError('validation', '单次停课需要明确的是或否。')
                    if data.get('timetable_id'):
                        occurrence = date_value(day)
                        if not data['semester_start'] <= day <= data['semester_end'] or occurrence.weekday() != date_value(data['date']).weekday():
                            raise BusinessError('timetable_exception', '单次例外必须在本课表行的星期和学期范围内。')
                        start, end = exception.get('start', data.get('start')), exception.get('end', data.get('end'))
                        if start and end and start == end:
                            raise BusinessError('timetable_time', '单次时段开始和结束不能相同。')
                    for key in ('start', 'end'):
                        if exception.get(key):
                            time_value(exception[key])
        if e['type'] == 'schedule' and data.get('enabled'):
            if not data.get('time') or not data.get('workflow') or not data.get('frequency'):
                raise BusinessError('validation', '启用定时任务前请设置时间、频率和工作流。')
            if data.get('frequency') == 'weekly' and data.get('weekday') not in range(7):
                raise BusinessError('validation', '星期范围为 0 到 6。')
        for row in c.execute('SELECT manifest FROM modules WHERE enabled=1'):
            for rule in json.loads(row[0]).get('rules', []):
                if rule.get('target_type') != e['type']:
                    continue
                value, op = data.get(rule['field']), rule['operator']
                ok = True
                if op == 'required':
                    ok = value is not None and value != ''
                elif value is not None:
                    try:
                        ok = {'min': lambda: value >= rule['value'], 'max': lambda: value <= rule['value'], 'one_of': lambda: value in rule['value']}[op]()
                    except (TypeError, KeyError):
                        ok = False
                if not ok:
                    raise BusinessError('rule_conflict', rule.get('message', '内容不符合已启用的业务规则。'))

    def feedback(self, c, p, rid):
        target = self.store.get(c, p['target_id'])
        if target['type'] == 'task' and target['archived']:
            raise BusinessError('task_deleted', '任务已删除，请先恢复后再更正反馈。')
        self._ensure_mutable(c, target)
        day = date_value(p['business_date']).isoformat()
        validate_dimensions(p['dimensions'])
        if not isinstance(p.get('source_text'), str) or not p['source_text'].strip():
            raise BusinessError('source_required', '反馈需要保留用户原话或明确填写的来源。')
        data = {'target_id': target['id'], 'target_version': target['version'], 'business_date': day, 'dimensions': p['dimensions'], 'source_text': p['source_text'], 'reported_at': now()}
        for key in ('checkin_id', 'question_id', 'supersedes_id'):
            if p.get(key):
                data[key] = p[key]
        if data.get('supersedes_id'):
            prior = self.store.get(c, data['supersedes_id'])
            if prior['type'] != 'feedback' or prior['data']['target_id'] != target['id'] or prior['data']['business_date'] != day:
                raise BusinessError('validation', '更正必须对应同一对象、同一业务日期的反馈。')
        return self._create(c, {'type': 'feedback', 'title': day + ' · ' + target['title'], 'data': data}, rid)


    def create_job(self, c, command, p, rid):
        id, stamp = new_id(), now()
        kind = 'artifact' if command == 'create_artifact_job' else p.get('kind')
        if kind not in {'ai', 'artifact'}:
            raise BusinessError('executor_unavailable', '执行器尚未配置。可以先登记运行记录，软件不会假报执行成功。')
        value = copy.deepcopy(p if kind == 'artifact' else p.get('input', {}))
        if kind == 'ai':
            settings = self.store.meta(c, 'settings')
            if not settings['ai'].get('enabled'):
                raise BusinessError('ai_not_configured', '请先在设置中启用并配置本机 Codex；本地管理功能可以继续使用。')
            if not isinstance(value.get('prompt'), str) or not value['prompt'].strip():
                raise BusinessError('validation', '请输入需要分析或安排的内容。')
            day = value.get('date') or self.today(c)
            from .context_service import create as create_context
            value['context'] = create_context(self,c,scope={**(value.get('conversation_scope') or {'kind':'general'}),'date':day,
                    'source_owner_scope':value.get('source_owner_scope'),'analyze_materials':value.get('analyze_materials',bool(value.get('source_ids') or value.get('context_ids')))},
                goal=value['prompt'],job_id=id,sources=value.get('source_ids') or [],selected=value.get('context_ids') or [])
            value['context_operation_id']=value['context']['operation_id']
            value['allowed_commands'] = sorted(CANDIDATE_COMMANDS)
            value['context_characters'] = len(encode(value['context']))

        else:
            if p.get('kind') not in {'text', 'markdown', 'csv', 'notebook', 'docx', 'pdf', 'pdf_notebook'}:
                raise BusinessError('executor_unavailable', '此成果格式尚未注册执行器。')
            if not p.get('relative_path') or 'content' not in p:
                raise BusinessError('validation', '成果需要文件名和内容。')
            if p.get('owner_id'):
                self.store.get(c, p['owner_id'])
        c.execute('INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?)', (id, kind, 'queued', encode(value), None, None, self.store.meta(c, 'epoch'), self.store.meta(c, 'revision') + 1, 1, stamp, stamp))
        self.store.change(c, rid, 'create_job')
        return {'id': id, 'kind': kind, 'status': 'queued', 'input': value, 'created_at': stamp}

    def _job(self, c, id):
        row = c.execute('SELECT * FROM jobs WHERE id=?', (id,)).fetchone()
        if not row:
            raise BusinessError('not_found', '作业不存在。')
        return dict(row)

    def undo(self, c, p, rid):
        if c.execute("SELECT 1 FROM all_receipts WHERE request_id=? AND command='adjust_plan'",(p['request_id'],)).fetchone():
            raise BusinessError('undo_scope','请从计划中撤销调整，同时核对两天的版本和反馈。')
        changes = list(c.execute('SELECT * FROM all_changes WHERE request_id=? ORDER BY seq DESC', (p['request_id'],)))
        if not changes or any(r['action'] not in {'create', 'update', 'move', 'archive', 'promote', 'adopt_artifact'} for r in changes):
            raise BusinessError('undo_scope', '此操作不能整体撤销；请通过对应业务流程更正。')
        result = []
        for row in changes:
            after = json.loads(row['after_value'])
            current = self.store.get(c, row['entity_id'])
            if current['version'] != after['version']:
                raise BusinessError('undo_conflict', '撤销目标后来已被修改；请先核对。')
            if current['type'] in {'feedback', 'asset', 'artifact', 'bundle'}:
                raise BusinessError('immutable', '证据记录使用更正或归档，不能撤销后抹除。')
            if row['before_value']:
                restored = json.loads(row['before_value'])
                self._validate(c, restored)
            else:
                if c.execute('SELECT 1 FROM entities WHERE parent_id=? AND archived=0', (current['id'],)).fetchone():
                    raise BusinessError('active_children', '记录已有子项，不能撤销创建。')
                restored = {**current, 'archived': True}
            result.append(self._save(c, current, restored, rid, 'undo'))
        return {'entities': result}


    def _ensure_mutable(self, c, entity):
        definition = self.types(c).get(entity['type'])
        if definition is None or definition.get('read_only'):
            raise BusinessError('read_only', '此对象所属模块不可用，只能读取历史内容。')
