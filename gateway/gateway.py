import argparse, datetime as dt, hashlib, html, json, logging, os, re, secrets, sqlite3, subprocess, tempfile, time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from anyio import to_thread
import uvicorn
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse
from mcp.server.fastmcp import FastMCP
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, ToolAnnotations
from artifacts import MAX_REQUEST_BODY, artifact_path, put_artifact as store_artifact, verified_import_path
from auth_provider import Provider, ACTORS, SCOPE, digest, rnd, callback_ok
from feishu_bridge import READ_ACTIONS, UPSTREAM, call_feishu
from policy import (
    RULE, SAFE, DISPATCH, EVENTS, PRIVATE, LEGACY_PRIVATE, FULL_ACTORS, WRITER_NAMES, SKILL_ROOTS, SKILL_NAME, WRITE_LIMITS,
    allowed_prefix, allowed_uri, artifact_allowed, lookup, private_text, skill_uris,
    task_entry, task_materials, valid_task, writable_memory_uri,
)

HOME=Path.home()
STATE=Path(os.environ.get('CLOUD_OV_STATE',str(HOME/'.local/state/cloud-ov')))
BASE=os.environ.get('CLOUD_OV_BASE','https://your-gateway.example.com').rstrip('/')
OV=str(HOME/'.local/bin/ov')
PORT=int(os.environ.get('CLOUD_OV_PORT','19436'))
PAT=re.compile(r'[A-Za-z0-9_-]{43}')
MANIFEST=STATE/'manifest.json'
logger=logging.getLogger('cloudov')
FULL_TOOLS = {*UPSTREAM, 'read_doc', 'list_docs', 'put_artifact'}
MEMORY_CREDENTIAL = re.compile(
    r'\{\{ov_privacy:|api[_-]?key|bearer\s|-----BEGIN|'
    r'(?:password|secret|token|credential|凭据|密码|密钥)\s*[:=：]', re.I,
)


class MissingDocument(RuntimeError):
    pass


class CloudMCP(FastMCP):
    async def list_tools(self):
        tools = await super().list_tools()
        token = get_access_token()
        if token and token.subject in FULL_ACTORS:
            return tools
        return [tool for tool in tools if tool.name not in FULL_TOOLS]

    async def call_tool(self, name, arguments):
        token = get_access_token()
        if name in FULL_TOOLS and (not token or token.subject not in FULL_ACTORS):
            raise ValueError('Tool not available for this client')
        if name == 'feishu_import' and arguments.keys() - {'task_id', 'filename', 'type', 'name', 'folder_token'}:
            raise ValueError('Import accepts a task ID and filename plus optional Feishu metadata')
        return await super().call_tool(name, arguments)

def manifest():
    return json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {'context':{'rules':RULE},'work':{}}

def ov(*args):
    p=subprocess.run([OV,*args],capture_output=True,text=True,timeout=24)
    if p.returncode:
        if args[0]=='read' and args[-2:]==('-o','json'):
            try:
                error=json.loads(p.stderr).get('error',{})
            except ValueError:
                error={}
            if error.get('code')=='NOT_FOUND':
                raise MissingDocument('Document not found')
        raise RuntimeError('OpenViking operation failed; ask Hermes to inspect')
    return p.stdout.strip()

def ov_json(*args):
    out=ov(*args)
    start=out.find('{')
    if start<0:
        raise ValueError('OpenViking returned no JSON; ask Hermes to inspect')
    result=json.loads(out[start:])
    if result.get('ok') is False:
        raise RuntimeError('OpenViking operation failed; ask Hermes to inspect')
    return result


def read_ov_document(uri):
    text=ov_json('read',uri,'-o','json').get('result')
    if not isinstance(text,str):
        raise RuntimeError('OpenViking did not return document text')
    return text


def write_ov_memory(uri, body, existing):
    """Use server-side revision checks to protect edits from other OV clients."""
    root=next(root for root in WRITE_LIMITS if uri.startswith(root))
    operation={'uri':uri,'content':body,'mode':'create' if existing is None else 'replace'}
    if existing is None:
        operation['if_absent']=True
    else:
        operation['expected_sha256']=hashlib.sha256(existing.encode('utf8')).hexdigest()
    payload=json.dumps({'root_uri':root,'operations':[operation],'wait':True})
    ov_python=Path(OV).resolve().with_name('python')
    helper=Path(__file__).with_name('ov_conditional_write.py')
    result=subprocess.run([str(ov_python),str(helper)],input=payload,text=True,
                          stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=30)
    if result.returncode==3:
        raise ValueError('Target changed during write; re-read it before retrying')
    if result.returncode:
        raise RuntimeError('OpenViking conditional write failed')

def ov_optional(*args):
    """Read that tolerates a missing target, for skill lookups across several roots."""
    try:
        return ov(*args)
    except RuntimeError:
        return ''

def build(provider):
    app=CloudMCP('OpenViking Cloud',instructions='Read get_context("rules") at the start of a task. For every deliverable, end your reply with the literal reminder in the rules. Slow is not failure: this connection crosses a slow international link, so a call can take up to a minute or fail briefly. On a timeout or network error, wait 20-30 seconds and call the same tool again, for at least 3 minutes. Never treat OpenViking as unavailable and continue without it; if it still fails after 3 minutes, stop and tell the user "OV 连不上，已等 X 分钟" and wait for their decision.',streamable_http_path='/cloud-ov/mcp',json_response=True,stateless_http=True,max_request_body_size=MAX_REQUEST_BODY,auth_server_provider=provider,auth=AuthSettings(issuer_url=BASE,resource_server_url=provider.resource,validate_token_resource=True,required_scopes=[SCOPE],client_registration_options=ClientRegistrationOptions(enabled=True,valid_scopes=[SCOPE],default_scopes=[SCOPE]),revocation_options=RevocationOptions(enabled=True)),transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True,allowed_hosts=[BASE.split('://',1)[1],f'127.0.0.1:{PORT}'],allowed_origins=[BASE,'https://gemini.google.com']))
    READ=ToolAnnotations(readOnlyHint=True,destructiveHint=False,openWorldHint=False)
    def caller(tool):
        token=get_access_token()
        if not token or token.subject not in (*ACTORS,'gemini-web'):
            raise ValueError('Unauthorized')
        logger.info('actor=%s action=%s',token.subject,tool)
        return token.subject

    @app.tool(annotations=READ)
    def list_context() -> dict:
        """List published context keys, work keys and cloud tasks (TASK id, project, title)."""
        caller('list_context')
        m=manifest()
        return {'context':[k for k in m.get('context',{}) if lookup(m,k)],
                'work':[k for k in m.get('work',{}) if lookup(m,k)],
                'tasks':[{'task_id':t,'project':v.get('project',''),'title':v.get('title','')}
                         for t,v in sorted(m.get('tasks',{}).items()) if task_entry(m,t)]}

    @app.tool(annotations=READ)
    def get_context(key: str) -> str:
        """Read one published context key from list_context; use rules first. No raw OV URI accepted."""
        caller('get_context')
        uri=lookup(manifest(),key)
        if not uri:
            raise ValueError('Outside published context')
        text=ov('read',uri)
        if not text or len(text)>32000 or '{{ov_privacy:' in text:
            raise ValueError('Context not available for cloud')
        return text

    @app.tool(annotations=READ)
    def get_task(task_id: str) -> dict:
        """Read the published dispatch card of one TASK id from list_context, with its material keys."""
        caller('get_task')
        m=manifest()
        task=task_entry(m,task_id)
        if not task:
            raise ValueError('Task not registered for cloud collaboration')
        text=ov('read',task['card'])
        if not text or len(text)>32000 or '{{ov_privacy:' in text:
            raise ValueError('Task card not available for cloud')
        return {'task_id':task_id,'project':task.get('project',''),'title':task.get('title',''),'card':text,
                'materials':[{'key':k,'title':uri.rsplit('/',1)[-1]} for k,uri in task_materials(m,task_id)]}

    @app.tool(annotations=READ)
    def read_material(task_id: str, key: str) -> str:
        """Read one material key returned by get_task for the same TASK id."""
        caller('read_material')
        m=manifest()
        if not task_entry(m,task_id):
            raise ValueError('Task not registered for cloud collaboration')
        uri=dict(task_materials(m,task_id)).get(key)
        if not uri:
            raise ValueError('Material not published for this task')
        text=ov('read',uri)
        if not text or len(text)>32000 or '{{ov_privacy:' in text:
            raise ValueError('Material not available for cloud')
        return text

    @app.tool(annotations=READ)
    def read_doc(uri: str) -> str:
        """Read a Markdown document (up to 64000 characters) from the allowed OV work roots."""
        caller('read_doc')
        if not allowed_uri(uri):
            raise ValueError('URI outside allowed work documents')
        text=read_ov_document(uri)
        if len(text)>64000 or '{{ov_privacy:' in text:
            raise ValueError('Document unavailable for cloud reading')
        return text

    @app.tool(annotations=READ)
    def list_docs(prefix: str) -> dict:
        """List the visible Markdown files and subdirectories immediately under a work prefix."""
        caller('list_docs')
        if not allowed_prefix(prefix):
            raise ValueError('Prefix outside allowed work directories')
        prefix=prefix.removesuffix('/')+'/'
        out=[]
        offset=0
        while True:
            page=ov_json('ls',prefix,'--offset',str(offset),'--limit','200','-o','json')
            items=page.get('result',[])
            for item in items:
                uri=item.get('uri','')
                if not uri.startswith(prefix):
                    continue
                relative=uri[len(prefix):].removesuffix('/')
                is_dir=item.get('isDir') is True
                allowed=allowed_prefix(uri) if is_dir else allowed_uri(uri)
                if relative and '/' not in relative and allowed:
                    out.append({'uri':uri,'is_dir':is_dir})
            if not page.get('has_more') or not items:
                return {'prefix':prefix,'entries':out}
            offset+=len(items)

    @app.tool(annotations=READ)
    def search_work(query: str, project: str='') -> dict:
        """Search published work memory: current rules and cards first (current=true), then older receipts and history. Private paths never returned."""
        full=caller('search_work') in FULL_ACTORS
        q=query.strip()
        if not q or len(q)>200:
            raise ValueError('Query must be 1-200 characters')
        if len(project)>40:
            raise ValueError('Project filter too long')
        try:
            # 2026-12-22 用户定「默认只搜现行卡」：现行规则和现行卡在前，历史与回执补在后面。
            tag=('-n','15','--tags','status=current','-u')
            scopes=((*tag,'viking://user/default/rules'),(*tag,'viking://user/default/memories'),('-n','60' if full else '40'))
            with ThreadPoolExecutor(3) as pool:
                rules,cards,found=pool.map(lambda s: ov_json('find',(project+' '+q).strip(),*s,'-o','json').get('result',{}),scopes)
        except (ValueError,json.JSONDecodeError):
            raise ValueError('Search unavailable; ask Hermes to inspect') from None
        out=[]
        private=PRIVATE if full else LEGACY_PRIVATE
        current=sorted([*rules.get('memories',[]),*cards.get('memories',[])],key=lambda x:-float(x.get('score',0) or 0))[:12 if full else 5]
        live={x.get('uri') for x in current}
        candidates=[*current,*[x for x in found.get('memories',[]) if x.get('uri') not in live]]
        if full:
            candidates=[*candidates,*found.get('resources',[])]
        kinds=(
            ('viking://user/default/rules/','rule'),
            ('viking://user/default/memories/preferences/owner/','preference'),
            (DISPATCH,'dispatch'),
            (EVENTS,'receipt'),
        )
        seen=set()
        for item in candidates:
            uri=item.get('uri','')
            if uri in seen:
                continue
            seen.add(uri)
            if not allowed_uri(uri, private) or (not full and (uri==RULE or uri.startswith(SAFE))):
                continue
            text=' '.join(str(item.get('abstract','')).split())
            if not text or '{{ov_privacy:' in text or private_text(text, private):
                continue
            kind=next((kind for root,kind in kinds if uri.startswith(root)), 'card')
            out.append({'uri':uri,'kind':kind,'current':uri in live,'score':round(float(item.get('score',0) or 0),3),'excerpt':text[:600]})
            if len(out)>=(20 if full else 8):
                break
        return {'query':q,'results':out}

    @app.tool(annotations=READ)
    def list_skills() -> dict:
        """List published skills available to cloud agents (work pitfall handbooks and shared playbooks)."""
        caller('list_skills')
        out=[]
        seen=set()
        for root in SKILL_ROOTS:
            try:
                items=ov_json('ls',root,'-o','json').get('result',[])
            except (ValueError,json.JSONDecodeError,RuntimeError):
                continue
            for item in items if isinstance(items,list) else []:
                uri=item.get('uri','')
                name=uri[len(root):].strip('/') if uri.startswith(root) else ''
                if not item.get('isDir') or not SKILL_NAME.fullmatch(name) or name.startswith('.') or name in seen:
                    continue
                seen.add(name)
                abstract=' '.join(str(item.get('abstract','')).split())
                desc=re.sub(r'\{\{ov_privacy:[^}]*\}\}','[已脱敏]',abstract)
                desc=re.sub(r'^#.*?(name:|description:)?','',desc).strip()
                out.append({'name':name,'root':root,'summary':desc[:280]})
        return {'skills':out}

    @app.tool(annotations=READ)
    def get_skill(name: str, path: str='SKILL.md') -> str:
        """Read one skill by name from list_skills. Default returns SKILL.md; when SKILL.md points to a sub-document (e.g. references/lark-base/GUIDE.md), pass that relative .md path to read it. Local-only paths are redacted."""
        caller('get_skill')
        if not isinstance(name,str) or not SKILL_NAME.fullmatch(name):
            raise ValueError('Invalid skill name')
        if not skill_uris(name,path):
            raise ValueError('Invalid skill path; use a relative .md path inside the skill')
        for uri in skill_uris(name,path):
            text=ov_optional('read',uri)
            if not text:
                continue
            if len(text)>40000:
                if path=='SKILL.md':
                    raise ValueError('Skill too large for cloud delivery; ask Hermes to publish a summary')
                text=text[:40000]+'\n\n[已截断：超过 40000 字]'
            return re.sub(r'\{\{ov_privacy:[^}]*\}\}','[本地路径已隐藏]',text)
        raise ValueError('Skill not published for cloud use')

    @app.tool(annotations=READ)
    def read_memory(uri: str) -> str:
        """Read one Markdown document inside the caller's writable work trees."""
        actor=caller('read_memory')
        if not writable_memory_uri(uri, actor):
            raise ValueError('URI outside allowed cloud memory paths')
        text=read_ov_document(uri)
        if len(text)>32000 or '{{ov_privacy:' in text:
            raise ValueError('Memory not found or unavailable')
        return text

    @app.tool(annotations=ToolAnnotations(readOnlyHint=False,destructiveHint=False,idempotentHint=False,openWorldHint=False))
    def write_memory(uri: str, content: str, overwrite: bool = False) -> dict:
        """Write and verify Markdown in the caller's writable work trees. To replace a card, set overwrite=true and use a card with your writer header."""
        actor=caller('write_memory')
        if not writable_memory_uri(uri, actor):
            raise ValueError('URI outside allowed writable memory paths')
        if not isinstance(content,str) or not 20<=len(content.strip())<=24000:
            raise ValueError('Memory content must be 20-24000 characters')
        if MEMORY_CREDENTIAL.search(content):
            raise ValueError('Remove credentials or privacy placeholders before writing memory')
        body=content.strip()+'\n'
        try:
            existing=read_ov_document(uri)
        except MissingDocument:
            existing=None
        if existing is not None:
            if not overwrite:
                raise ValueError('Target URI already exists; set overwrite=true for your own card')
            writers=[line.strip().lower() for line in existing.splitlines()[:12]
                     if line.strip().lower().startswith('writer:')]
            if len(writers)!=1 or writers[0] not in [f'writer: {n}' for n in WRITER_NAMES.get(actor,(actor,))]:
                raise ValueError('Cannot overwrite memory written by another agent')
        write_ov_memory(uri,body,existing)
        if read_ov_document(uri).strip()!=body.strip():
            raise RuntimeError('Memory write verification failed')
        return {'uri':uri,'bytes':len(body.encode('utf8')),'verified':True,'overwritten':existing is not None}

    WRITE=ToolAnnotations(readOnlyHint=False,destructiveHint=False,idempotentHint=False,openWorldHint=True)
    FEISHU_READ=ToolAnnotations(readOnlyHint=True,destructiveHint=False,openWorldHint=True)

    @app.tool(annotations=WRITE)
    def put_artifact(task_id: str, filename: str, content_base64: str) -> dict:
        """Submit a file for a registered task and return its Documents-relative path, byte count and SHA-256."""
        caller('put_artifact')
        try:
            path=artifact_path(HOME,manifest(),task_id,filename)
            return store_artifact(HOME,STATE,path,content_base64)
        except (OSError,sqlite3.Error):
            raise ValueError('Artifact could not be archived on the Mac') from None

    @app.tool(annotations=FEISHU_READ)
    async def feishu_fetch(doc: str, scope: str | None = None, keyword: str | None = None) -> CallToolResult:
        """Read an accessible Feishu document by URL or document identifier."""
        caller('feishu_fetch')
        return await call_feishu(HOME,'feishu_fetch',doc=doc,scope=scope,keyword=keyword)

    @app.tool(annotations=FEISHU_READ)
    async def feishu_search(query: str, doc_types: str | list[str] | None = None) -> CallToolResult:
        """Search accessible Feishu documents."""
        caller('feishu_search')
        return await call_feishu(HOME,'feishu_search',query=query,doc_types=doc_types)

    @app.tool(annotations=FEISHU_READ)
    async def feishu_inspect(url: str) -> CallToolResult:
        """Inspect the metadata of an accessible Feishu resource."""
        caller('feishu_inspect')
        return await call_feishu(HOME,'feishu_inspect',url=url)

    @app.tool(annotations=FEISHU_READ)
    async def feishu_base_query(
        action: str, base_token: str | None = None, table: str | None = None,
        view: str | None = None, record_ids: list[str] | None = None, fields: list[str] | None = None,
        filter_json: str | None = None, sort_json: str | None = None, dsl: str | None = None,
        url: str | None = None, title: str | None = None, limit: int = 100, offset: int = 0,
    ) -> CallToolResult:
        """Read Feishu Base metadata and records. Only the channel's read actions are allowed."""
        caller('feishu_base_query')
        if action not in READ_ACTIONS:
            raise ValueError('Base action is not an allowed read action')
        if any(value and value.lstrip().startswith('@') for value in (filter_json,sort_json,dsl)):
            raise ValueError('Base filters, sorts and queries must be supplied inline')
        return await call_feishu(
            HOME,'feishu_base_query',action=action,base_token=base_token,table=table,view=view,
            record_ids=record_ids,fields=fields,filter_json=filter_json,sort_json=sort_json,
            dsl=dsl,url=url,title=title,limit=limit,offset=offset,
        )

    @app.tool(annotations=WRITE)
    async def feishu_import(
        task_id: str, filename: str, type: str | None = None,
        name: str | None = None, folder_token: str | None = None,
    ) -> CallToolResult:
        """Import a file previously submitted with put_artifact for this same task."""
        caller('feishu_import')
        path=artifact_path(HOME,manifest(),task_id,filename)
        source=await to_thread.run_sync(verified_import_path,HOME,STATE,path)
        return await call_feishu(HOME,'feishu_import',file_path=source,type=type,name=name,folder_token=folder_token)

    @app.tool(annotations=WRITE)
    async def feishu_create_doc(title: str, content: str, parent_token: str | None = None) -> CallToolResult:
        """Create a Feishu document containing Markdown."""
        caller('feishu_create_doc')
        return await call_feishu(HOME,'feishu_create_doc',title=title,content=content,parent_token=parent_token)

    @app.tool(annotations=WRITE)
    async def feishu_update_doc(
        doc: str, command: str, content: str | None = None, pattern: str | None = None,
        block_id: str | None = None, start_block_id: str | None = None, end_block_id: str | None = None,
        src_block_ids: str | None = None, content_format: str = 'markdown',
    ) -> CallToolResult:
        """Edit a Feishu document. command: str_replace|append|overwrite|block_insert_after|block_replace|block_delete|block_copy_insert_after|block_move_after. For block edits fetch first with detail=with-ids."""
        caller('feishu_update_doc')
        return await call_feishu(HOME,'feishu_update_doc',doc=doc,command=command,content=content,pattern=pattern,
            block_id=block_id,start_block_id=start_block_id,end_block_id=end_block_id,
            src_block_ids=src_block_ids,content_format=content_format)

    @app.tool(annotations=ToolAnnotations(readOnlyHint=False,destructiveHint=False,idempotentHint=False,openWorldHint=False))
    def submit_skill(name: str, description: str, content: str) -> dict:
        """Contribute one skill back to OpenViking. It lands in the skills inbox for Hermes review; it is not published to other agents automatically."""
        actor=caller('submit_skill')
        if not isinstance(name,str) or not SKILL_NAME.fullmatch(name):
            raise ValueError('Invalid skill name: use letters, digits, dot, dash or underscore')
        description=' '.join(str(description or '').split())
        if not description or len(description)>200:
            raise ValueError('Description must be 1-200 characters on one line')
        if not isinstance(content,str) or not 20<=len(content.strip())<=12000:
            raise ValueError('Skill body must be 20-12000 characters')
        if re.search(r'\{\{ov_privacy:|api[_-]?key|bearer\s|-----BEGIN|password\s*[:=]',content,re.I):
            raise ValueError('Remove credentials or privacy placeholders before contributing a skill')
        tz=dt.timezone(dt.timedelta(hours=8))
        now=dt.datetime.now(tz)
        uri=f'viking://user/default/memories/skills-inbox/{actor}/{name}-{now:%Y%m%d-%H%M%S}.md'
        body=(f'project: 云端技能沉淀\nwriter: {actor}\ndevice: CloudGatewayHost\nas-of: {now:%Y-%m-%d %H:%M} CST\ndomain: agent-ops\n\n'
              f'# {name}\n\n- 状态: 待 Hermes 审阅，未发布给其他 Agent\n- 来源: {actor}\n- 描述: {description}\n\n## 正文\n\n{content.strip()}\n')
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf8') as f:
            f.write(body); f.flush()
            ov_json('write',uri,'--from-file',f.name,'--mode','create','--wait','-o','json')
        if ov('read',uri).strip()!=body.strip():
            raise RuntimeError('Skill contribution not verified')
        return {'uri':uri,'name':name,'status':'待 Hermes 审阅'}

    @app.tool(annotations=ToolAnnotations(readOnlyHint=False,destructiveHint=False,idempotentHint=False,openWorldHint=False))
    def submit_receipt(task_id: str, summary: str, pending: str='', artifact: str='') -> dict:
        """Create a short task receipt with the archive alias from the dispatch card (Gemini may also use a Drive file ID)."""
        actor=caller('submit_receipt')
        if not valid_task(task_id) or not 0<len(summary.strip())<=600 or len(pending)>300:
            raise ValueError('Invalid task identifier or receipt length')
        if not artifact_allowed(artifact.strip(),actor):
            raise ValueError('This client registers only archive:<alias> from the dispatch card'+(' or drive:<file id>' if actor=='gemini-web' else ''))
        artifact=artifact.strip()
        for value in (summary,pending):
            if any(c in value for c in '\r\n\x00') or re.search(r'\{\{ov_privacy:|https?://|bearer\s|api[_-]?key|-----BEGIN|[0-9]{11,}',value,re.I):
                raise ValueError('Submit short non-sensitive plain text only')
        task=manifest().get('tasks',{}).get(task_id)
        if not isinstance(task,dict) or not lookup(manifest(),task.get('project')):
            raise ValueError('Task not registered for cloud collaboration')
        tz=dt.timezone(dt.timedelta(hours=8))
        now=dt.datetime.now(tz)
        uri=f'viking://user/default/memories/events/{now:%Y/%m/%d}/{task_id.lower()}-{actor}-{secrets.token_hex(12)}.md'
        text=f'project: {task["project"]}\nwriter: {actor}\ndevice: CloudGatewayHost\nas-of: {now:%Y-%m-%d %H:%M} CST\ndomain: work\n\n{task_id}\n\n结论: {summary.strip()}\n未决: {pending.strip() or "无"}\n原件: {artifact or "未提供，派工方另核"}\n归档核验: 待 Hermes 核对\n'
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf8') as f:
            f.write(text); f.flush()
            out=ov_json('write',uri,'--from-file',f.name,'--mode','create','--wait','-o','json')
        result=out.get('result',out) if isinstance(out,dict) else {}
        if result.get('uri',uri)!=uri or text.strip()!=ov('read',uri):
            raise RuntimeError('Receipt not verified')
        return {'uri':uri,'task_id':task_id,'artifact':artifact or 'none','archive':'待 Hermes 核对'}

    @app.custom_route('/cloud-ov/consent/{nonce}',methods=['GET'])
    @app.custom_route('/cloud-ov/continue/{nonce}',methods=['GET'])
    async def consent(req: Request):
        nonce=req.path_params['nonce']
        completing=req.url.path.startswith('/cloud-ov/continue/')
        headers={'Cache-Control':'no-store','Referrer-Policy':'no-referrer','Content-Security-Policy':"default-src 'none'; frame-ancestors 'none'; base-uri 'none'",'X-Content-Type-Options':'nosniff'}
        if not PAT.fullmatch(nonce): return HTMLResponse('Unknown approval request',404,headers)
        key=digest(nonce); cookie_name='__Host-cloudov-approval'; cookie=req.cookies.get(cookie_name)
        if completing:
            if req.headers.get('sec-fetch-site')!='same-origin':
                return HTMLResponse('Open this link from the approval page',403,headers)
            target=provider.finish(nonce,cookie)
            if target:
                logger.info('Cloud consent accepted; redirecting to registered callback')
                r=RedirectResponse(target,status_code=302,headers=headers)
                r.delete_cookie(cookie_name,secure=True,httponly=True,samesite='lax')
                return r
        cookie_new=None
        with closing(provider.db()) as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute("SELECT body FROM state WHERE kind='pending' AND id=?",(key,)).fetchone()
            item=json.loads(row[0]) if row else None
            if not item or item['expires']<time.time(): return HTMLResponse('Request expired',403,headers)
            if not callback_ok(item['params']['redirect_uri']): return HTMLResponse('Unsupported callback',403,headers)
            if 'browser' not in item and not completing:
                cookie_new=rnd(); item['browser']=digest(cookie_new)
                db.execute("UPDATE state SET body=? WHERE kind='pending' AND id=?",(json.dumps(item),key)); db.commit()
        if not cookie_new and (not cookie or not secrets.compare_digest(item.get('browser',''),digest(cookie))):
            return HTMLResponse('Browser does not match',403,headers)
        label='Gemini Web'
        r=HTMLResponse('<html lang="zh-CN"><meta charset="utf-8"><title>OpenViking 关联</title><h1>关联 '+label+'</h1><p>这是申请编号，不是密码或授权码：'+html.escape(item['ref'])+'</p><p>等待本机管理员核对批准后，再点继续。</p><p><a href="/cloud-ov/continue/'+nonce+'">继续到 '+label+'</a></p></html>',headers=headers)
        if cookie_new: r.set_cookie(cookie_name,cookie_new,max_age=300,secure=True,httponly=True,samesite='lax',path='/')
        return r

    asgi=app.streamable_http_app()
    class StaticHeader:
        async def __call__(self,scope,receive,send):
            if scope['type']=='http' and scope['path']=='/cloud-ov/mcp':
                h=scope['headers']; key=[v for k,v in h if k==b'x-api-key']; auth=[v for k,v in h if k==b'authorization']
                if len(key)==1 and not auth:
                    scope=dict(scope,headers=[(k,v) for k,v in h if k!=b'x-api-key']+[(b'authorization',b'Bearer '+key[0])])
            await asgi(scope,receive,send)
    return StaticHeader()

if __name__=='__main__':
    os.umask(0o077); STATE.mkdir(parents=True,exist_ok=True,mode=0o700); STATE.chmod(0o700)
    provider=Provider(STATE/'auth.db',BASE)
    p=argparse.ArgumentParser(); p.add_argument('action',choices=['serve','enrol','approve','pending','issue','revoke']); p.add_argument('arg',nargs='?'); a=p.parse_args()
    if a.action=='serve':
        logging.basicConfig(level=logging.INFO)
        uvicorn.run(build(provider),host='127.0.0.1',port=PORT,access_log=False,proxy_headers=False)
    elif a.action=='enrol': provider.put('control','enrol',{'until':time.time()+300}); print('Gemini enrolment open for five minutes')
    elif a.action in ('approve','pending'):
        with closing(provider.db()) as db:
            db.execute('BEGIN IMMEDIATE')
            for key,body in db.execute("SELECT id,body FROM state WHERE kind='pending'").fetchall():
                x=json.loads(body)
                if x['expires']<=time.time() or not x.get('browser') or x.get('approved'): continue
                if a.action=='pending': print(x['ref'])
                elif x['ref']==a.arg:
                    x['approved']=True; db.execute("UPDATE state SET body=? WHERE kind='pending' AND id=?",(json.dumps(x),key)); db.commit(); print('Approved'); break
            else:
                if a.action=='approve': raise SystemExit('No matching live request')
    elif a.action=='issue':
        if a.arg not in ACTORS or provider.get('static',a.arg): raise SystemExit('Unknown actor or credential already active')
        key=rnd(); provider.put('static',a.arg,{'digest':digest(key)})
        fd=os.open(STATE/(a.arg+'.enrolment'),os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'w') as f: f.write(key)
        print('Credential written to owner-only enrolment file; not printed')
    elif a.action=='revoke':
        if a.arg in ACTORS: provider.remove('static',a.arg); print('Actor revoked')
        elif a.arg=='gemini-web':
            with closing(provider.db()) as db:
                db.execute("DELETE FROM state WHERE kind IN ('family','code','pending')"); db.commit(); print('Gemini grants revoked')
        else: raise SystemExit('Unknown actor')
