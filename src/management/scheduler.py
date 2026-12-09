"""Durable single-worker jobs and occurrence-deduplicated local schedules."""
from __future__ import annotations
import datetime as dt
import json
import logging
import sqlite3
import threading
import time
from zoneinfo import ZoneInfo
from .storage import encode, new_id, now
from . import conversations, conversation_progress


class Background:
    def __init__(self, core, stop):
        self.core, self.stop = core, stop
        self.threads = []
        self._health_lock = threading.Lock()
        self._health = {
            name: {'last_success': None, 'consecutive_failures': 0, 'last_error': None}
            for name in ('worker', 'scheduler')
        }

    def start(self):
        with self.core.store.lock, self.core.store.connect() as c:
            c.execute("BEGIN IMMEDIATE")
            from .session_coordinator import recover_candidates
            recover_candidates(self.core,c)
            from .native_desktop import recover as recover_desktop
            recover_desktop(self.core,c)
            from .session_coordinator import recover_pending_native_candidates
            recover_pending_native_candidates(self.core,c)
            from .context_driver import recover as recover_context
            recover_context(self.core,c)
            from .context_driver import upgrade_queued
            upgrade_queued(self.core,c)
            c.execute("UPDATE io_operations SET status='needs_reconciliation' WHERE status='preparing'")
            c.execute("""UPDATE jobs SET status='failed',generation=generation+1,error=?,updated_at=? WHERE status='running'
                AND coalesce(json_extract(input,'$.desktop_transport'),'')!='native_ipc_v1'""", (encode({'code': 'interrupted', 'message': '服务在执行中断开。未自动重试，请核对已保存的产物后重新发起。'}), now()))
            conversations.reconcile(self.core, c)
            c.commit()
        for function in (self.worker, self.scheduler):
            thread = threading.Thread(target=function, daemon=True)
            self.threads.append(thread)
            thread.start()

    def health(self):
        with self._health_lock:
            return {name: dict(state) for name, state in self._health.items()}

    def _run_loop(self, name, step):
        state = self._health[name]
        while not self.stop.is_set():
            try:
                delay = step()
            except Exception as error:
                logging.getLogger('management').exception('Background %s step failed', name)
                with self._health_lock:
                    state['consecutive_failures'] += 1
                    state['last_error'] = type(error).__name__
                    delay = min(60, 2 ** min(state['consecutive_failures'] - 1, 6))
            else:
                with self._health_lock:
                    state.update(last_success=now(), consecutive_failures=0)
            if delay:
                self.stop.wait(delay)

    def worker(self):
        self._run_loop('worker', self._worker_step)

    def _worker_step(self):
        job = None
        with self.core.store.lock, self.core.store.connect() as c:
            if self.stop.is_set():
                return
            row = c.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY updated_at,created_at LIMIT 1").fetchone()
            if row:
                job = dict(row)
                cancel = threading.Event()
                c.execute('BEGIN IMMEDIATE')
                c.execute("UPDATE jobs SET status='running',updated_at=? WHERE id=?", (now(), job['id']))
                conversations.mark_running(c, job)
                conversation_progress.start(c, job)
                c.commit()
                self.core.cancel_events[job['id']] = cancel
        if job is None:
            if time.monotonic()-getattr(self,'_native_checked',0)>20:
                from .session_coordinator import check_native_turns
                check_native_turns(self.core)
                self._native_checked = time.monotonic()
            from .materials import idle_batch
            idle_batch(self.core)
            return .3
        native_execution = False
        try:
            if cancel.is_set() or self.stop.is_set():
                return
            value = json.loads(job['input'])
            if job['kind'] == 'ai':
                from .ai import generate
                settings = self.core.query('settings')['settings']
                if isinstance(value.get('ai_config'),dict): settings['ai']=value['ai_config']
                settings['_discussion_epoch'] = job['epoch']
                settings['_codex_project_dir'] = str(self.core.root/'Codex事务助手')
                settings['_codex_bridge_dir'] = str(self.core.root/'codex-desktop-bridge')
                progress = conversation_progress.Publisher(self.core, job, cancel, self.stop)
                if (settings['ai'].get('execution_mode') == 'desktop_shared'
                        and not value.get('conversation_id') and not value.get('provider_thread_id')
                        and not value.get('desktop_transport') and not value.get('context_continuation')
                        and value.get('use_codex_session_permissions') is not True
                        and self.core.desktop_gateway.status().get('queue_ready')):
                    # A fresh standalone job has no desktop conversation to deliver
                    # to. Keep its per-turn restrictions in the existing runner.
                    settings['ai'] = {**settings['ai'], 'execution_mode': 'background'}
                    with self.core.store.lock, self.core.store.connect() as c:
                        c.execute("""UPDATE jobs SET input=json_set(input,'$.ai_config',json(?))
                            WHERE id=? AND epoch=? AND generation=? AND status='running'""",
                            (encode(settings['ai']), job['id'], job['epoch'], job['generation']))
                if settings.get('ai', {}).get('execution_mode') == 'desktop_shared':
                    native_execution = True
                    from .native_desktop import generate as generate_desktop
                    result = generate_desktop(self.core, job, value, settings, cancel, self.stop, progress)
                else:
                    result = generate(value, settings, cancel, progress)
                if result.get('context_continuation'):
                    with self.core.store.lock,self.core.store.connect() as c:
                        c.execute('BEGIN IMMEDIATE')
                        from .context_driver import requeue
                        current=self.core._job(c,job['id'])
                        if current['status']=='running' and current['generation']==job['generation'] and not cancel.is_set():
                            requeue(self.core,c,current,provider=result.get('provider'))
                        c.commit()
                    return
                status = 'completed' if value.get('conversation_id') and not result.get('actions') else 'awaiting_review'
            else:
                self.core.resources.create_workspace(job['id'])
                if value['kind'] in {'docx', 'pdf', 'pdf_notebook'}:
                    from .document_worker import produce
                    frozen = produce(self.core.resources, job['id'], value, cancel)
                else:
                    self.core.resources.generate_artifact(job['id'], value['relative_path'], value['kind'], value['content'])
                    if cancel.is_set():
                        return
                    frozen = self.core.resources.freeze_artifact(job['id'], value['relative_path'], kind=value['kind'], source_versions=value.get('source_versions', []))
                result, status = {'metadata': frozen}, 'completed'
            with self.core.store.lock, self.core.store.connect() as c:
                c.execute('BEGIN IMMEDIATE')
                current = self.core._job(c, job['id'])
                if current['generation'] != job['generation'] or current['status'] != 'running' or current['epoch'] != self.core.store.meta(c, 'epoch') or cancel.is_set() or self.stop.is_set():
                    c.rollback()
                    return
                if job['kind'] == 'artifact':
                    entity = self.core._create(c, {'type': 'artifact', 'title': value.get('title') or value['relative_path'], 'status': 'draft', 'data': {**result['metadata'], 'job_id': job['id'], 'original_name': value['relative_path'].split('/')[-1], 'generated_at': now(), 'adopted_at': None, 'externally_submitted': False}}, 'job:' + job['id'])
                    if value.get('owner_id'):
                        self.core._dispatch(c, 'link', {'source_id': value['owner_id'], 'target_id': entity['id'], 'kind': 'contributes'}, 'job:' + job['id'])
                    result['entity'] = entity
                    self.core.store.set_meta(c, 'revision', self.core.store.meta(c, 'revision') + 1)
                if job['kind']=='ai' and not result.get('_candidate_validated'):
                    if value.get('context_operation_id'):
                        from .context_service import _operation,validate
                        result,proof=validate(self.core,c,_operation(self.core,c,value['context_operation_id']),result)
                        result.update(_candidate_validated=True,context_validation=proof)
                        c.execute("UPDATE context_operations SET phase='ready' WHERE id=?",(value['context_operation_id'],))
                    elif value.get('plan_requested'):
                        from .plan_assistance import normalize
                        result=normalize(self.core,c,current,result)
                c.execute('UPDATE jobs SET status=?,result=?,updated_at=? WHERE id=?', (status, encode(result), now(), job['id']))
                if job['kind'] == 'ai':
                    conversations.complete_job(self.core, c, job, result)
                conversation_progress.finish(c, job['id'])
                c.commit()
        except Exception as error:
            from .native_desktop import ServiceDetached
            if isinstance(error, ServiceDetached) or (native_execution and self.stop.is_set()):
                # The desktop owns its turn. Retain the same running job for
                # startup reconciliation; closing a service is not cancellation.
                return
            with self.core.store.lock, self.core.store.connect() as c:
                c.execute('BEGIN IMMEDIATE')
                failure = {'code': getattr(error, 'code', 'executor_error'), 'message': getattr(error, 'message', str(error))[:1000]}
                # Persist bounded protocol metadata, never raw stderr/prompts or credentials.
                detail = getattr(error, 'details', {})
                if isinstance(detail, dict):
                    safe = {k: detail[k] for k in ('stage', 'elapsed_seconds', 'timeout_seconds', 'request_method', 'last_event', 'protocol_code', 'reason')
                            if k in detail and isinstance(detail[k], (str, int, float)) and len(str(detail[k])) <= 100}
                    if safe: failure['details'] = safe
                from .session_coordinator import get_candidate,complete_candidate,settle
                candidate=get_candidate(c,job['id'])
                current=self.core._job(c,job['id'])
                if candidate and current['status']=='running' and current['generation']==job['generation'] and current['epoch']==self.core.store.meta(c,'epoch') and not cancel.is_set():
                    if json.loads(current['input']).get('desktop_transport')=='native_ipc_v1':
                        # A saved candidate is not proof that the desktop's
                        # actual turn ended. Hand only this failed worker's
                        # wait to the read-only observer; never queue a send.
                        c.execute('UPDATE conversation_operations SET pending_terminal=1 WHERE job_id=?', (job['id'],))
                        c.execute('UPDATE jobs SET error=?,updated_at=? WHERE id=?', (encode(failure),now(),job['id']))
                    else:
                        complete_candidate(self.core,c,current,candidate)
                    c.commit()
                    return
                if not cancel.is_set() and current['status']=='running' and current['generation']==job['generation']:
                    from .context_driver import requeue
                    if requeue(self.core,c,current,error=failure):
                        c.commit()
                        return 5
                if failure['code']=='AI_REQUEST_REJECTED':
                    settle(c,job['id'],'rejected',failure)
                changed = c.execute("UPDATE jobs SET status='failed',error=?,updated_at=? WHERE id=? AND status='running' AND generation=? AND epoch=?",
                    (encode(failure), now(), job['id'], job['generation'], self.core.store.meta(c, 'epoch'))).rowcount
                if changed:
                    conversations.update_job(self.core, c, job, 'failed', failure)
                    conversation_progress.finish(c, job['id'])
                c.commit()
        finally:
            self.core.cancel_events.pop(job['id'], None)

    def scheduler(self):
        self._run_loop('scheduler', self._schedule_step)

    def _schedule_step(self):
        recurring_error = self.tick()
        if time.monotonic() - getattr(self, '_context_pruned', 0) > 3600:
            from .context_driver import prune_caches
            prune_caches(self.core)
            self._context_pruned = time.monotonic()
        if recurring_error is not None:
            raise recurring_error
        return 15

    def tick(self, instant=None):
        instant = instant or dt.datetime.now(dt.timezone.utc)
        from .recurring import tick as recurring_tick
        recurring_error = None
        try:
            recurring_result = recurring_tick(self.core, instant, after_id=getattr(self, '_recurring_cursor', None))
            self._recurring_cursor = recurring_result['next_after_id']
        except Exception as error:
            recurring_error = error
            logging.getLogger('management').exception('Recurring preparation tick failed; continuing review schedules')
        with self.core.store.lock, self.core.store.connect() as c:
            settings = self.core.store.meta(c, 'settings')
            from .academic_terms import visible
            schedules = c.execute("""SELECT * FROM entities WHERE type='schedule' AND archived=0
                AND status NOT IN ('cancelled','draft') AND """ + visible(c, 'id')).fetchall()
            for row in schedules:
                schedule = self.core.store.entity(row)
                rule = schedule['data']
                if not rule.get('enabled'):
                    continue
                local = instant.astimezone(ZoneInfo(rule.get('timezone') or settings['timezone']))
                self._check_rule(c, schedule, local)
        return recurring_error

    def _check_rule(self, c, schedule, local):
        identifier = schedule['id']
        rule = schedule['data']
        zone = str(local.tzinfo)
        stamp = local.isoformat(timespec='minutes')
        previous = c.execute("""SELECT checked_at FROM schedule_checks
            WHERE schedule_id=? AND rule_version=? AND timezone=?""",
            (identifier, schedule['version'], zone)).fetchone()
        if previous and previous[0] == stamp:
            return
        # Start newly enabled, edited or legacy rules today. Only a persisted
        # observation of this rule can establish an earlier missed window.
        first = dt.datetime.fromisoformat(previous[0]).date() if previous else local.date()
        last = local.date()
        if local.strftime('%H:%M') < rule['time']:
            last -= dt.timedelta(days=1)
        days = []
        if first <= last:
            done = {r[0] for r in c.execute("""SELECT substr(occurrence,1,10) FROM schedule_runs
                WHERE schedule_id=? AND occurrence>=? AND substr(occurrence,1,10)<=?""",
                (identifier, first.isoformat(), last.isoformat()))}
            step = 1
            if rule['frequency'] == 'weekly':
                first += dt.timedelta(days=(rule['weekday'] - first.weekday()) % 7)
                step = 7
            for offset in range(0, (last - first).days + 1, step):
                day = (first + dt.timedelta(days=offset)).isoformat()
                if day not in done:
                    days.append(day)
        if days:
            self._deliver(c, schedule, local, days)
        # Run keys commit with delivery. A crash before this checkpoint can
        # rescan the dates but cannot publish the same notification again.
        c.execute("""INSERT INTO schedule_checks VALUES (?,?,?,?)
            ON CONFLICT(schedule_id) DO UPDATE SET rule_version=excluded.rule_version,
            timezone=excluded.timezone,checked_at=excluded.checked_at""",
            (identifier, schedule['version'], zone, stamp))

    def _deliver(self, c, schedule, local, days):
        rule = schedule['data']
        today = local.date().isoformat()
        occurrences = {day: f"{day}T{rule['time']}[{local.tzinfo}]" for day in days}
        identifier = schedule['id']
        rid = 'schedule:' + identifier + ':' + occurrences[days[-1]]
        failed_job = None
        c.execute('BEGIN IMMEDIATE')
        try:
            pending = self._pending_reviews(c, rule['workflow'], days, today)
            if pending:
                day = pending[-1]
                text = self._reminder_text(c, rule, day, today)
                if text:
                    missed = [date for date in pending if date < today]
                    if missed:
                        dates = '、'.join(missed) if len(missed) <= 7 else f'{missed[0]} 至 {missed[-1]} 共 {len(missed)} 次'
                        text = f'错过的提醒（{dates}）已合并。' + text
                    mode = {'checkin': 'daily', 'weekly_review': 'weekly'}.get(rule['workflow'])
                    self.core._create(c, {'type': 'notification', 'title': schedule['title'], 'data': {
                        'content': text, 'business_date': day, 'seen': False, 'schedule_id': identifier,
                        'occurrence': occurrences[day], 'target_id': None, 'review_mode': mode}}, rid)
        except sqlite3.OperationalError:
            c.rollback()
            raise
        except Exception as error:
            c.rollback()
            # Persist one visible failed run rather than retrying a broken rule every tick.
            c.execute('BEGIN IMMEDIATE')
            failed_job = new_id()
            stamp = now()
            day = days[-1]
            message = getattr(error, 'message', str(error))[:1000]
            details = {'schedule_id': identifier, 'occurrence': occurrences[day], 'title': schedule['title']}
            failure = {'code': getattr(error, 'code', 'schedule_error'), 'message': message}
            c.execute('INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                      (failed_job, 'schedule', 'failed', encode(details), None, encode(failure),
                       self.core.store.meta(c, 'epoch'), self.core.store.meta(c, 'revision'), 1, stamp, stamp))
            self.core._create(c, {'type': 'notification', 'title': schedule['title'] + '未完成', 'data': {
                'content': message + '。请核对配置后手动处理本次事项。', 'business_date': day,
                'seen': False, 'schedule_id': identifier, 'occurrence': occurrences[day], 'job_id': failed_job}}, rid)
        c.executemany('INSERT INTO schedule_runs VALUES (?,?,?,?)',
                      [(identifier, occurrence, failed_job, now()) for occurrence in occurrences.values()])
        self.core.store.set_meta(c, 'revision', self.core.store.meta(c, 'revision') + 1)
        c.commit()

    def _pending_reviews(self, c, workflow, days, today):
        if days[0] == today or workflow == 'warnings':
            return days
        from . import academic_terms, reviews
        hidden = {row[0] for row in c.execute(academic_terms.HIDDEN)}
        pending = []
        for day in days:
            if day == today:
                pending.append(day)
                continue
            start = dt.date.fromisoformat(day)
            if workflow == 'weekly_review':
                start -= dt.timedelta(days=6)
            if c.execute("""SELECT 1 FROM entities WHERE type='review' AND archived=0
                AND json_extract(data,'$.start')=? AND json_extract(data,'$.end')=?""",
                (start.isoformat(), day)).fetchone():
                continue
            if workflow == 'checkin':
                daily = reviews.query_daily(self.core, c, {'date': day})
                if daily['review_id'] or daily['items'] and not any(
                        i['target_id'] not in hidden and not i.get('target_archived') and not i.get('reported')
                        for i in daily['items']):
                    continue
            pending.append(day)
        return pending

    def _reminder_text(self, c, rule, day, today):
        if rule['workflow'] == 'checkin':
            from .reviews import query_daily
            if day != today:
                return '请在每日复盘中核对相应日期的计划和实际情况。'
            daily = query_daily(self.core, c, {'date': day})
            if daily['needs_codex']:
                return '今天没有明确的每日计划。仍可到复盘页选择“记录实际情况”，为任务或日程填写反馈，也可以写下文字小结。'
            if daily['summary']['total'] == 0:
                return '今天的计划没有待确认事项。'
            if daily.get('has_fixed_schedule'):
                return '到每日复盘时间了，请按当天计划和固定安排逐项记录；课程出勤与补课分别确认。'
            return '到每日复盘时间了，按今日计划逐项选择完成或未完成后确认。'
        if rule['workflow'] == 'weekly_review':
            return '到每周回顾时间了。请在复盘中的每周回顾查看计划与反馈汇总；缺少计划的日期仍可选择“记录实际情况”或写下文字小结。'
        risks = warning_scan(self.core, c, today)
        if not risks:
            return '已检查，当前没有符合已配置规则的新风险。' if rule.get('notify_unchanged') else None
        text = '\n'.join(r['title'] + '：' + r['reason'] for r in risks[:50])
        if len(risks) > 50:
            text += '\n另有 %d 项，请打开完整风险列表。' % (len(risks) - 50)
        return text


# Both GUI queries and scheduled scans share the same scoped implementation.
from .planning import warning_scan
