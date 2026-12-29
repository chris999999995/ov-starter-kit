"""Fail-closed data boundary for cloud agents: work material open, private paths blocked."""
import datetime as dt
import re

RULE='viking://user/default/rules/09-云端Agent协同规则.md'
SAFE='viking://user/default/memories/cloud-agent-safe/'
DISPATCH='viking://user/default/memories/dispatch/'
ALLOW=(
    'viking://user/default/rules/',
    'viking://user/default/memories/entities/',
    'viking://user/default/memories/preferences/owner/',
    'viking://user/default/memories/events/',
    DISPATCH,
    SAFE,
)
PRIVATE=re.compile(
    r'理财|健康|医疗|体检|就诊|证件|身份证|护照|银行卡|凭据|密钥|密码|'
    r'secret|token|credential|password|健身|fitness|workout|gym|深蹲|卧推|硬拉|'
    r'增肌|减脂|体脂|体重|力竭|卡路里|(?:力量|有氧|抗阻|肌力|核心|体能|重量|无氧)训练|训练日志',
    re.I,
)
LEGACY_PRIVATE=re.compile(
    PRIVATE.pattern + r'|银行|流水|财务|账单|收支|私人|隐私|训练|饮食|睡眠|作息|摄入',
    re.I,
)
KEY=re.compile(r'[\w\u4e00-\u9fff-]{1,80}')
DRIVE=re.compile(r'drive:[A-Za-z0-9_-]{10,120}')
ARCHIVE=re.compile(r'archive:[\w.\-\u4e00-\u9fff]{1,80}')


def allowed_path(uri, roots, directory=False, private=PRIVATE):
    if not isinstance(uri,str) or not uri.isprintable():
        return False
    if any(c in uri for c in ('..','%','\\',' ','?','#')):
        return False
    if directory:
        uri = uri.removesuffix('/') + '/'
    for root in roots:
        if not uri.startswith(root):
            continue
        tail = uri[len(root):]
        if directory and not tail:
            return True
        parts = (tail[:-1] if directory else tail).split('/')
        return (directory or uri.endswith('.md')) and not private.search(tail) and all(
            part and not part.startswith('.') for part in parts
        )
    return False


def allowed_uri(uri, private=PRIVATE):
    """True only for work Markdown under the allowed roots."""
    return allowed_path(uri, ALLOW, private=private)


def allowed_prefix(uri):
    return allowed_path(uri, ALLOW, directory=True)


def lookup(manifest, key):
    if not isinstance(key,str) or not KEY.fullmatch(key):
        return None
    matches=[manifest.get(g,{}).get(key) for g in ('context','work')]
    matches=[m for m in matches if m is not None]
    return matches[0] if len(matches)==1 and allowed_uri(matches[0]) else None


def valid_task(value):
    if not isinstance(value,str) or not re.fullmatch(r'TASK-[0-9]{8}-[0-9]{2}',value):
        return False
    try:
        dt.datetime.strptime(value[5:13],'%Y%m%d')
    except ValueError:
        return False
    return True


def task_entry(manifest, task_id):
    if not valid_task(task_id):
        return None
    task=manifest.get('tasks',{}).get(task_id)
    if not isinstance(task,dict) or not allowed_uri(task.get('card','')):
        return None
    return task


def task_materials(manifest, task_id):
    task=task_entry(manifest,task_id) or {}
    out=[]
    for name,uri in (task.get('materials') or {}).items():
        if KEY.fullmatch(name) and allowed_uri(uri):
            out.append((name,uri))
    return out


# Same work scope for both (user decision 2026-12-12). Anyone else gets the LEGACY limits.
FULL_ACTORS=('muse','gemini-web')
# The dispatch board signs Gemini cards 'writer: gemini', so that name is its own card too.
WRITER_NAMES={'gemini-web':('gemini-web','gemini')}
ARTIFACT_BY_ACTOR={'muse':(ARCHIVE,),'gemini-web':(ARCHIVE,DRIVE)}


def artifact_allowed(value, actor=''):
    """Receipt location bound to what that client can actually do: no local paths, no links.

    Muse registers an archive alias approved in the dispatch card.
    Gemini may use either that alias or its Drive inbox.
    """
    if value=='':
        return True
    kinds=ARTIFACT_BY_ACTOR.get(actor)
    if not kinds or not isinstance(value,str):
        return False
    if any(c in value for c in ('://','/','~','..',' ','\n','\r','@')):
        return False
    return any(kind.fullmatch(value) for kind in kinds)


def private_text(text, private=PRIVATE):
    """True when a snippet carries private-domain markers; used to drop search hits as well as paths."""
    return bool(private.search(text or ''))


SKILL_ROOTS=('viking://user/default/skills/','viking://agent/skills/')
SKILL_NAME=re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}')


# A Markdown file inside a published skill, e.g. references/lark-base/GUIDE.md. No segment may start
# with a dot, so ../ and hidden OV metadata stay unreachable.
SKILL_PATH=re.compile(r'(?:[A-Za-z0-9_-][A-Za-z0-9._-]{0,63}/){0,4}[A-Za-z0-9_-][A-Za-z0-9._-]{0,95}\.md')


def skill_uris(name, path='SKILL.md'):
    """Candidate paths for one file of a published skill (default SKILL.md); invalid input gets none."""
    if not isinstance(name,str) or not SKILL_NAME.fullmatch(name):
        return []
    if not isinstance(path,str) or not SKILL_PATH.fullmatch(path):
        return []
    return [root+name+'/'+path for root in SKILL_ROOTS]

ENTITIES='viking://user/default/memories/entities/'
EVENTS='viking://user/default/memories/events/'
STAGING='viking://user/default/resources/交卷暂存/'
WRITE_LIMITS={ENTITIES: 3, EVENTS: 4, STAGING: 3}
LEGACY_WRITE_LIMITS={ENTITIES + '工具/': 2, EVENTS: 4}
SEG=re.compile(r'^[\w\u4e00-\u9fff][\w.\-\u4e00-\u9fff]{0,79}$')


def writable_memory_uri(uri, actor='muse'):
    """Validate the caller's writable subtrees and depth."""
    limits = WRITE_LIMITS if actor in FULL_ACTORS else LEGACY_WRITE_LIMITS
    private = PRIVATE if actor in FULL_ACTORS else LEGACY_PRIVATE
    if not allowed_path(uri, limits, private=private):
        return False
    for prefix, max_depth in limits.items():
        if uri.startswith(prefix):
            parts = uri[len(prefix):].split('/')
            return len(parts) <= max_depth and all(SEG.fullmatch(p) for p in parts)
    return False
