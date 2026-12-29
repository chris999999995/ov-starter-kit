import base64, hashlib, json, logging, tempfile, unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest import mock
from starlette.testclient import TestClient
from mcp.types import CallToolResult, TextContent
import feishu_bridge
import gateway
from auth_provider import digest, rnd
from policy import STAGING

CARD='viking://user/default/memories/dispatch/TASK-20261129-01.md'
MAT='viking://user/default/memories/entities/客户项目/示例客户A内容运营项目.md'
PRIV='viking://user/default/memories/entities/项目/理财项目.md'
PEER='viking://user/default/peers/dsh/memories/entities/客户项目/.overview.md'
TASK='TASK-20261129-01'
RULE='viking://user/default/rules/01-协作方式.md'
PREFERENCE='viking://user/default/memories/preferences/owner/沟通.md'
ROOT='viking://user/default/memories/entities/客户项目/'
TOOLS={
    'list_context','get_context','get_task','read_material','search_work','list_skills','get_skill',
    'read_memory','write_memory','submit_skill','submit_receipt','read_doc','list_docs','put_artifact',
    'feishu_fetch','feishu_search','feishu_inspect','feishu_base_query','feishu_import','feishu_create_doc','feishu_update_doc',
}

logging.getLogger('httpx').setLevel(logging.WARNING)
logging.getLogger('mcp').setLevel(logging.WARNING)


class FakeOV:
    def __init__(self):
        self.files={CARD:'# 派工卡\n做三条选题\n',MAT:'# 项目卡\n示例客户A现状\n',RULE:'# 工作协作\n',
                    'viking://agent/skills/video-prompt-compiler/references/lark-base/GUIDE.md':'# Base 指南\n读表\n',
                    'viking://agent/skills/video-prompt-compiler/SKILL.md':'---\nname: video-prompt-compiler\nversion: 1.3.0\n---\n\n# 编译\n本地 {{ov_privacy:default:viking://~/privacy/x#/values/p}} 路径\n'}
        self.dirs={
            'viking://agent/skills/':[{'uri':'viking://agent/skills/video-prompt-compiler','isDir':True,'abstract':'name: video-prompt-compiler description: 批量编译短视频提示词。'},
                                      {'uri':'viking://agent/skills/.skill-history','isDir':True,'abstract':'history'}],
            'viking://user/default/skills/':[{'uri':'viking://user/default/skills/G3-WA-pitfalls','isDir':True,'abstract':'name: G3-WA-pitfalls description: WhatsApp 踩坑手册。'}]}
        self.current=[]
        self.find=[{'uri':PEER,'abstract':'旧 peers 笔记'},{'uri':PRIV,'abstract':'理财持仓'},
                   {'uri':MAT,'abstract':'# 项目卡\n示例客户A现状'},{'uri':CARD,'abstract':'# 派工卡\n做三条选题'}]
    def __call__(self,*args):
        if args[0]=='read':
            if args[-2:]==('-o','json'):
                if args[1] not in self.files:
                    raise gateway.MissingDocument('Document not found')
                return json.dumps({'ok':True,'result':self.files[args[1]]})
            return self.files.get(args[1],'').strip()
        if args[0]=='ls':
            return json.dumps({'result':self.dirs.get(args[1],[])})
        if args[0]=='find':
            return json.dumps({'result':{'memories':self.current if '--tags' in args else self.find}})
        if args[0]=='write':
            uri=args[1]; src=args[args.index('--from-file')+1]
            mode=args[args.index('--mode')+1]
            if mode=='create' and uri in self.files:
                raise AssertionError('Create must not replace an existing file')
            self.files[uri]=Path(src).read_text()
            return json.dumps({'result':{'uri':uri}})
        raise AssertionError(args)

    def conditional_write(self,uri,body,existing):
        if self.files.get(uri)!=existing:
            raise ValueError('Target changed during write')
        self.files[uri]=body


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.td=tempfile.TemporaryDirectory()
        td=Path(self.td.name)
        self.home=td
        self.documents=td/'Documents'
        self.documents.mkdir()
        (td/'manifest.json').write_text(json.dumps({
            'context':{'rules':'viking://user/default/rules/09-云端Agent协同规则.md'},
            'work':{'projects':'viking://user/default/memories/cloud-agent-safe/工作入口.md'},
            'tasks':{'TASK-20261129-01':{'project':'projects','title':'示例客户A选题','card':CARD,'materials':{'card':MAT}},
                     'TASK-20261129-02':{'project':'projects','title':'违规卡','card':PRIV,'materials':{}}}},ensure_ascii=False))
        self.fake=FakeOV()
        self.patches=[mock.patch.object(gateway,'MANIFEST',td/'manifest.json'),
                      mock.patch.object(gateway,'ov',self.fake),
                      mock.patch.object(gateway,'write_ov_memory',self.fake.conditional_write),
                      mock.patch.object(gateway,'HOME',td),mock.patch.object(gateway,'STATE',td)]
        for p in self.patches: p.start()
        self.provider=gateway.Provider(td/'auth.db',gateway.BASE)
        self.key=rnd(); self.provider.put('static','muse',{'digest':digest(self.key)})
        self.client=TestClient(gateway.build(self.provider),base_url=gateway.BASE)
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None,None,None)
        for p in self.patches: p.stop()
        self.td.cleanup()

    def call(self,tool,**arguments):
        return self.rpc('tools/call',{'name':tool,'arguments':arguments})

    def rpc(self,method,params,headers=None):
        auth={'X-API-Key':self.key} if headers is None else headers
        r=self.client.post('/cloud-ov/mcp',headers={**auth,'Accept':'application/json, text/event-stream'},
                           json={'jsonrpc':'2.0','id':1,'method':method,'params':params})
        self.assertEqual(r.status_code,200)
        return r.json()['result']

    @staticmethod
    def data(result):
        text=result['content'][0]['text']
        try:
            return json.loads(text)
        except ValueError:
            return text

    def test_task_list_hides_private_cards(self):
        out=self.data(self.call('list_context'))
        self.assertEqual([t['task_id'] for t in out['tasks']],['TASK-20261129-01'])

    def test_get_task_and_material(self):
        out=self.data(self.call('get_task',task_id='TASK-20261129-01'))
        self.assertIn('做三条选题',out['card'])
        self.assertEqual(out['materials'],[{'key':'card','title':'示例客户A内容运营项目.md'}])
        mat=self.data(self.call('read_material',task_id='TASK-20261129-01',key='card'))
        self.assertIn('示例客户A',mat)
        for args in ({'task_id':'TASK-20261129-02'},{'task_id':'TASK-20261129-03'}):
            self.assertTrue(self.call('get_task',**args).get('isError'))

    def test_search_drops_private_and_peer_paths(self):
        items=self.data(self.call('search_work',query='示例客户A'))['results']
        self.assertEqual([i['uri'] for i in items],[MAT,CARD])
        self.assertEqual({i['kind'] for i in items},{'card','dispatch'})

    def test_search_includes_rules_and_preferences_and_caps_at_twenty(self):
        self.fake.find=[
            {'uri':RULE,'abstract':'协作方式'},
            {'uri':PREFERENCE,'abstract':'工作沟通偏好'},
            {'uri':ROOT+'泄漏测试.md','abstract':'{{ov_privacy:fixture}}'},
            *[{'uri':ROOT+f'第{i}个项目.md','abstract':'项目说明'} for i in range(24)],
        ]
        with mock.patch.object(gateway,'ov',wraps=self.fake) as ov:
            result=self.data(self.call('search_work',query='协作'))['results']
        self.assertEqual(ov.call_count,3)
        ov.assert_any_call('find','协作','-n','60','-o','json')
        ov.assert_any_call('find','协作','-n','15','--tags','status=current','-u','viking://user/default/rules','-o','json')
        self.assertEqual(len(result),20)
        self.assertEqual([item['kind'] for item in result[:2]],['rule','preference'])
        self.assertFalse(any('泄漏测试' in item['uri'] for item in result))

    def test_search_work_puts_current_cards_first(self):
        self.fake.find=[{'uri':ROOT+'旧卡.md','abstract':'旧说法','score':0.99},{'uri':ROOT+'现行.md','abstract':'新说法','score':0.8}]
        self.fake.current=[{'uri':ROOT+'现行.md','abstract':'新说法','score':0.8}]
        result=self.data(self.call('search_work',query='进度'))['results']
        self.assertEqual([(x['uri'].rsplit('/',1)[-1],x['current']) for x in result],[('现行.md',True),('旧卡.md',False)])

    def test_read_doc_boundaries_and_character_limit(self):
        self.assertEqual(self.data(self.call('read_doc',uri=RULE)),self.fake.files[RULE])
        self.fake.files[MAT]='中'*64000
        self.assertEqual(len(self.data(self.call('read_doc',uri=MAT))),64000)
        for text in ('中'*64001,'正文中含有 {{ov_privacy:fixture}}'):
            self.fake.files[MAT]=text
            self.assertTrue(self.call('read_doc',uri=MAT).get('isError'))
        for uri in (PRIV,PEER,ROOT+'力量训练计划.md',ROOT+'../x.md'):
            self.assertTrue(self.call('read_doc',uri=uri).get('isError'))

    def test_list_docs_returns_only_immediate_visible_names(self):
        public_dir=ROOT+'财务流水'
        self.fake.dirs[ROOT]=[
            {'uri':MAT,'isDir':False,'abstract':'Internal metadata should stay out of listing'},
            {'uri':public_dir,'isDir':True},
            {'uri':ROOT+'健身','isDir':True},
            {'uri':ROOT+'力量训练计划.md','isDir':False},
            {'uri':ROOT+'.overview.md','isDir':False},
            {'uri':ROOT+'财务流水/记录.md','isDir':False},
            {'uri':PEER,'isDir':False},
        ]
        result=self.data(self.call('list_docs',prefix=ROOT.rstrip('/')))
        self.assertEqual(result,{'prefix':ROOT,'entries':[
            {'uri':MAT,'is_dir':False},{'uri':public_dir,'is_dir':True},
        ]})
        for prefix in (ROOT+'健身/',ROOT+'../',STAGING,'viking://user/default/'):
            self.assertTrue(self.call('list_docs',prefix=prefix).get('isError'))

    def test_receipt_accepts_alias_and_rejects_links(self):
        ok=self.data(self.call('submit_receipt',task_id='TASK-20261129-01',summary='三条选题已交',artifact='archive:example-20261129-x'))
        self.assertEqual(ok['artifact'],'archive:example-20261129-x')
        self.assertTrue(self.call('submit_receipt',task_id='TASK-20261129-01',summary='x',artifact='https://example.com/a').get('isError'))
        self.assertTrue(self.call('submit_receipt',task_id='TASK-20261129-01',summary='x',artifact='/Users/owner/x.md').get('isError'))
        self.assertTrue(self.call('submit_receipt',task_id='TASK-20261129-01',summary='x',artifact='drive:1AbCdEfGhIjKlMnOpQrStUv').get('isError'))

    def test_skills_listed_and_read_without_private_tokens(self):
        listed=self.data(self.call('list_skills'))['skills']
        self.assertEqual({s['name'] for s in listed},{'video-prompt-compiler','G3-WA-pitfalls'})
        text=self.data(self.call('get_skill',name='video-prompt-compiler'))
        self.assertIn('批量' if False else '# 编译',text)
        self.assertNotIn('ov_privacy',text)
        self.assertTrue(self.call('get_skill',name='../../etc/passwd').get('isError'))
        self.assertTrue(self.call('get_skill',name='missing-skill').get('isError'))

    def test_skill_subdocuments_and_dedupe(self):
        text=self.data(self.call('get_skill',name='video-prompt-compiler',path='references/lark-base/GUIDE.md'))
        self.assertIn('Base 指南',text)
        for bad in ('../SKILL.md','references/../../x.md','.skill-history/x.md','references/a.py','/etc/passwd','references/.abstract.md'):
            self.assertTrue(self.call('get_skill',name='video-prompt-compiler',path=bad).get('isError'),bad)
        self.assertTrue(self.call('get_skill',name='video-prompt-compiler',path='references/missing.md').get('isError'))
        self.fake.dirs['viking://user/default/skills/'].append({'uri':'viking://user/default/skills/video-prompt-compiler','isDir':True,'abstract':'dup'})
        names=[s['name'] for s in self.data(self.call('list_skills'))['skills']]
        self.assertEqual(len(names),len(set(names)))

    def test_submit_skill_lands_in_review_inbox(self):
        out=self.data(self.call('submit_skill',name='nairaland-login',description='Nairaland 登录墙处理',content='第一步先清 cookie，第二步换 profile，仍失败就停下报告。'))
        self.assertTrue(out['uri'].startswith('viking://user/default/memories/skills-inbox/muse/'),out)
        self.assertEqual(out['status'],'待 Hermes 审阅')
        self.assertIn('## 正文',self.fake.files[out['uri']])
        self.assertTrue(self.call('submit_skill',name='bad name',description='d',content='足够长的正文内容用于测试校验逻辑').get('isError'))
        self.assertTrue(self.call('submit_skill',name='leaky',description='d',content='api_key: abcdefghijklmnop 记在这里').get('isError'))


    def test_write_and_read_memory_with_guardrails(self):
        uri=ROOT+'示例客户A/muse_财务流水.md'
        body='writer: muse\ndevice: cloud-gateway\n\n# Muse 测试能力卡\n正文内容足够二十个字符用于校验。'
        out=self.data(self.call('write_memory',uri=uri,content=body))
        self.assertEqual(out['uri'],uri)
        self.assertTrue(out['verified'])
        self.assertFalse(out['overwritten'])
        got=self.data(self.call('read_memory',uri=uri))
        self.assertEqual(got.strip(),body.strip())

        self.assertTrue(self.call('write_memory',uri=uri,content=body+'\n第二行补充说明内容足够长').get('isError'))

        body2=body+'\n补充第二段内容，测试覆盖本人卡片。'
        out2=self.data(self.call('write_memory',uri=uri,content=body2,overwrite=True))
        self.assertTrue(out2['overwritten'])
        self.assertEqual(self.data(self.call('read_memory',uri=uri)).strip(),body2.strip())

        other='viking://user/default/memories/entities/工具/gemini_云端作图与视频能力边界.md'
        self.fake.files[other]='writer: gemini\ndevice: Laptop\n\n# Gemini 边界\n原始内容。'
        self.assertTrue(self.call('write_memory',uri=other,content=body2,overwrite=True).get('isError'))
        self.assertIn('writer: gemini',self.fake.files[other])
        self.fake.files[other]+='\nwriter: muse'
        self.assertTrue(self.call('write_memory',uri=other,content=body2,overwrite=True).get('isError'))
        for new_uri in (STAGING+'示例客户A/成果/回执.md',
                        'viking://user/default/memories/events/2026/11/29/muse-回执.md'):
            self.assertTrue(self.data(self.call('write_memory',uri=new_uri,content=body))['verified'])
            self.assertEqual(self.data(self.call('read_memory',uri=new_uri)).strip(),body.strip())

        self.assertTrue(self.call('write_memory',uri='viking://user/default/rules/00-索引.md',content=body).get('isError'))
        self.assertTrue(self.call('read_memory',uri='viking://user/default/rules/00-索引.md').get('isError'))
        self.assertTrue(self.call('write_memory',uri='viking://user/default/memories/events/leak.md',content='writer: muse\napi_key: secret123456789012345').get('isError'))

        r=self.client.post('/cloud-ov/mcp',headers={'X-API-Key':self.key,'Accept':'application/json, text/event-stream'},
                           json={'jsonrpc':'2.0','id':2,'method':'tools/list','params':{}})
        tools={t['name']:t for t in r.json()['result']['tools']}
        self.assertFalse(tools['write_memory']['annotations']['destructiveHint'])
        self.assertFalse(tools['read_memory']['annotations']['destructiveHint'])
        self.assertTrue(tools['read_memory']['annotations']['readOnlyHint'])

    def test_memory_write_fails_closed_when_existing_read_fails(self):
        with mock.patch.object(gateway,'ov',side_effect=RuntimeError('OV read failed')) as ov:
            result=self.call('write_memory',uri=MAT,content='writer: muse\n'+('测试内容'*9),overwrite=True)
        self.assertTrue(result.get('isError'))
        ov.assert_called_once_with('read',MAT,'-o','json')

    def test_conditional_write_rejects_a_concurrent_change(self):
        self.fake.files[MAT]='writer: muse\noriginal work card'
        def concurrent_write(uri,body,existing):
            self.fake.files[uri]='writer: claude-code\nconcurrent work card'
            self.fake.conditional_write(uri,body,existing)
        with mock.patch.object(gateway,'write_ov_memory',side_effect=concurrent_write):
            self.assertTrue(self.call('write_memory',uri=MAT,content='writer: muse\nupdated work card',
                                      overwrite=True).get('isError'))
        self.assertEqual(self.fake.files[MAT],'writer: claude-code\nconcurrent work card')

    def test_gemini_has_the_same_tools_as_muse_and_unknown_actor_has_none(self):
        muse=self.rpc('tools/list',{})['tools']
        self.assertEqual({tool['name'] for tool in muse},TOOLS)
        gemini=self.provider.issue('test-google')
        auth={'Authorization':'Bearer '+gemini.access_token}
        listing=self.rpc('tools/list',{},auth)['tools']
        self.assertEqual({tool['name'] for tool in listing},TOOLS)
        base='viking://user/default/memories/events/2026/12/12/'
        def gemini_write(name,writer,**extra):
            return self.rpc('tools/call',{'name':'write_memory','arguments':{'uri':base+name,
                'content':f'writer: {writer}\n\n结论: 已开工，这是一张足够长的测试回执。',**extra}},auth)
        self.assertFalse(gemini_write('task-20261212-04-gemini-开工.md','gemini').get('isError'))
        self.assertFalse(gemini_write('task-20261212-04-gemini-开工.md','gemini',overwrite=True).get('isError'))
        self.fake.files[base+'other.md']='writer: muse\n\n别人的卡。'
        self.assertTrue(gemini_write('other.md','gemini',overwrite=True).get('isError'))
        stranger=self.provider.issue('test-google',subject='grok-a')
        r=self.client.post('/cloud-ov/mcp',headers={'Authorization':'Bearer '+stranger.access_token,
            'Accept':'application/json, text/event-stream'},json={'jsonrpc':'2.0','id':1,'method':'tools/list','params':{}})
        self.assertEqual(r.status_code,401)
        self.assertTrue(self.call('feishu_docs_update',doc='sample').get('isError'))
        self.assertTrue(self.call('im',content='sample').get('isError'))

    def put(self,filename='成果.txt',payload=b'report',task_id=TASK):
        return self.call('put_artifact',task_id=task_id,filename=filename,
                         content_base64=base64.b64encode(payload).decode('ascii'))

    def test_put_artifact_checks_registration_names_no_overwrite_and_digest(self):
        payload=b'0'*80000
        saved=self.data(self.put(payload=payload))
        p=self.documents/saved['path']
        self.assertEqual(saved,{
            'path':f'00-收件箱/{TASK}/成果.txt','bytes':len(payload),'sha256':hashlib.sha256(payload).hexdigest(),
        })
        self.assertEqual(p.read_bytes(),payload)
        self.assertTrue(self.put(payload=b'other').get('isError'))
        self.assertEqual(p.read_bytes(),payload)
        for bad in ('../bad.txt','x/1.txt','x\\1.txt','.hidden','x..txt'):
            self.assertTrue(self.put(filename=bad).get('isError'))
        self.assertTrue(self.put(task_id='TASK-20261129-99').get('isError'))
        self.assertTrue(self.call('put_artifact',task_id=TASK,filename='bad.txt',content_base64='?').get('isError'))
        self.assertEqual({item.name for item in p.parent.iterdir()},{'成果.txt'})

    def test_put_artifact_uses_registered_archive_and_rejects_archive_escape(self):
        manifest=gateway.manifest()
        archive=self.documents/'工作项目'/'既有项目'/'01-派工交付'/TASK
        manifest['tasks'][TASK]['archive_dir']=f'~/Documents/工作项目/既有项目/01-派工交付/{TASK}'
        gateway.MANIFEST.write_text(json.dumps(manifest))
        self.assertTrue(self.put().get('isError'))
        archive.parent.parent.mkdir(parents=True)
        self.assertEqual(self.data(self.put())['path'],f'工作项目/既有项目/01-派工交付/{TASK}/成果.txt')
        self.assertEqual((archive/'成果.txt').read_bytes(),b'report')
        outside=self.home/'outside'
        outside.mkdir()
        (archive.parent/'TASK-20261129-03').symlink_to(outside,target_is_directory=True)
        manifest['tasks']['TASK-20261129-03']={**manifest['tasks'][TASK],
                                              'archive_dir':str(archive.parent/'TASK-20261129-03')}
        gateway.MANIFEST.write_text(json.dumps(manifest))
        self.assertTrue(self.put(task_id='TASK-20261129-03').get('isError'))
        self.assertEqual(list(outside.iterdir()),[])

    def test_feishu_import_and_base_use_narrow_allowlists(self):
        expected=self.documents/self.data(self.put())['path']
        (expected.parent/'existing.txt').write_text('preexisting local file')
        response=CallToolResult(content=[TextContent(type='text',text='ok')])
        with mock.patch.object(gateway,'call_feishu',return_value=response) as call:
            self.assertEqual(self.data(self.call('feishu_import',task_id=TASK,filename=expected.name)),'ok')
            self.assertEqual(call.await_args.args,(self.home,'feishu_import'))
            self.assertEqual(call.await_args.kwargs['file_path'],str(expected))
            for args in ({'filename':'existing.txt'},{'filename':'../成果.txt'},
                         {'filename':expected.name,'file_path':'/arbitrary/path'}):
                self.assertTrue(self.call('feishu_import',task_id=TASK,**args).get('isError'))
            expected.write_text('changed since upload')
            self.assertTrue(self.call('feishu_import',task_id=TASK,filename=expected.name).get('isError'))
            self.assertTrue(self.call('feishu_base_query',action='record_delete').get('isError'))
            self.assertTrue(self.call('feishu_base_query',action='record_list',filter_json=' @file').get('isError'))
            self.assertEqual(call.await_count,1)
            self.assertEqual(self.data(self.call('feishu_base_query',action='record_list',fields=['fld1'])),'ok')
            self.assertEqual(call.await_args.kwargs['fields'],['fld1'])

    def test_feishu_channel_protocol_and_offline_response(self):
        keyfile=self.home/'.local/share/feishu-mcp/api_key'
        keyfile.parent.mkdir(parents=True)
        keyfile.write_text('synthetic-test-value\n')
        @asynccontextmanager
        async def unavailable(*args,**kwargs):
            raise OSError('Offline')
            yield
        with mock.patch.object(feishu_bridge,'streamablehttp_client',unavailable):
            offline=self.call('feishu_search',query='客户案例')
        self.assertTrue(offline.get('isError'))
        self.assertEqual(self.data(offline),'飞书通道暂不可用，请稍后')

        @asynccontextmanager
        async def channel(url,**kwargs):
            self.assertEqual(url,'http://127.0.0.1:1934/mcp')
            self.assertEqual(kwargs['headers'],{'X-API-Key':'synthetic-test-value'})
            yield 'read','write',None
        session=mock.AsyncMock()
        session.call_tool.return_value=CallToolResult(
            content=[TextContent(type='text',text='客户案例')],structuredContent={'title':'客户案例'},
        )
        with mock.patch.object(feishu_bridge,'streamablehttp_client',channel), \
             mock.patch.object(feishu_bridge,'ClientSession') as client_session:
            client_session.return_value.__aenter__.return_value=session
            self.assertEqual(self.data(self.call('feishu_fetch',doc='test-doc',scope='full')),'客户案例')
            session.initialize.assert_awaited_once()
            self.assertEqual(session.call_tool.await_args.args,('feishu_docs_fetch',{'doc':'test-doc','scope':'full'}))
            session.call_tool.return_value=CallToolResult(
                content=[TextContent(type='text',text='fixture')],structuredContent={'title':'健身训练日志'},
            )
            self.assertTrue(self.call('feishu_inspect',url='https://example.test/docs/test-doc').get('isError'))


class FeishuPrivacyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home=Path(self.enterContext(tempfile.TemporaryDirectory()))
        keyfile=self.home/'.local/share/feishu-mcp/api_key'
        keyfile.parent.mkdir(parents=True)
        keyfile.write_text('synthetic-test-value\n')

        @asynccontextmanager
        async def channel(*args, **kwargs):
            yield 'read', 'write', None

        self.session=mock.AsyncMock()
        self.enterContext(mock.patch.object(feishu_bridge,'streamablehttp_client',channel))
        client=self.enterContext(mock.patch.object(feishu_bridge,'ClientSession'))
        client.return_value.__aenter__.return_value=self.session

    def respond(self,payload,structured=True):
        self.session.call_tool.return_value=CallToolResult(
            structuredContent=payload if structured else None,
            content=[TextContent(type='text',text=json.dumps(payload,ensure_ascii=False))],
        )

    async def test_search_keeps_work_results_with_icon_metadata(self):
        row={'result_meta':{'title':'出口退税','icon_info':'{"token":"fixture","title":"健身"}'}}
        self.respond({'ok':True,'data':{'results':[row]}})
        result=await feishu_bridge.call_feishu(self.home,'feishu_search',query='出口退税')
        expected={'ok':True,'data':{'results':[row],'filtered':0}}
        self.assertEqual(result.structuredContent,expected)
        self.assertEqual(json.loads(result.content[0].text),expected)

    async def test_search_removes_only_private_titles_from_both_result_forms(self):
        work={'result_meta':{'title':'Token 化业务说明'}}
        private={'result_meta':{'title_highlighted':'健<h>身</h>训练日志'}}
        self.respond({'ok':True,'data':{'results':[private,work],'has_more':True}})
        result=await feishu_bridge.call_feishu(self.home,'feishu_search',query='日志')
        expected={'ok':True,'data':{'results':[work],'has_more':True,'filtered':1}}
        self.assertEqual(result.structuredContent,expected)
        self.assertEqual(json.loads(result.content[0].text),expected)

    async def test_fetch_allows_normal_title_and_private_words_in_body(self):
        payload={'ok':True,'data':{'document':{
            'doc_title':'财税工作摘要','markdown':'现金流健康与每日体检',
            'content':[{'title':'每日体检'}],
        }}}
        self.respond(payload)
        result=await feishu_bridge.call_feishu(self.home,'feishu_fetch',doc='test-doc')
        self.assertEqual(result.structuredContent,payload)
        self.assertEqual(json.loads(result.content[0].text),payload)

    async def test_fetch_rejects_private_title_in_text_only_response(self):
        self.respond({'ok':True,'data':{'document':{'title':'理财笔记','markdown':'工作摘要'}}},structured=False)
        with self.assertRaisesRegex(ValueError,'飞书返回含私域内容'):
            await feishu_bridge.call_feishu(self.home,'feishu_fetch',doc='test-doc')

    async def test_search_rejects_private_query_before_sending(self):
        with self.assertRaisesRegex(ValueError,'飞书请求含私域内容'):
            await feishu_bridge.call_feishu(self.home,'feishu_search',query='健身')
        self.session.initialize.assert_not_awaited()
        self.session.call_tool.assert_not_awaited()

    async def test_base_ignores_structured_arguments_and_checks_returned_title(self):
        arguments={'action':'record_list','base_token':'理财','table':'健身','view':'体检',
                   'record_ids':['健康'],'fields':['密码'],'url':'https://example.test/健身',
                   'filter_json':'{"value":"体检"}','sort_json':'{"field":"密码"}','dsl':'{"query":"健康"}'}
        self.respond({'ok':True,'data':{'table_name':'财税台账'}})
        await feishu_bridge.call_feishu(self.home,'feishu_base_query',**arguments)
        self.assertEqual(self.session.call_tool.await_args.args,('feishu_base_query',arguments))
        self.respond({'ok':True,'data':{'base_name':'我的密钥清单'}})
        with self.assertRaisesRegex(ValueError,'飞书返回含私域内容'):
            await feishu_bridge.call_feishu(self.home,'feishu_base_query',**arguments)


if __name__=='__main__':
    unittest.main()
