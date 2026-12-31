"""Business calendar, planning and review operations."""
from __future__ import annotations

import copy
import datetime as dt
import json
from zoneinfo import ZoneInfo
from .schemas import BusinessError
from .storage import new_id
from . import academic_terms
from .core_contracts import date_value, time_value


class PlanningOperations:
    def _events(self, c, day):
        target_date = date_value(day)
        zone = ZoneInfo(self.store.meta(c, 'settings')['timezone'])
        events, unknowns = [], []
        from .timetable import occurs_on
        from .event_time import local_datetime
        lo = dt.datetime.combine(target_date, dt.time(), zone)
        hi = lo + dt.timedelta(days=1)
        # Complete scan: paging candidate tasks must never omit hard constraints.
        visibility = academic_terms.visible(c,'id') if day>=self.today(c) else '1'
        for row in c.execute("SELECT * FROM entities WHERE type='event' AND archived=0 AND status!='cancelled' AND "+visibility):
            entity = self.store.entity(row)
            d = entity['data']
            if not d.get('hard', True):
                continue
            if not d.get('date'):
                unknowns.append({'id': entity['id'], 'title': entity['title'], 'reason': '日程日期未知'})
                continue
            origin = date_value(d['date'])
            source_zone = ZoneInfo(d.get('timezone') or str(zone))
            first = max(1, lo.astimezone(source_zone).date().toordinal() - 1)
            last = (hi - dt.timedelta(microseconds=1)).astimezone(source_zone).date().toordinal()
            for ordinal in sorted(set(range(first, last + 1)) | {target_date.toordinal()}):
                candidate = dt.date.fromordinal(ordinal)
                if candidate < origin or (d.get('until') and candidate > date_value(d['until'])):
                    continue
                repeat = d.get('recurrence', 'none')
                occurs = candidate == origin or repeat == 'daily' or repeat == 'weekly' and candidate.weekday() == origin.weekday() or repeat == 'monthly' and candidate.day == origin.day
                if not occurs or not occurs_on(d, candidate):
                    continue
                exception = d.get('exceptions', {}).get(candidate.isoformat(), {})
                if exception.get('cancelled'):
                    continue
                values = {**d, **exception}
                if not values.get('start') or not values.get('end') or values.get('time_kind') in {'date_only', 'approximate', 'unknown'}:
                    if candidate == target_date:
                        unknowns.append({'id': entity['id'], 'title': entity['title'], 'reason': '固定日程时段待确认'})
                        events.append({**entity, 'occurrence_date': candidate.isoformat(), 'start_minute': None, 'end_minute': None})
                    continue
                a, b = time_value(values['start']), time_value(values['end'])
                try:
                    start = local_datetime(candidate, a, source_zone).astimezone(zone)
                    end = local_datetime(candidate + dt.timedelta(days=int(b <= a)), b, source_zone).astimezone(zone)
                except ValueError:
                    approximate = dt.datetime.combine(candidate, dt.time(a // 60, a % 60), source_zone).astimezone(zone)
                    if approximate < hi and approximate + dt.timedelta(days=1) > lo:
                        unknowns.append({'id': entity['id'], 'title': entity['title'], 'reason': '夏令时转换导致日程时间不存在或有歧义，请确认具体时段'})
                        events.append({**entity, 'occurrence_date': candidate.isoformat(), 'start_minute': None, 'end_minute': None})
                    continue
                if start < hi and end > lo:
                    events.append({**entity, 'occurrence_date': candidate.isoformat(), 'start_minute': max(0, int((start - lo).total_seconds() // 60)), 'end_minute': min(1440, int((end - lo).total_seconds() // 60)), 'effective': values})
        return events, unknowns

    def _rules(self, c, day):
        result = []
        for row in c.execute("SELECT * FROM entities WHERE type='rule' AND archived=0 AND status NOT IN ('done','cancelled','draft')"):
            e = self.store.entity(row)
            d = e['data']
            if d.get('enabled',True) is not False and (d.get('effective_from') or day) <= day <= (d.get('effective_until') or day):
                result.append(e)
        return result

    def plan_context(self, c, day, mode):
        date_value(day)
        events, unknowns = self._events(c, day)
        from .task_views import rows_sql, ENTITY_COLUMNS
        from .presentation import Presenter, owner_sort_sql
        presenter=Presenter(self,c)
        active_sql="SELECT * FROM ("+rows_sql("e.status NOT IN ('cancelled','draft') AND "+academic_terms.visible(c,"e.id"),day)+") e WHERE completion_state IS NULL OR completion_state!='done'"
        total=c.execute('SELECT count(*) FROM ('+active_sql+')').fetchone()[0]
        # Today's dated candidates cannot disappear behind recently imported tasks.
        priority="CASE WHEN (nullif(json_extract(e.data,'$.scheduled_date'),'') IS NOT NULL AND json_extract(e.data,'$.scheduled_date')<=?) OR (nullif(json_extract(e.data,'$.due_date'),'') IS NOT NULL AND json_extract(e.data,'$.due_date')<=?) THEN 0 ELSE 1 END"
        sort_date="min(coalesce(nullif(json_extract(e.data,'$.scheduled_date'),''),'9999-12-31'),coalesce(nullif(json_extract(e.data,'$.due_date'),''),'9999-12-31'))"
        active=[]
        for row in c.execute(active_sql+' ORDER BY '+priority+','+owner_sort_sql()+','+sort_date+',e.created_at,e.id LIMIT 100',(day,day)):
            entity=presenter.entity(self.store.entity({key:row[key] for key in ENTITY_COLUMNS}))
            entity['completion_state']=row['completion_state'];active.append(entity)
        events=[presenter.entity(event) for event in events]
        tasks={'total':total,'next_offset':100 if total>100 else None}
        rules, protected, capacity = self._rules(c, day), [], None
        for rule in rules:
            d = rule['data']
            if rule['parent_id'] is not None or rule['status'] in {'done', 'cancelled', 'draft'} or rule['data'].get('enabled', True) is False or any(rule['data'].get(key) is not None and rule['data'].get(key) != '' for key in ('target_types','event_kind','task_kind')):
                continue
            if d.get('rule_kind') == 'capacity' and d.get('minutes') is not None:
                capacity = min(capacity, d['minutes']) if capacity is not None else d['minutes']
            if d.get('rule_kind') == 'protected_time' and d.get('start') and d.get('end'):
                a, b = time_value(d['start']), time_value(d['end'])
                spans = [(a, b)] if b > a else [(0, b), (a, 1440)]
                protected.extend({'id': rule['id'], 'title': rule['title'], 'start_minute': x, 'end_minute': y} for x, y in spans)
        occupied = sorted([(e['start_minute'], e['end_minute']) for e in events if e['start_minute'] is not None] + [(e['start_minute'], e['end_minute']) for e in protected])
        windows, cursor = [], 0
        for a, b in occupied:
            if cursor < a:
                windows.append({'start_minute': cursor, 'end_minute': a})
            cursor = max(cursor, b)
        if cursor < 1440:
            windows.append({'start_minute': cursor, 'end_minute': 1440})
        return {'date': day, 'mode': mode, 'tasks': active, 'hard_events': events, 'protected_times': protected, 'free_windows': windows, 'capacity_minutes': capacity, 'rules': rules, 'unknowns': unknowns, 'coverage': {'tasks_total': tasks['total'], 'tasks_returned': len(active), 'tasks_paged': tasks['next_offset'] is not None, 'hard_constraints_complete': True}, 'guidance': '计划时间为软估计，完成门保持不变。未知时段不可当作空闲。分页候选不代表完整任务集合。'}

    def create_plan(self, c, p, rid, *, _retained=(), _historical_retained=(), _preview=False):
        day, mode = date_value(p['date']).isoformat(), p.get('mode', 'standard')
        if mode not in {'standard', 'low_state', 'no_precise_time', 'rest'}:
            raise BusinessError('validation', '未知的计划方式。')
        blocks = copy.deepcopy(p.get('blocks', []))
        if not isinstance(blocks, list) or len(blocks) > 100:
            raise BusinessError('limit', '单日时间块过多。')
        if mode == 'rest' and blocks:
            raise BusinessError('validation', '休整计划不安排工作块。')
        context = self.plan_context(c, day, mode)
        occupied, targets, minutes_total = [], set(), 0
        for i, block in enumerate(blocks):
            retained = i < len(_retained) and block == _retained[i]
            historical = retained and i < len(_historical_retained) and block == _historical_retained[i]
            target = self.store.get(c, block['target_id'])
            from .daily_flow import completed_on_or_before
            closed = completed_on_or_before(self,c,target,day) if target['type']=='task' else target['status']=='done'
            if not retained and (target['archived'] or target['type'] not in {'task', 'event', 'milestone'} or target['status']=='cancelled' or closed):
                raise BusinessError('plan_target', '计划只能安排可执行的活动记录。')
            if target['id'] in targets:
                raise BusinessError('duplicate', '同一任务不要重复加入计划；请使用子任务区分工作。')
            targets.add(target['id'])
            if not retained:
                if block.get('target_version') is not None and block['target_version']!=target['version']:
                    raise BusinessError('context_changed','计划中的任务已被更新，请重新核对该项。',{'id':target['id']})
                block['target_version'] = target['version']
                gate = target['data'].get('completion_gate') or target['data'].get('acceptance') or ''
                if block.get('completion_gate') and gate and block['completion_gate'] != gate:
                    raise BusinessError('completion_gate', '计划不能修改任务已有的完成条件。')
                block['completion_gate'] = gate or block.get('completion_gate', '')
            if block.get('start') or block.get('end'):
                if mode == 'no_precise_time' and not historical:
                    raise BusinessError('validation', '无精确排时计划只保留顺序与估时。')
                if context['unknowns'] and not historical:
                    raise BusinessError('uncertain_time', '固定事件时间待确认，请补充信息或使用无精确排时方式。', {'unknowns': context['unknowns']})
                a, z = time_value(block.get('start')), time_value(block.get('end'))
                if z <= a:
                    raise BusinessError('validation', '计划块结束应晚于开始，跨午夜请拆为两日。')
                for event in ([] if historical else [*context['hard_events'], *context['protected_times']]):
                    if event['id'] != target['id'] and event['start_minute'] is not None and a < event['end_minute'] and z > event['start_minute']:
                        raise BusinessError('schedule_conflict', '与固定时段“' + event['title'] + '”冲突。')
                if target['type'] == 'event' and not historical:
                    matches = [e for e in context['hard_events'] if e['id'] == target['id']]
                    if matches and not any(e['start_minute'] == a and e['end_minute'] == z for e in matches):
                        raise BusinessError('schedule_conflict', '固定事件应保持正式时段；改期需先更新日程来源。')
                if not historical and any(a < y and z > x for x, y in occupied):
                    raise BusinessError('schedule_conflict', '时间块互相重叠。')
                occupied.append((a, z))
                block['minutes'] = z - a
            if block.get('minutes') is not None:
                if type(block['minutes']) is not int or not 1 <= block['minutes'] <= 1440:
                    raise BusinessError('validation', '估时必须是 1 至 1440 分钟。')
                minutes_total += block['minutes']
            if historical:
                continue  # Preserve executed history; future retained blocks still need dependency checks.
            for dep in c.execute("SELECT e.* FROM links l JOIN entities e ON l.target_id=e.id WHERE l.source_id=? AND l.kind='depends_on'", (target['id'],)):
                predecessor = self.store.entity(dep)
                from .daily_flow import completed_on_or_before
                completed = completed_on_or_before(self, c, predecessor, day)
                if not completed and predecessor['id'] not in {x['target_id'] for x in blocks[:i]}:
                    raise BusinessError('dependency', '前置任务“' + predecessor['title'] + '”尚未完成或安排在前。')
                prior_block = next((x for x in blocks[:i] if x['target_id'] == predecessor['id']), None)
                if not completed and prior_block and prior_block.get('end') and block.get('start') and time_value(prior_block['end']) > time_value(block['start']):
                    raise BusinessError('dependency', '依赖者的开始时间不能早于前置任务的结束。')
        if context['capacity_minutes'] is not None and minutes_total > context['capacity_minutes']:
            raise BusinessError('capacity', '总估时超过生效的容量规则；完成条件不会被缩减。')
        from .planning import validate_scoped_rules
        diagnostics = validate_scoped_rules(self, c, day, blocks, context)
        data = {'date': day, 'mode': mode, 'blocks': blocks, 'source_text': p.get('source_text', ''), 'context_revision': self.store.meta(c, 'revision'), 'soft_estimates': True, 'unknowns': context['unknowns'] + diagnostics['unknowns'], 'rule_diagnostics': diagnostics}
        if p.get('supersedes_id'):
            old = self.store.get(c, p['supersedes_id'])
            if old['type'] != 'plan' or old['data']['date'] != day:
                raise BusinessError('validation', '计划调整必须对应同一天的旧计划。')
            data['supersedes_id'] = old['id']
        draft={'type':'plan','title':p.get('title') or day+' 的计划','status':'planned','data':data}
        return draft if _preview else self._create(c,draft,rid)

    def create_checkin(self, c, p, rid):
        day = date_value(p['date']).isoformat()
        target_ids = p.get('target_ids')
        source_kind = 'explicit_targets' if target_ids is not None else 'plan'
        if target_ids is None:
            plan = c.execute("SELECT data FROM entities WHERE type='plan' AND archived=0 AND json_extract(data,'$.date')=? ORDER BY created_at DESC,id DESC LIMIT 1", (day,)).fetchone()
            target_ids = [b['target_id'] for b in json.loads(plan[0])['blocks']] if plan else []
            if plan is None:
                source_kind = 'explicit_dated_arrangements'
                target_ids = [r[0] for r in c.execute("SELECT id FROM entities WHERE type='task' AND archived=0 AND status NOT IN ('done','cancelled') AND json_extract(data,'$.scheduled_date')=? ORDER BY created_at LIMIT 101", (day,))]
                occurrences, _ = self._events(c, day)
                target_ids += [e['id'] for e in occurrences]
                target_ids = list(dict.fromkeys(target_ids))
        if len(target_ids) > 100:
            raise BusinessError('limit', '一次询问最多 100 个对象。')
        questions = []
        for id in dict.fromkeys(target_ids):
            target = self.store.get(c, id)
            gates = target['data'].get('gates') or [{'id': 'completion', 'label': target['data'].get('completion_gate') or '完成情况'}]
            for gate in gates:
                questions.append({'id': new_id(), 'target_id': id, 'target_version': target['version'], 'gate_id': gate['id'], 'title': target['title'], 'question': gate['label'], 'number': len(questions) + 1})
        if len(questions) > 200:
            raise BusinessError('limit', '完成门超过单次询问上限，请明确分批选择；未截断问题集。')
        return self._create(c, {'type': 'checkin', 'title': day + (' 完成情况' if questions else ' 暂无可复核安排'), 'status': 'active' if questions else 'draft', 'data': {'date': day, 'questions': questions, 'source_kind': source_kind, 'coverage': {'targets': len(set(target_ids)), 'questions': len(questions), 'complete': True}, 'delivery_state': 'not_delivered', 'source_revision': self.store.meta(c, 'revision'), 'no_reply_means': 'unknown'}}, rid)

    def review(self, c, start, end):
        a, b = date_value(start), date_value(end)
        if b < a or (b - a).days > 370:
            raise BusinessError('validation', '回顾日期范围为 0 至 370 天。')
        latest, facts, rows_count = {}, [], 0
        for row in c.execute("SELECT * FROM entities WHERE type='feedback' AND archived=0 AND json_extract(data,'$.business_date') BETWEEN ? AND ? ORDER BY created_at,rowid", (start, end)):
            entity = self.store.entity(row)
            rows_count += 1
            data = entity['data']
            for key, value in data['dimensions'].items():
                latest[(data['target_id'], data['business_date'], key)] = value
            if len(facts) < 200:
                facts.append(entity)
        metrics = {'completed_daily_targets': 0, 'actual_minutes': 0, 'attendance_reported': 0, 'submission_reported': 0, 'mastery_verified': 0}
        for (_, _, dim), value in latest.items():
            if dim == 'completion' and value == 'done':
                metrics['completed_daily_targets'] += 1
            if dim == 'actual_minutes':
                metrics['actual_minutes'] += value
            if dim == 'attendance' and value != 'unknown':
                metrics['attendance_reported'] += 1
            if dim == 'submission' and value != 'unknown':
                metrics['submission_reported'] += 1
            if dim == 'mastery' and value == 'verified':
                metrics['mastery_verified'] += 1
        return {'start': start, 'end': end, 'metrics': metrics, 'facts': facts, 'coverage': {'feedback_records': rows_count, 'facts_returned': len(facts), 'metrics_complete': True}, 'unknowns': ['没有反馈的对象和日期保持未知，不计为未完成或零工时。', '完成、出席、提交和掌握分别统计，不能相互推断。', '实际分钟按同一对象同一天最新明确反馈计入，不把更正重复相加。']}
