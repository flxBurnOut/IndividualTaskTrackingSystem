"""Read-only task diffs and version-bound decisions over existing Agent proposals."""
import json
from .context_service import digest, size
from .schemas import BusinessError

FIELDS={'title':'名称','status':'状态','due_date':'截止日期','due_time':'截止时间',
        'scheduled_date':'任务日期','estimated_minutes':'预计分钟','completion_gate':'完成条件',
        'priority':'优先级','source_text':'来源原文','notes':'说明'}


def cards(core,c):
    """Only three summaries on the home page. The job list keeps every candidate."""
    result=[]
    rows=c.execute("""SELECT id,substr(json_extract(result,'$.summary'),1,100),
            (SELECT json_group_array(json_extract(a.value,'$.payload.id'))
             FROM json_each(jobs.result,'$.actions') a WHERE json_extract(a.value,'$.command')='update')
            FROM jobs WHERE status='awaiting_review' AND epoch=? ORDER BY updated_at DESC,id LIMIT 3""",
            (core.store.meta(c,'epoch'),))
    for identifier,summary,targets in rows:
        ids=[k for k in json.loads(targets) if isinstance(k,str)]
        result.append({'id':identifier,'summary':summary or '助手建议待核对',
                       'target_ids':ids})
    return result


def _plans(c,target):
    rows=c.execute("""WITH ordered AS (
        SELECT id,data,row_number() OVER (PARTITION BY json_extract(data,'$.date')
              ORDER BY created_at DESC,rowid DESC) AS n FROM entities
        WHERE type='plan' AND archived=0 AND status NOT IN ('cancelled','draft'))
        SELECT id,json_extract(data,'$.date') FROM ordered WHERE n=1 AND EXISTS(
          SELECT 1 FROM json_each(data,'$.blocks') WHERE json_extract(value,'$.target_id')=?)
        ORDER BY json_extract(data,'$.date')""",(target,))
    return [{'plan_id':r[0],'date':r[1]} for r in rows]


def _diff(core,c,action):
    if action.get('command')!='update':
        return None
    p=action.get('payload') or {}
    patch=p.get('patch') or {}
    if set(patch)-{'title','status','data'} or not isinstance(patch.get('data',{}),dict):
        return None
    target=core.store.get(c,p['id'])
    if target['type'] not in {'task','milestone','assessment'}:
        return None
    changes=[]
    for location,fields in [('record',{k:v for k,v in patch.items() if k!='data'}),('data',patch.get('data',{}))]:
        current=target if location=='record' else target['data']
        for key,proposed in fields.items():
            if key not in FIELDS or (key in {'title','status'})!=(location=='record'):
                return None
            changes.append({'field':key,'label':FIELDS[key],'current':current.get(key),'proposed':proposed})
    if not changes:return None
    return {'id':target['id'],'title':target['title'],'current_version':target['version'],
            'expected_version':p.get('version'),'archived':target['archived'],'changes':changes,
            'reason':action.get('reason',''),'plans':_plans(c,target['id'])}


def preview(core,c,identifier):
    from . import context_candidates, conversations
    job=core._job(c,identifier)
    if job['status']!='awaiting_review' or job['epoch']!=core.store.meta(c,'epoch'):
        raise BusinessError('job_state','这份建议已处理或失效，请刷新。')
    candidate=json.loads(job['result'])
    value=json.loads(job['input'])
    sources=[]
    for key in [*value.get('source_ids',[]),*candidate.get('sources',[])]:
        row=c.execute('SELECT title FROM entities WHERE id=?',(key,)).fetchone() if isinstance(key,str) else None
        label=row[0] if row else key
        if label not in sources:sources.append(label)
    result={'id':identifier,'summary':candidate.get('summary',''),'sources':sources,
            'unknowns':candidate.get('unknowns',[]),'items':[],'conflict':'','complete':False}
    actions=candidate.get('actions') or []
    operation=value.get('context_operation_id')
    if candidate.get('action_manifest'):
        if not operation or context_candidates.manifest(c,operation)!=candidate['action_manifest']:
            raise BusinessError('candidate_conflict','候选清单已经变化，不能采用旧内容。')
        if candidate['action_manifest']['total']<=30:
            actions=list(context_candidates.iter_actions(c,operation))
        else:
            actions=[]
    try:
        conversations.validate_current_proposal(core,c,job)
    except BusinessError as exc:
        result['conflict']=exc.message
    if not operation and job['snapshot_revision']!=core.store.meta(c,'revision'):
        result['conflict']='业务记录已更新，需要重新生成建议。'
    for action in actions:
        try:
            item=_diff(core,c,action)
        except BusinessError:
            result['conflict']='相关事项已不可用，请核对原讨论。'
            break
        if not item:break
        if item['expected_version']!=item['current_version'] or item['archived']:
            result['conflict']='记录已更新或归档。下方为最新值和原建议，不能直接覆盖。'
        result['items'].append(item)
    ids={item['id'] for item in result['items']}
    result['complete']=bool(actions) and len(ids)==len(actions) and len(actions)<=30
    if size(result)>64000 or not result['complete']:
        # A partial card must never confirm a hidden tail of actions.
        return {'id':identifier,'summary':str(result['summary'])[:500],'complete':False,'items':[],
                'conflict':result['conflict'],'message':'请在助手处理记录或原讨论核对完整候选。'}
    result['token']=digest([job['generation'],job['epoch'],job['result'],result])
    return result


def decide(core,c,p,rid):
    decision=p.get('decision')
    if decision not in ('apply','keep'):
        raise BusinessError('validation','请选择确认变更或保留原值。')
    current=preview(core,c,p['id'])
    if not current['complete'] or current['token']!=p.get('token'):
        raise BusinessError('candidate_conflict','核对内容已变化，请刷新比较。')
    if decision=='apply' and current['conflict']:
        raise BusinessError('stale_proposal',current['conflict'])
    # Both paths enforce the same candidate identity; the full proposal writer
    # rechecks scope, sources, coverage, constraints and versions before commit.
    command='apply_proposal' if decision=='apply' else 'cancel_job'
    result=core._dispatch(c,command,{'id':p['id']},rid)
    return {**result,'decision':decision,'reviewed':len(current['items'])}
