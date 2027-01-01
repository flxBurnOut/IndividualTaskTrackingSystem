"""Adjust both plan heads under the existing command transaction and receipt."""
import copy
import hashlib
import json
from zoneinfo import ZoneInfo

from . import daily_flow, reviews
from .core_contracts import date_value, time_value
from .schemas import BusinessError
from .storage import encode


def identity(item):
    return {'id':item['id'],'version':item['version']} if item else None


def blocks(plan):
    return copy.deepcopy(plan['data']['blocks']) if plan else []


def load(items, capacity):
    minutes=sum(b.get('minutes') or 0 for b in items)
    missing=sum(b.get('minutes') is None for b in items)
    return {'count':len(items),'minutes':minutes,'missing':missing,'capacity':capacity,
            'remaining':capacity-minutes if capacity is not None and not missing else None}


def _now(core,c):
    return daily_flow.datetime.now(ZoneInfo(core.store.meta(c,'settings')['timezone']))


def _protected(core,c,day,rows):
    locked=daily_flow._protected_blocks(core,c,day,rows)
    now=_now(core,c)
    for b in rows:
        if day==now.date().isoformat() and b.get('start') and b['start']<=now.strftime('%H:%M'):
            locked[b['target_id']]=b
    return locked


def board(core,c,p):
    from .task_views import task_pool
    day=date_value(p.get('date') or core.today(c)).isoformat()
    review=reviews.query_daily(core,c,{'date':day})
    plan=reviews._latest_plan(core,c,day)
    rows=blocks(plan)
    ctx=core.plan_context(c,day,plan['data']['mode'] if plan else 'no_precise_time')
    locked=_protected(core,c,day,rows)
    index={b['target_id']:i for i,b in enumerate(rows)}
    for item in review['items']:
        ident=item['target_id']
        item['position']=index.get(ident)
        item['movable']=(ident in index and ident not in locked and item.get('target_type')=='task'
                         and not item.get('reported') and not item.get('target_archived'))
    waiting=task_pool(core,c,{'group':'waiting','sort':'due','limit':10,'date':day,'offset':p.get('offset',0)})
    return {'date':day,'plan':review['plan'],'items':review['items'],'timezone':review['timezone'],'workload':review['workload'],
            'continuations':review['continuations'],'load':load(rows,ctx['capacity_minutes']),
            'unknowns':len(ctx['unknowns']), 'waiting':waiting}


def _validate(core,c,day,previous,items,changed):
    """Apply the full writer's rules without publishing even a temporary plan."""
    existing=blocks(previous)
    source=previous['data'] if previous else {}
    mode=source.get('mode','standard' if any(b.get('start') for b in items) else 'no_precise_time')
    if mode=='rest' and items:
        raise BusinessError('rest_plan','目标日期是休息日，未移动任务。')
    payload={'date':day,'mode':mode,'blocks':items,'source_text':source.get('source_text','')}
    if previous:
        payload.update(title=previous['title'],supersedes_id=previous['id'])
    old={b['target_id']:b for b in existing}
    protected=_protected(core,c,day,existing)
    retained=[old.get(b['target_id']) if b['target_id']!=changed else None for b in items]
    historical=[protected.get(b['target_id']) for b in items]
    return core.create_plan(c,payload,None,_retained=retained,_historical_retained=historical,_preview=True)


def _guard(core,c,day,target):
    if day<_now(core,c).date().isoformat() or c.execute("""SELECT 1 FROM entities WHERE type='feedback' AND archived=0
            AND json_extract(data,'$.target_id')=? AND json_extract(data,'$.business_date')=? LIMIT 1""",
            (target['id'],day)).fetchone():
        raise BusinessError('plan_history','这一天已过去或已有该任务的反馈，原计划保持不变。')
    if (target['type']!='task' or target['archived'] or target['status'] in {'cancelled','draft'}
            or daily_flow.completed_on_or_before(core,c,target,day)):
        raise BusinessError('plan_target','只能调整未完成的有效任务。')


def adjust(core,c,p,rid=None):
    source=date_value(p.get('date')).isoformat()
    dest=date_value(p.get('to_date')).isoformat()
    days=list(dict.fromkeys((source,dest)))
    plans={d:reviews._latest_plan(core,c,d) for d in days}
    if not plans[source] or p.get('plan')!=identity(plans[source]):
        raise BusinessError('plan_conflict','原计划已更新，请刷新后核对。')
    target=core._versioned(c,p)
    key=target['id']
    before={d:blocks(plans[d]) for d in days}
    after=copy.deepcopy(before)
    for d in days:
        _guard(core,c,d,target)
    pos=next((i for i,b in enumerate(before[source]) if b['target_id']==key),None)
    if pos is None:
        raise BusinessError('plan_conflict','这项任务不在所选计划内。')
    locked=_protected(core,c,source,before[source])
    if key in locked:
        raise BusinessError('plan_history','已经开始或已反馈的任务不可调整。')
    block=after[source].pop(pos)
    index=p.get('position',pos if source==dest else len(after[dest]))
    if type(index) is not int or not 0<=index<=len(after[dest]):
        raise BusinessError('validation','目标位置已变化，请重新选择。')
    if source==dest and any(b['target_id'] in locked for b in before[source][min(pos,index):max(pos,index)+1]):
        raise BusinessError('plan_history','不能跨过已开始或已反馈的安排。')
    if p.get('minutes') is not None:
        minutes=p['minutes']
        if type(minutes) is not int or not 1<=minutes<=1440:
            raise BusinessError('validation','预计用时应为 1 至 1440 分钟。')
        if block.get('start'):
            end=time_value(block['start'])+minutes
            if end>=1440:
                raise BusinessError('validation','调整后跨日，请在详细安排中拆分。')
            block['end']=f'{end//60:02d}:{end%60:02d}'
        block['minutes']=minutes
    now=_now(core,c)
    if dest==now.date().isoformat() and block.get('start') and block['start']<=now.strftime('%H:%M'):
        raise BusinessError('plan_history','目标时段已开始。')
    after[dest].insert(index,block)
    if before==after:
        raise BusinessError('validation','请先改变日期、顺序或估时。')
    block['target_version']=target['version']
    changes=[]
    drafts=[]
    for day in days:
        draft=_validate(core,c,day,plans[day],after[day],key)
        drafts.append(draft)
        capacity=core.plan_context(c,day,draft['data']['mode'])['capacity_minutes']
        changes.append({'date':day,'previous':identity(plans[day]),'before':load(before[day],capacity),
                        'after':load(draft['data']['blocks'],capacity)})
    result={'task':identity(target),'title':target['title'],'from_position':pos,'to_position':index,
            'due_date':target['data'].get('due_date'),'days':changes}
    token=hashlib.sha256(encode([result,after,core.store.meta(c,'epoch'),core.store.meta(c,'revision')]).encode()).hexdigest()
    if rid is None:
        return {**result,'token':token}
    if p.get('token')!=token:
        raise BusinessError('plan_conflict','计划或相关记录已变化，请重新预览两天的负荷。')
    for info,draft in zip(changes,drafts):
        draft['data']['adjustment']={'from':source,'to':dest,'target_id':key,'request_id':rid,
                                     'source':'adjust_plan'}
        info['current']=identity(core._create(c,draft,rid))
    return result


def undo(core,c,p,rid):
    original=p.get('request_id')
    row=c.execute("""SELECT result FROM all_receipts WHERE request_id=? AND command='adjust_plan'
        AND epoch=?""",(original,core.store.meta(c,'epoch'))).fetchone()
    if not row:
        raise BusinessError('undo_scope','未找到本次计划调整的回执。')
    result=json.loads(row['result'])
    target=core._versioned(c,result['task'])
    key=target['id']
    pending=[]
    for info in result['days']:
        day=info['date']
        _guard(core,c,day,target)
        current=reviews._latest_plan(core,c,day)
        if identity(current)!=info['current']:
            raise BusinessError('undo_conflict','计划已有后续修改，不能覆盖。')
        previous=core.store.get(c,info['previous']['id']) if info['previous'] else None
        if identity(previous)!=info['previous'] or (previous and previous['archived']):
            raise BusinessError('undo_conflict','原计划发生了变化，请重新核对。')
        if key in _protected(core,c,day,blocks(current)+blocks(previous)):
            raise BusinessError('plan_history','调整涉及的时段已开始或已有反馈，不能撤销。')
        if c.execute("""SELECT 1 FROM entities WHERE type='review' AND archived=0
            AND json_extract(data,'$.plan_id')=?""",(current['id'],)).fetchone():
            raise BusinessError('undo_conflict','调整后的计划已有复盘。')
        if previous:
            # A deadline correction may predate this move. Validate the live
            # version already checked above, without editing the historic block.
            restored=blocks(previous)
            for block in restored:
                if block['target_id']==key:block['target_version']=target['version']
            _validate(core,c,day,previous,restored,key)
        pending.append((info,current))
    # Archive our revisions. An absent destination returns to no plan.
    for info,current in pending:
        core._save(c,current,{**current,'archived':True},rid,'undo_plan_adjustment')
        if identity(reviews._latest_plan(core,c,info['date']))!=info['previous']:
            raise BusinessError('undo_conflict','计划历史已变化，撤销已取消。')
    return {'undone':original,'task':result['task'],'dates':[r['date'] for r,_ in pending]}


def history(core,c,day,plan):
    """Follow the active plan chain, never infer old moves from missing items."""
    if not plan:return None
    seen=set()
    rows=[]
    current=core.store.get(c,plan['id'])
    while current['id'] not in seen:
        seen.add(current['id'])
        data=current['data']
        prior=data.get('supersedes_id')
        if not prior:break
        previous=core.store.get(c,prior)
        if previous['type']!='plan' or previous['data'].get('date')!=day:break
        if data.get('adjustment'):
            rows.append((data['adjustment'],previous))
        current=previous
    if not rows:return None
    first=rows[-1][1]
    original={b['target_id'] for b in first['data']['blocks'] if core.store.get(c,b['target_id'])['type']!='event'}
    remaining={b['target_id'] for b in blocks(core.store.get(c,plan['id']))}
    moved={r['target_id'] for r,_ in rows if r['from']==day and r['to']!=day}-remaining
    facts=reviews._completion_feedback(core,c,day,day,{(day,k) for k in original})
    done=sum(f['data']['dimensions']['completion']=='done' for f in facts.values())
    return {'original_plan_id':first['id'],'original_count':len(original),'original_done':done,
            'moved_out':len(moved),'adjustments':len(rows)}
