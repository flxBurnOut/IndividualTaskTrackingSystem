"""Course-note turn routing and delivery, separate from the writing skill."""
from __future__ import annotations

import json
import re

from .schemas import BusinessError
from .skill_workflows import COURSE_NOTES, is_note_followup


SCOPES = {'course', 'object', 'general'}
VIEW_ONLY = re.compile(
    r'(?:不要|不用|不必|先不|无需|别|不需要)\s*(?:帮我)?(?:保存|归档|入库|落库|建(?:立)?(?:候选|记录))'
    r'(?!\s*(?:这份|那份)?(?:旧|老版|上一版|原来的|上次的|之前的|先前的))'
    r'|(?:只|仅)\s*(?:在(?:这里|聊天|对话)(?:里|中)?|发在(?:这里|聊天|对话))'
)

DELIVERY = (
    'Use @skill as the writing standard. Inspect note_workflow.target as a versioned record if supplied. '
    'If note_workflow.draft_reader is present, read the whole draft before revising; a draft is not adopted. '
    'For a saveable note, put the complete Markdown once in create.data.content or update.patch.data.content; '
    'summary and the final chat acknowledgement are short guides, not a second copy. Put source coverage in '
    'data.source_text and actual gaps in unknowns. An existing note is revised at its current id/version. '
    'For discussion-only notes return the Markdown in summary and no actions. If that exceeds the summary '
    'limit, deliver a coherent bounded section and name what remains. Never create a record just to display text.'
)


def previous_turn(c, conversation, epoch):
    """Only the adjacent completed turn in the same business conversation."""
    if not conversation:
        return None
    row = c.execute(
        """SELECT j.id,j.status,j.input,j.result
           FROM conversation_messages m JOIN jobs j ON j.id=m.job_id
           WHERE m.conversation_id=? AND m.role='user' AND j.epoch=?
           ORDER BY m.seq DESC LIMIT 1""", (conversation['id'], epoch)
    ).fetchone()
    if not row or row['status'] not in {'awaiting_review', 'applied', 'completed'}:
        return None
    value = json.loads(row['input'])
    if value.get('skill_id') != COURSE_NOTES or not value.get('note_workflow'):
        return None
    return dict(row) | {'input': value, 'result': json.loads(row['result'] or '{}')}


def _lookup_note(core, c, scope, identifier):
    if not isinstance(identifier, str) or not identifier:
        raise BusinessError('note_scope', '请从笔记详情选择要修订的原笔记。')
    note = core.store.get(c, identifier)
    if note['type'] != 'note' or note.get('archived'):
        raise BusinessError('note_scope', '只能修订已有、未归档的笔记。')
    if scope.get('entity_id'):
        from .course_scope import check
        check(core, c, scope['entity_id'], {'command': 'update', 'payload': {'id': identifier}})
    return note


def note_target(core, c, scope, identifier):
    note = _lookup_note(core, c, scope, identifier)
    return {'id':note['id'], 'version':note['version'], 'title':note['title'], 'reader':'read_context_item'}


def prepare(core, c, scope, payload, previous):
    """Carry a target only for an adjacent, recognizable revision or continuation."""
    text = payload['text'].strip()
    if previous and ('source_ids' in payload and set(payload['source_ids']) != set(previous['input'].get('source_ids', []))):
        previous = None  # An explicit new attachment selection doesn't inherit a draft.
    if previous and not is_note_followup(text):
        previous = None
    target_id = payload.get('note_id')
    workflow = {'discussion_only': bool(VIEW_ONLY.search(text[:1600]))}
    if previous and target_id is None:
        target_id = (previous['result'].get('adopted_note_id')
                     or previous['input']['note_workflow'].get('target', {}).get('id'))
    if target_id is not None:
        workflow['target'] = note_target(core, c, scope, target_id)
    if previous and previous['status'] in {'completed', 'awaiting_review'}:
        count = previous['result'].get('actions_total', len(previous['result'].get('actions', [])))
        old_target = previous['input']['note_workflow'].get('target')
        same_target = target_id is None if not old_target else workflow.get('target') == old_target
        if same_target and ((previous['status'] == 'awaiting_review' and count == 1)
                            or (previous['status'] == 'completed' and not count and previous['result'].get('summary'))):
            workflow['draft_job_id'] = previous['id']
    return workflow


def envelope(workflow):
    result = {k: v for k, v in workflow.items() if k != 'draft_job_id'}
    if workflow.get('draft_job_id'):
        result['draft_reader'] = {'id': '@note_draft', 'reader': 'read_context_item'}
    return result | {'delivery': DELIVERY}


def action_data(action):
    payload = action.get('payload') or {}
    if action.get('command') == 'create' and payload.get('type') == 'note':
        return payload.get('data') or {}
    if action.get('command') == 'update':
        return (payload.get('patch') or {}).get('data') or {}
    return {}


def draft(core, c, value):
    """Return prior exact draft for this continuation, via the bounded item reader."""
    identifier = (value.get('note_workflow') or {}).get('draft_job_id')
    if not identifier:
        raise BusinessError('note_draft', '本轮没有引用上轮课程笔记草稿。')
    job = core._job(c, identifier)
    previous = json.loads(job['input'])
    if (not previous.get('note_workflow') or previous.get('conversation_id') != value.get('conversation_id')
            or job['epoch'] != core.store.meta(c, 'epoch') or job['status'] not in {'completed', 'superseded'}):
        raise BusinessError('note_draft', '草稿不属于本次续写，或已有更新，请重新核对。')
    result = json.loads(job['result'])
    if job['status'] == 'completed':
        return {'status': 'discussion_only', 'content': result['summary'], 'unknowns': result.get('unknowns', [])}
    if result.get('action_manifest'):
        from .context_candidates import iter_actions
        actions = list(iter_actions(c, previous['context_operation_id']))
    else:
        actions = result.get('actions', [])
    if len(actions) != 1:
        raise BusinessError('note_draft', '上轮未留下一份可明确续写的笔记草稿。')
    data = action_data(actions[0])
    if not isinstance(data.get('content'), str):
        raise BusinessError('note_draft', '上轮候选没有课程笔记正文，请读取当前笔记。')
    return {'status': 'unadopted', 'content': data['content'], 'source_text': data.get('source_text', ''),
            'unknowns': result.get('unknowns', [])}


def check_action(core, c, value, action):
    """A note-writing turn never gains authority to create other business objects."""
    flow = value.get('note_workflow')
    if flow is None:
        return
    target = flow.get('target')
    command, payload = action['command'], action['payload']
    if flow['discussion_only']:
        raise BusinessError('note_scope', '本轮只在讨论中查看笔记，不提交保存操作。')
    if command == 'create' and payload.get('type') == 'note' and not target:
        data = action_data(action)
        if not isinstance(data.get('content'), str) or not data['content'].strip():
            raise BusinessError('note_content', '保存课程笔记需要完整正文。')
        return
    if command == 'update' and (not target or payload.get('id') == target['id']):
        _lookup_note(core, c, value['conversation_scope'], payload.get('id'))
        return
    raise BusinessError('note_scope', '课程笔记候选只保存笔记或修订当前指定的原笔记；其他事项请另行说明。')
