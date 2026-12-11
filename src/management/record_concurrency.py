"""Optimistic conflict checks for single-record operations in the write transaction."""
import json

from .schemas import BusinessError


SINGLE = {'create', 'update', 'move', 'archive', 'promote_checklist',
          'set_task_completion', 'record_feedback', 'link', 'unlink'}
REFERENCE_FIELDS = {'id', 'parent_id', 'owner_id', 'target_id', 'source_id', 'plan_id',
                    'checkin_id', 'supersedes_id', 'timetable_id', 'entity_id', 'term_id'}


def references(obj):
    if not isinstance(obj, dict):
        return set()
    values = {v for k, v in obj.items() if k in REFERENCE_FIELDS and isinstance(v, str)}
    for key in ('source_ids', 'context_ids'):
        if isinstance(obj.get(key), list):
            values.update(v for v in obj[key] if isinstance(v, str))
    return values


def allow_local(core, c, command, payload, baseline, current):
    if command not in SINGLE or type(baseline) is not int or not 0 <= baseline < current:
        return False
    if command == 'create' and payload.get('type') not in {
            'domain', 'project', 'course', 'task', 'milestone', 'assessment', 'event', 'topic', 'note', 'checklist'}:
        return False
    ids = references(payload)
    focus = payload.get('id') or payload.get('target_id')
    if focus is not None and not isinstance(focus, str):
        raise BusinessError('validation', '记录编号需要文字。')
    if command == 'unlink':
        row = c.execute('SELECT source_id,target_id FROM links WHERE id=?', (focus,)).fetchone()
        if row:
            ids.update(row)
    if focus and command != 'unlink':
        old = core.store.get(c, focus)
        ids.update(references(old) | references(old['data']))
        for row in c.execute('SELECT source_id,target_id FROM links WHERE source_id=? OR target_id=?', (focus,focus)):
            ids.update(row)
    patch = payload.get('patch') or {}
    if isinstance(patch, dict):
        ids.update(references(patch) | references(patch.get('data')))
    ids.update(references(payload.get('data')))
    # The history index stores committed record versions. It also covers older
    # clients which supplied only the snapshot revision for parent references.
    changed = c.execute('SELECT entity_id,action,before_value,after_value FROM all_changes WHERE revision>? ORDER BY seq',
                        (baseline,))
    for entity_id, action, before_json, after_json in changed:
        if action in ('install_module','disable_module','switch_academic_term','undo_academic_switch',
                      'assign_academic_term','update_academic_term','delete_academic_term'):
            return False
        conflict = entity_id if entity_id in ids else None
        if conflict == focus and action == 'create' and focus and command in {'update','move','archive','promote_checklist','set_task_completion'}:
            # A picker may have delivered the new entity before the window's
            # poll sees its creation. Its explicit record version proves the read.
            if old['version'] == payload.get('version', payload.get('target_version')):
                conflict = None
        if not conflict and action in ('link','unlink'):
            link = json.loads(after_json or before_json or '{}')
            other = link.get('target_id')
            if other is None:
                # Records written by older programs did not store both endpoints.
                return False
            conflict = other if other in ids else None
        if not conflict and (focus or command=='create') and action=='create':
            created = json.loads(after_json or '{}')
            target = (created.get('data') or {}).get('target_id')
            if created.get('type')=='feedback' and target==focus and focus:
                conflict = focus
            if (command=='create' and created.get('type')==payload.get('type')
                    and created.get('title')==payload.get('title') and created.get('parent_id')==payload.get('parent_id')):
                raise BusinessError('revision_conflict', '编辑期间已新增同名同归属记录，请核对是否为同一事项。',
                                    {'id':entity_id,'current_revision':current})
        if conflict:
            row = c.execute('SELECT title,version FROM entities WHERE id=?', (conflict,)).fetchone()
            title, version = tuple(row) if row else (conflict, None)
            raise BusinessError('entity_conflict', f'「{title}」已变化，请核对这条记录后保存。',
                                {'id':conflict, 'current_version':version,'current_revision':current})
    return True
