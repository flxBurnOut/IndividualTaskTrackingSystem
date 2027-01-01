"""Paged current task groups, retaining all completed records and evidence."""
from .schemas import BusinessError
from .storage import encode

ENTITY_COLUMNS=('id','type','title','parent_id','status','archived','data','version','created_at','updated_at')


def rows_sql(where, as_of=None):
    # Compare explicit status changes with completion evidence by audit sequence.
    # Editing a note must not override feedback; explicitly completing/reopening
    # the task must not be hidden by older feedback. No facts are rewritten.
    # Correlate both branches *inside* the union. SQLite can otherwise scan
    # all_changes and inflate every archived record for each candidate task.
    if as_of is not None:
        from .core import date_value
        as_of = date_value(as_of).isoformat()
    dated = " AND json_extract(f.data,'$.business_date')<='"+as_of+"'" if as_of else ""
    return """WITH raw AS (
      SELECT e.*,
        (SELECT f.id FROM entities f WHERE f.type='feedback' AND f.archived=0
         AND json_extract(f.data,'$.target_id')=+e.id AND json_type(f.data,'$.dimensions.completion') IS NOT NULL"""+dated+"""
         ORDER BY json_extract(f.data,'$.business_date') DESC,f.created_at DESC,f.rowid DESC LIMIT 1) AS feedback_id,
        coalesce((SELECT max(ch.seq) FROM (
          SELECT seq,before_value,after_value FROM changes WHERE entity_id=e.id
          UNION ALL
          SELECT seq,history_text(before_value),history_text(after_value)
          FROM archived_changes WHERE entity_id=e.id
        ) ch WHERE json_type(ch.after_value,'$.status') IS NOT NULL
          AND (ch.before_value IS NULL OR json_extract(ch.before_value,'$.status')!=json_extract(ch.after_value,'$.status'))
        ),0) AS status_seq
      FROM entities e WHERE e.type='task' AND e.archived=0 AND """+where+"""),
      task_states AS (SELECT raw.*,
        CASE WHEN feedback_id IS NULL OR status_seq > coalesce((SELECT min(seq) FROM (
          SELECT seq FROM changes WHERE entity_id=feedback_id AND action='create'
          UNION ALL
          SELECT seq FROM archived_changes WHERE entity_id=feedback_id AND action='create'
        )),status_seq)
          THEN CASE status WHEN 'done' THEN 'done' WHEN 'blocked' THEN 'blocked' ELSE NULL END
          ELSE (SELECT json_extract(data,'$.dimensions.completion') FROM entities WHERE id=feedback_id)
        END AS completion_state FROM raw)
      SELECT * FROM task_states"""


def workspace_tasks(core,c,p):
    core.store.get(c,p['id'])
    group=p.get('group','open')
    if group not in {'open','done'}:raise BusinessError('validation','任务分组无效。')
    limit=max(1,min(100,int(p.get('limit',30))));offset=max(0,int(p.get('offset',0)))
    sql=rows_sql('e.parent_id=?')
    counts=c.execute("SELECT count(*) AS total,coalesce(sum(completion_state='done'),0) AS done FROM ("+sql+")",(p['id'],)).fetchone()
    selected="completion_state='done'" if group=='done' else "completion_state IS NULL OR completion_state!='done'"
    total=counts['done'] if group=='done' else counts['total']-counts['done']
    from .presentation import Presenter
    presenter=Presenter(core,c)
    items=[];size=0
    for row in c.execute('SELECT * FROM ('+sql+') WHERE ('+selected+') ORDER BY updated_at DESC,id LIMIT ? OFFSET ?',(p['id'],limit,offset)):
        entity=core.store.entity({k:row[k] for k in ENTITY_COLUMNS});entity['completion_state']=row['completion_state'];entity=presenter.entity(entity)
        cost=len(encode(entity).encode('utf-8'))
        if items and size+cost>512000:break
        items.append(entity);size+=cost
    return {'owner_id':p['id'],'group':group,'items':items,'total':total,
        'counts':{'open':counts['total']-counts['done'],'done':counts['done']},
        'next_offset':offset+len(items) if offset+len(items)<total else None}


def task_pool(core, c, p):
    """Global, paged manual candidates; reading never schedules a task."""
    from .core import date_value
    from .presentation import Presenter, owner_sort_sql
    from .reviews import _latest_plan
    day = date_value(p.get('date') or core.today(c)).isoformat()
    group = p.get('group', 'open')
    if group not in {'open', 'done', 'undated', 'due', 'future', 'unowned', 'all','waiting','planned'}:
        raise BusinessError('validation', '任务分组无效。')
    sort = p.get('sort', 'recent')
    if sort not in {'recent', 'due', 'owner'}:
        raise BusinessError('validation', '任务排列顺序无效。')
    search = str(p.get('search') or '').strip()[:200]
    limit, offset = max(1, min(100, int(p.get('limit', 30)))), max(0, int(p.get('offset', 0)))
    clauses, args = ["e.status NOT IN ('cancelled','draft')"], []
    if not p.get('owner_id') and group not in ('all','done'):
        from .academic_terms import visible
        clauses.append(visible(c,'e.id'))
    if p.get('task_ids') is not None:
        ids = p['task_ids']
        if not isinstance(ids, list) or len(ids) > 100 or any(not isinstance(i, str) or not i for i in ids):
            raise BusinessError('validation', '请选择不超过 100 项任务。')
        clauses.append('e.id IN (' + (','.join('?' for _ in ids) or 'NULL') + ')')
        args.extend(ids)
    if search:
        clauses.append("e.title LIKE ? ESCAPE '\\'")
        args.append('%' + search.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%')
    if p.get('owner_id'):
        core.store.get(c, p['owner_id'])
        clauses.append("e.parent_id IN (WITH RECURSIVE owners(id) AS (SELECT ? UNION SELECT e.id FROM entities e JOIN owners o ON e.parent_id=o.id WHERE e.archived=0) SELECT id FROM owners)")
        args.append(p['owner_id'])
    sql = 'SELECT * FROM (' + rows_sql(' AND '.join(clauses), day) + ') pool'
    open_state = "(completion_state IS NULL OR completion_state!='done')"
    scheduled = "nullif(json_extract(pool.data,'$.scheduled_date'),'')"
    due = "nullif(json_extract(pool.data,'$.due_date'),'')"
    plan = _latest_plan(core, c, day)
    planned = {block['target_id'] for block in plan['data'].get('blocks', [])} if plan else set()
    # The full membership predicate must precede both the count and the page.
    in_plan = 'pool.id IN (SELECT value FROM json_each(?))'
    selected = {
        'planned': in_plan, 'waiting': f'{open_state} AND NOT ({in_plan})',
        'all': '1', 'open': open_state, 'done': "completion_state='done'",
        'undated': f'{open_state} AND {scheduled} IS NULL AND {due} IS NULL',
        'due': f'{open_state} AND {due}<=?',
        'future': f'{open_state} AND {due}>?',
        'unowned': f'{open_state} AND parent_id IS NULL',
    }[group]
    if group in {'waiting','planned'}:
        args.append(encode(sorted(planned)))
    if group in {'due', 'future'}:
        args.append(day)
    filtered = sql + ' WHERE ' + selected
    total = c.execute('SELECT count(*) FROM (' + filtered + ')', args).fetchone()[0]
    date_order = f"min(coalesce({scheduled},'9999-12-31'),coalesce({due},'9999-12-31'))"
    order = {
        'recent': 'pool.created_at DESC,pool.id DESC',
        'due': f"coalesce({due},'9999-12-31'),pool.created_at DESC,pool.id",
        'owner': owner_sort_sql('pool') + ' COLLATE NOCASE,' + date_order + ',pool.created_at,pool.id',
    }[sort]
    presenter, items, size = Presenter(core, c), [], 0
    for row in c.execute(filtered + ' ORDER BY ' + order + ' LIMIT ? OFFSET ?', [*args, limit, offset]):
        entity = presenter.entity(core.store.entity({key: row[key] for key in ENTITY_COLUMNS}))
        entity.update(completion_state=row['completion_state'], in_plan=entity['id'] in planned)
        from .daily_flow import completed_on_or_before
        dependencies = c.execute("SELECT e.* FROM links l JOIN entities e ON e.id=l.target_id WHERE l.source_id=? AND l.kind='depends_on' ORDER BY e.title,e.id LIMIT 101", (entity['id'],)).fetchall()
        entity['dependencies_truncated'] = len(dependencies) > 100
        entity['dependencies'] = [{'id': dep['id'], 'title': dep['title'], 'archived': bool(dep['archived']),
                                   'completed': completed_on_or_before(core, c, core.store.entity(dep), day)} for dep in dependencies[:100]]
        cost = len(encode(entity).encode('utf-8'))
        if items and size + cost > 512000:
            break
        items.append(entity)
        size += cost
    return {'date': day, 'group': group, 'sort': sort, 'search': search, 'items': items, 'total': total,
            'next_offset': offset + len(items) if offset + len(items) < total else None,
            'plan': {'id': plan['id'], 'version': plan['version'], 'mode': plan['data']['mode']} if plan else None}


def summary(core,c,owner_id,exclude_draft=False):
    scope="e.id IN (WITH RECURSIVE scope(id) AS (SELECT ? UNION SELECT child.id FROM entities child JOIN scope ON child.parent_id=scope.id WHERE child.archived=0) SELECT id FROM scope) AND e.status!='cancelled'"
    if exclude_draft:scope+=" AND e.status!='draft'"
    sql=rows_sql(scope)
    row=c.execute("SELECT count(*) AS total,coalesce(sum(completion_state='done'),0) AS done,coalesce(sum(completion_state IN ('incomplete','partial','not_started','blocked')),0) AS incomplete FROM ("+sql+")",(owner_id,)).fetchone()
    return row['total'],row['done'],row['incomplete']


def state(core,c,identifier,as_of=None):
    row=c.execute(rows_sql('e.id=?',as_of),(identifier,)).fetchone()
    return row['completion_state'] if row else None
