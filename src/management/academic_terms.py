"""Academic periods, enrolments and reversible course closure."""
import datetime as dt
import json

from .schemas import BusinessError
from .storage import Store, encode, new_id, now


def initialize(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS academic_terms(
        id TEXT PRIMARY KEY, title TEXT NOT NULL UNIQUE COLLATE NOCASE, start TEXT, end TEXT);
    CREATE TABLE IF NOT EXISTS academic_members(
        entity_id TEXT PRIMARY KEY REFERENCES entities(id), term_id TEXT NOT NULL REFERENCES academic_terms(id));
    CREATE INDEX IF NOT EXISTS academic_members_by_term ON academic_members(term_id);
    CREATE TABLE IF NOT EXISTS academic_switches(
        id TEXT PRIMARY KEY, prior TEXT, target TEXT, changed TEXT NOT NULL, undone INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS academic_closures(
        course_id TEXT PRIMARY KEY REFERENCES entities(id), switch_id TEXT NOT NULL REFERENCES academic_switches(id));
    CREATE TABLE IF NOT EXISTS academic_followups(
        entity_id TEXT PRIMARY KEY REFERENCES entities(id), switch_id TEXT NOT NULL REFERENCES academic_switches(id));
    CREATE TABLE IF NOT EXISTS academic_cleanup(
        entity_id TEXT PRIMARY KEY REFERENCES entities(id), marked_at TEXT NOT NULL);
    """)
    if Store.meta(c, 'academic_initialized'):
        return
    groups = {}
    for row in c.execute("SELECT id,data FROM entities WHERE type='course' AND archived=0"):
        data = json.loads(row[1])
        title = str(data.get('term') or '').strip()
        if title:
            groups.setdefault(title.casefold(), []).append((row[0], title, data.get('semester_start'), data.get('semester_end')))
    for group in groups.values():
        dates = {(a,b) for _,_,a,b in group if a and b}
        start, end = dates.pop() if len(dates) == 1 else (None,None)
        term_id = new_id()
        c.execute('INSERT INTO academic_terms VALUES (?,?,?,?)', (term_id,group[0][1],start,end))
        c.executemany('INSERT INTO academic_members VALUES (?,?)', [(row[0],term_id) for row in group])
    for identifier, data in c.execute("SELECT id,data FROM entities WHERE type='timetable' AND archived=0"):
        data = json.loads(data)
        matches = c.execute('SELECT id FROM academic_terms WHERE start=? AND end=?',
                            (data.get('semester_start'),data.get('semester_end'))).fetchall()
        if len(matches) == 1:
            c.execute('INSERT INTO academic_members VALUES (?,?)', (identifier,matches[0][0]))
    if len(groups) == 1:
        Store.set_meta(c, 'current_academic_term', term_id)
    Store.set_meta(c, 'academic_initialized', True)


def term(c, identifier):
    row = c.execute('SELECT * FROM academic_terms WHERE id=?', (identifier,)).fetchone()
    if row is None:
        raise BusinessError('academic_term', '所选学期不存在，请刷新学期列表。')
    return dict(row)


def member(c, identifier):
    row = c.execute('SELECT term_id FROM academic_members WHERE entity_id=?', (identifier,)).fetchone()
    return row[0] if row else None


def describe(c, identifier):
    row = c.execute('SELECT t.id,t.title FROM academic_terms t JOIN academic_members m ON m.term_id=t.id WHERE m.entity_id=?',(identifier,)).fetchone()
    if row is None:
        return {}
    return {'academic_term_id':row[0],'academic_term_title':row[1],
            'course_closed':bool(c.execute('SELECT 1 FROM academic_closures WHERE course_id=?',(identifier,)).fetchone())}


def course_fields(entity, period):
    if entity['type']!='course' or period is None:
        return entity
    data = dict(entity['data'],term=period['title'])
    for key, value in (('semester_start',period['start']),('semester_end',period['end'])):
        if value:data[key]=value
    return {**entity,'data':data}


def terms(c):
    items = [dict(r) for r in c.execute('SELECT * FROM academic_terms ORDER BY coalesce(start,\'\'),title,id')]
    last = c.execute('SELECT id FROM academic_switches WHERE undone=0 ORDER BY rowid DESC LIMIT 1').fetchone()
    return {'items':items, 'current_id':Store.meta(c,'current_academic_term'), 'last_switch_id':last[0] if last else None}


def resolve_new(c, data, requested, explicit=False):
    if explicit:
        return term(c, requested)['id'] if requested else None
    label = str(data.get('term') or '').strip()
    if label:
        match = c.execute('SELECT id FROM academic_terms WHERE title=? COLLATE NOCASE', (label,)).fetchone()
        return match[0] if match else None
    if data.get('semester_start') and data.get('semester_end'):
        matches = c.execute('SELECT id FROM academic_terms WHERE start=? AND end=?',
                            (data['semester_start'],data['semester_end'])).fetchall()
        if len(matches) == 1:
            return matches[0][0]
        if matches or c.execute('SELECT 1 FROM academic_terms WHERE start IS NOT NULL LIMIT 1').fetchone():
            return None
    return Store.meta(c, 'current_academic_term')


def assign(c, identifier, term_id):
    if c.execute('SELECT 1 FROM academic_closures WHERE course_id=?', (identifier,)).fetchone():
        if member(c, identifier) != term_id:
            raise BusinessError('course_closed','请先撤销结课，再调整所属学期。')
    if term_id:
        term(c,term_id)
        c.execute('INSERT INTO academic_members VALUES (?,?) ON CONFLICT(entity_id) DO UPDATE SET term_id=excluded.term_id', (identifier,term_id))
    else:
        c.execute('DELETE FROM academic_members WHERE entity_id=?',(identifier,))


def scope_filter(c, scope=None, alias='entities', active_courses=False):
    """Restrict academic objects only. All other types keep their original scope."""
    scope = scope or 'current'
    column = alias+'.id'
    if scope == 'all':
        return '1', []
    if scope == 'unassigned':
        rule, args = column+' NOT IN (SELECT entity_id FROM academic_members)', []
    elif scope == 'other_open':
        rule = (alias+".type='course' AND "+column+" IN (SELECT entity_id FROM academic_members WHERE term_id IS NOT ?) "
                "AND "+column+" NOT IN (SELECT course_id FROM academic_closures)")
        args = [Store.meta(c, 'current_academic_term')]
    elif scope == 'history':
        rule, args = column+' IN (SELECT course_id FROM academic_closures UNION SELECT am.entity_id FROM academic_members am JOIN entities t ON t.id=am.entity_id WHERE t.type=\'timetable\' AND am.term_id IN (SELECT term_id FROM academic_members WHERE entity_id IN (SELECT course_id FROM academic_closures)))', []
    else:
        identifier = Store.meta(c,'current_academic_term') if scope == 'current' else term(c,scope)['id']
        if identifier is None:
            return column+' NOT IN (SELECT course_id FROM academic_closures)', []
        rule, args = column+' IN (SELECT entity_id FROM academic_members WHERE term_id=?)', [identifier]
        if scope == 'current' or active_courses:
            rule += ' AND '+column+' NOT IN (SELECT course_id FROM academic_closures)'
    return '('+alias+".type NOT IN ('course','timetable') OR ("+rule+'))', args


def asset_filter(c, selected):
    if selected=='all' or not c.execute('SELECT 1 FROM academic_terms LIMIT 1').fetchone():
        return '', []
    course_sql, args=scope_filter(c,selected,'e')
    if course_sql=='1':return '', []
    cte="""WITH RECURSIVE course_tree(id,selected) AS (
        SELECT e.id,CASE WHEN """+course_sql+""" THEN 1 ELSE 0 END FROM entities e WHERE e.type='course'
        UNION SELECT e.id,t.selected FROM entities e JOIN course_tree t ON e.parent_id=t.id
        UNION SELECT e.id,t.selected FROM course_tree t CROSS JOIN entities e ON e.type='event' AND json_extract(e.data,'$.owner_id')=+t.id
    ), attached(asset,selected) AS (
        SELECT a.id,t.selected FROM entities a JOIN course_tree t ON json_extract(a.data,'$.source_owner_id')=t.id OR a.parent_id=t.id WHERE a.type='asset'
        UNION SELECT l.target_id,t.selected FROM links l JOIN course_tree t ON l.source_id=t.id
        UNION SELECT l.source_id,t.selected FROM links l JOIN course_tree t ON l.target_id=t.id
    ) SELECT asset FROM attached GROUP BY asset HAVING max(selected)=0"""
    return ' AND e.id NOT IN ('+cte+')',args


# Explicitly retained items (including entire subprojects) break the recursion.
HIDDEN = """WITH RECURSIVE hidden(id) AS (
    SELECT course_id FROM academic_closures
    UNION SELECT e.id FROM entities e JOIN hidden h ON e.parent_id=h.id
          WHERE NOT EXISTS(SELECT 1 FROM academic_followups k WHERE k.entity_id=e.id)
    UNION SELECT e.id FROM hidden h CROSS JOIN entities e ON e.type='event' AND json_extract(e.data,'$.owner_id')=+h.id
          WHERE NOT EXISTS(SELECT 1 FROM academic_followups k WHERE k.entity_id=e.id)
    ) SELECT id FROM hidden"""


def visible(c, column):
    return column+' NOT IN ('+HIDDEN+')' if c.execute('SELECT 1 FROM academic_closures LIMIT 1').fetchone() else '1'


TREE = """WITH RECURSIVE owned(id,course_id) AS (
    SELECT value,value FROM json_each(?)
    UNION SELECT e.id,o.course_id FROM entities e JOIN owned o ON e.parent_id=o.id WHERE e.archived=0
    UNION SELECT e.id,o.course_id FROM owned o CROSS JOIN entities e ON e.type='event' AND json_extract(e.data,'$.owner_id')=+o.id WHERE e.archived=0
) """
ACTIONABLE = "e.type IN ('task','assessment','milestone','event','project') AND e.status NOT IN ('cancelled','done')"


def selection(c,p):
    before = p.get('from_term_id')
    if before:
        term(c,before)
    options = [dict(r) for r in c.execute("""SELECT e.id,e.title,e.status FROM entities e
        JOIN academic_members am ON am.entity_id=e.id WHERE am.term_id=? AND e.type='course'
        AND e.archived=0 AND e.id NOT IN (SELECT course_id FROM academic_closures) ORDER BY e.title,e.id""",(before,))]
    ids = p.get('course_ids', [r['id'] for r in options])
    if not isinstance(ids,list) or any(not isinstance(i,str) for i in ids) or len(set(ids))!=len(ids) or set(ids)-{r['id'] for r in options}:
        raise BusinessError('course_selection','结课清单已变化，请重新预览。')
    return options, ids


def preview(c,p):
    options, ids = selection(c,p)
    source = (encode(ids),)
    limit, offset = p.get('limit',100), p.get('offset',0)
    if type(limit)!=int or not 1<=limit<=500 or type(offset)!=int or offset<0:
        raise BusinessError('validation','学期预览的分页范围无效。')
    actionable = ' FROM entities e JOIN owned o ON o.id=e.id WHERE '+ACTIONABLE
    total = c.execute(TREE+'SELECT count(DISTINCT e.id)'+actionable,source).fetchone()[0]
    items = [dict(r) for r in c.execute(TREE+'SELECT e.id,e.title,e.type,min(o.course_id) AS course_id'+actionable+
                                        ' GROUP BY e.id ORDER BY course_id,e.type,e.title,e.id LIMIT ? OFFSET ?',(*source,limit,offset))]
    assets = TREE+""" , assets(id) AS (
        SELECT e.id FROM entities e WHERE e.type='asset' AND (e.parent_id IN (SELECT id FROM owned)
            OR json_extract(e.data,'$.source_owner_id') IN (SELECT id FROM owned))
        UNION SELECT l.target_id FROM links l JOIN entities e ON e.id=l.target_id AND e.type='asset' WHERE l.source_id IN (SELECT id FROM owned)
        UNION SELECT l.source_id FROM links l JOIN entities e ON e.id=l.source_id AND e.type='asset' WHERE l.target_id IN (SELECT id FROM owned))
        SELECT count(*),count(CASE WHEN EXISTS(SELECT 1 FROM links l WHERE (l.target_id=assets.id AND l.source_id NOT IN (SELECT id FROM owned))
            OR (l.source_id=assets.id AND l.target_id NOT IN (SELECT id FROM owned))) THEN 1 END) FROM assets"""
    asset_count, shared = c.execute(assets,source).fetchone()
    unknown = c.execute("SELECT count(*) FROM entities WHERE type IN ('course','timetable') AND archived=0 AND id NOT IN (SELECT entity_id FROM academic_members)").fetchone()[0]
    return {'courses':options,'course_ids':ids,'items':items,'total':total,'asset_count':asset_count,'shared_asset_count':shared,
            'unassigned_count':unknown,'next_offset':offset+len(items) if offset+len(items)<total else None}


def _save_period(core, c, p, rid, previous=None):
    values = {**(previous or {}), **p}
    title = values.get('title')
    if not isinstance(title, str) or not title.strip() or len(title) > 120:
        raise BusinessError('validation', '请输入学期名称（最多 120 字）。')
    title = title.strip()
    start, end = values.get('start') or None, values.get('end') or None
    if start or end:
        try:
            first, last = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
        except (ValueError, TypeError):
            raise BusinessError('validation', '请用 YYYY-MM-DD 填写起止日期，或都留空。') from None
        if last < first:
            raise BusinessError('validation', '学期结束日期不能早于开始日期。')
        start, end = first.isoformat(), last.isoformat()
    identifier = previous['id'] if previous else new_id()
    if c.execute('SELECT 1 FROM academic_terms WHERE title=? AND id<>?', (title, identifier)).fetchone():
        raise BusinessError('academic_duplicate', '该学期名称已存在。')
    if not previous:
        c.execute('INSERT INTO academic_terms VALUES (?,?,?,?)', (identifier, title, start, end))
    else:
        c.execute('UPDATE academic_terms SET title=?,start=?,end=? WHERE id=?', (title, start, end, identifier))
        period = term(c, identifier)
        # Courses carry a copy for older readers. Timetables own their event range.
        for row in c.execute("""SELECT e.* FROM entities e JOIN academic_members m ON m.entity_id=e.id
                                WHERE m.term_id=? AND e.type='course'""", (identifier,)).fetchall():
            old = core.store.entity(row)
            updated = course_fields(old, period)
            for field, key in (('semester_start','start'), ('semester_end','end')):
                if not period[key] and previous[key] and old['data'].get(field) == previous[key]:
                    updated['data'].pop(field)
            if updated != old:
                core._save(c, old, updated, rid, 'update_academic_term')
    return {'term': term(c, identifier)}


def command(core,c,name,p,rid):
    if name == 'create_academic_term':
        result = _save_period(core, c, p, rid)
    elif name == 'update_academic_term':
        result = _save_period(core, c, p, rid, term(c, p.get('id')))
    elif name == 'delete_academic_term':
        identifier = term(c, p.get('id'))['id']
        if c.execute('SELECT 1 FROM academic_members WHERE term_id=?', (identifier,)).fetchone():
            raise BusinessError('academic_not_empty', '学期仍有课程或课表，请先调整归属。')
        if Store.meta(c, 'current_academic_term') == identifier:
            Store.set_meta(c, 'current_academic_term', None)
        c.execute('DELETE FROM academic_terms WHERE id=?', (identifier,))
        result = {'deleted': identifier}
    elif name == 'assign_academic_term':
        entity=core._versioned(c,p)
        if entity['type'] not in ('course','timetable') or 'term_id' not in p:
            raise BusinessError('validation','请选择要归属学期的课程或课表。')
        assign(c,entity['id'],p['term_id'])
        updated=course_fields(entity,term(c,p['term_id']) if p['term_id'] else None)
        result={'entity':core._save(c,entity,updated,rid,'assign_academic_term'),'term_id':p['term_id']}
    elif name == 'mark_academic_cleanup':
        entity=core._versioned(c,p)
        if entity['type']!='asset' or type(p.get('marked')) is not bool:
            raise BusinessError('validation','请选择资料和待清理标记。')
        if p['marked']:
            c.execute('INSERT OR IGNORE INTO academic_cleanup VALUES (?,?)',(entity['id'],now()))
        else:
            c.execute('DELETE FROM academic_cleanup WHERE entity_id=?',(entity['id'],))
        result={'id':entity['id'],'marked':p['marked']}
    elif name == 'switch_academic_term':
        if p.get('preview_revision')!=core.store.meta(c,'revision'):
            raise BusinessError('academic_preview_changed','资料已更新，请刷新结课预览再确认。')
        prior=Store.meta(c,'current_academic_term')
        target=p.get('target_term_id',prior)
        if target:
            term(c,target)
        if 'course_ids' not in p:
            raise BusinessError('course_selection','请明确提交预览中勾选的结课课程。')
        _,ids=selection(c,p)
        keep=p.get('keep_ids',[])
        if not isinstance(keep,list) or any(not isinstance(i,str) for i in keep) or len(set(keep))!=len(keep):
            raise BusinessError('academic_followup','继续提醒的事项清单无效。')
        valid={r[0] for r in c.execute(TREE+'SELECT DISTINCT e.id FROM entities e JOIN owned o ON o.id=e.id WHERE '+ACTIONABLE,(encode(ids),))}
        if set(keep)-valid:
            raise BusinessError('academic_followup','继续提醒的事项不属于本次结课范围。')
        changed={i:core.store.get(c,i)['status'] for i in ids}
        if not ids and prior==target:
            return {'changed':False,'current_id':prior}
        c.execute('INSERT INTO academic_switches(id,prior,target,changed) VALUES (?,?,?,?)',(rid,prior,target,encode(changed)))
        for identifier in ids:
            old=core.store.get(c,identifier)
            core._save(c,old,{**old,'status':'done'},rid,'close_course')
            c.execute('INSERT INTO academic_closures VALUES (?,?)',(identifier,rid))
        c.executemany('INSERT INTO academic_followups VALUES (?,?)',[(i,rid) for i in keep])
        Store.set_meta(c,'current_academic_term',target)
        result={'switch_id':rid,'current_id':target,'closed_count':len(ids),'kept_count':len(keep)}
    else:
        latest=c.execute('SELECT * FROM academic_switches WHERE undone=0 ORDER BY rowid DESC LIMIT 1').fetchone()
        if not latest or latest['id']!=p.get('switch_id'):
            raise BusinessError('academic_undo','只能撤销最近一次仍然生效的学期切换。')
        for identifier,status in json.loads(latest['changed']).items():
            old=core.store.get(c,identifier)
            if old['status']!='done':
                raise BusinessError('academic_undo','课程状态后来发生变更，请先核对。')
            core._save(c,old,{**old,'status':status},rid,'reopen_course')
        c.execute('DELETE FROM academic_followups WHERE switch_id=?',(latest['id'],))
        c.execute('DELETE FROM academic_closures WHERE switch_id=?',(latest['id'],))
        c.execute('UPDATE academic_switches SET undone=1 WHERE id=?',(latest['id'],))
        prior = c.execute('SELECT id FROM academic_terms WHERE id=?', (latest['prior'],)).fetchone()
        current = prior[0] if prior else None
        Store.set_meta(c,'current_academic_term',current)
        result={'undone':latest['id'],'current_id':current}
    core.store.change(c,rid,name)
    return result
