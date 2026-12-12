"""Versioned built-in instruction packages, selected from the user's turn."""
from pathlib import Path
import hashlib
import re
from .schemas import BusinessError

COURSE_NOTES = 'course-notes'
CATALOG = {COURSE_NOTES: {'title': '整理课件笔记', 'version': 4, 'path': 'course-notes/SKILL.md'}}

_NOTE_NOUN = r'(?:这份|这篇|课程|课件|学习)?\s*笔记'
_NOTE_REQUEST = re.compile(
    rf'(?:整理|生成|制作|写|更新|修订|修改|续写|改写|补全)(?!完|好|了)\s*[^，。！？\n]{{0,18}}{_NOTE_NOUN}'
    r'|(?:课程|课件|学习)笔记\s*(?:整理|更新|修订|续写|改写)(?!完|好|了)'
    r'|\b(?:course|lecture|study) notes\b', re.I)
_NOTE_PROGRESS = re.compile(
    r'(?:已(?:经)?|刚(?:刚)?|完成了?)\s*(?:整理|写|修订|修改|更新).{0,16}笔记'
    rf'|(?:完成了|已(?:经)?完成|刚(?:刚)?完成)\s*[^，。！？\n]{{0,16}}{_NOTE_NOUN}\s*(?:的)?(?:整理|更新|修订|续写|改写)'
    r'|笔记.{0,12}(?:写完|整理完|整理好|完成了|已完成|做好了|写好了|的任务)'
    r'|(?:写完|整理完|整理好|写好|做完)了?.{0,16}笔记'
    r'|\b(?:finished|completed|done with)\b.{0,36}\b(?:course|lecture|study) notes\b', re.I)
_FEEDBACK = re.compile(r'(?:记录|登记|提交|更新|填写|记一下)(?:一下|今天的|学习)?(?:进度|反馈|完成情况)'
                       r'|标(?:记)?(?:成|为|一下)?(?:已)?完成|(?:帮我|请)?打卡')
_QUESTION = re.compile(r'为什么|为何|怎么理解|什么意思|如何理解|能否解释|讲解一下|解释一下|[?？]\s*$')
_REVISION = re.compile(r'请.{0,8}(?:整理|改|写|补|更新)|帮我.{0,8}(?:整理|改|写|补|更新)|修订|续写|改写|补全|写进|补进')
_NOTE_EXIT = re.compile(
    rf'(?:退出|关闭|停止|暂停)\s*(?:课程)?笔记(?:模式|整理)?'
    rf'|(?:不是(?:要)?|不需要|不要|不用|先别|先不|别|无需)\s*(?:再)?'
    rf'(?:整理|生成|制作|写|更新|修订|修改|续写|改写|做)\s*{_NOTE_NOUN}'
    r'|^(?:先)?[只仅]\s*(?:解释|讲解?|讨论|回答|核对)(?!.*(?:写进|补进|加入).*笔记)')
_PART = r'(?:Topic\s*\d+(?:\.\d+)*|第[一二三四五六七八九十\d]+(?:节|部分)|(?:上|下|后|这|前一|后一|刚才那)(?:一)?(?:节|半|部分|段|版|份)|(?:这|刚才那)段推导)'
_NOTE_FOLLOWUP = re.compile(
    rf'^(?:好[，、, ]*|那就|请|再|就|只|接着|继续|先|按刚才的要求[，、, ]*){{0,5}}'
    rf'(?:接着写|继续写|续写|往下写|改写|重写|改|修订|修改|补充|展开|精简|删去|补)'
    rf'(?:\s*一下)?[^，。！？\n]{{0,12}}{_PART}'
    rf'|^(?:请|先|只|再|把|将|对|\s){{0,7}}{_PART}[^，。！？\n]{{0,16}}(?:改|修订|重写|补|再详细|展开|精简)'
    r'|^(?:接着写|继续写|往下写|续写|(?:请|再)?改成(?:考前速记|复习提纲))(?:[。！!]|$)',
    re.I)


def is_note_followup(text):
    return isinstance(text, str) and bool(_NOTE_FOLLOWUP.search(text.strip()[:400]))


def explicitly_leave_notes(text):
    return isinstance(text, str) and bool(_NOTE_EXIT.search(text.strip()[:1600]))


def note_question(text):
    if _FEEDBACK.search(text):
        return False
    return explicitly_leave_notes(text) or bool(_QUESTION.search(text) and not _REVISION.search(text))


def select_skill(payload, *, previous_skill=None):
    explicit = payload.get('skill_id')
    if explicit is not None and (not isinstance(explicit, str) or explicit not in CATALOG):
        raise BusinessError('unknown_skill', '此笔记技能尚未安装，请选择软件提供的技能。')
    text = payload.get('text')
    text = text.strip()[:1600] if isinstance(text, str) else ''
    if explicitly_leave_notes(text) or (payload.get('note_id') is not None and note_question(text)):
        return None
    if _FEEDBACK.search(text):
        return None
    # A report about an earlier chapter can precede a new request in the same turn.
    clauses = re.split(r'[，。！？；,;!?\n]', text)
    if any(_NOTE_REQUEST.search(part) and not _NOTE_PROGRESS.search(part) for part in clauses):
        return COURSE_NOTES
    if _NOTE_PROGRESS.search(text):
        return None
    if explicit:
        return explicit
    if (previous_skill == COURSE_NOTES or payload.get('note_id') is not None) and is_note_followup(text):
        return COURSE_NOTES
    return None


def skill_context(identifier):
    if identifier not in CATALOG:
        raise BusinessError('unknown_skill', '未注册的笔记技能。')
    info = CATALOG[identifier]
    path = Path(__file__).with_name('builtin_skills') / info['path']
    text = path.read_text(encoding='utf-8')
    if len(text.encode('utf-8')) > 16000:
        raise BusinessError('skill_limit', '技能内容超过本轮指令预算。')
    return {'id': identifier, 'title': info['title'], 'version': info['version'],
            'sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(), 'instructions': text,
            'scope': 'For this selected user turn only; prior turns do not extend its scope.'}
