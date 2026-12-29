import unittest
from policy import writable_memory_uri, allowed_uri, valid_task, lookup, task_entry, task_materials, artifact_allowed, DISPATCH, SAFE, STAGING

class PolicyTests(unittest.TestCase):
    def test_published_work_paths_are_readable(self):
        for s in ('viking://user/default/rules/01-协作方式.md',
                  'viking://user/default/rules/09-云端Agent协同规则.md',
                  'viking://user/default/memories/entities/项目/示例项目B.md',
                  'viking://user/default/memories/entities/客户项目/示例客户A内容运营项目.md',
                  'viking://user/default/memories/events/2026/11/28/x-hermes-0930.md',
                  'viking://user/default/memories/preferences/owner/沟通与术语.md',
                  DISPATCH+'TASK-20261129-01.md',
                  SAFE+'基本背景.md'):
            self.assertTrue(allowed_uri(s),s)

    def test_private_and_foreign_paths_fail_closed(self):
        for s in ('viking://user/default/memories/profile.md',
                  'viking://user/default/memories/entities/项目/理财项目.md',
                  'viking://user/default/memories/entities/项目/健身项目.md',
                  'viking://user/default/peers/dsh/memories/entities/客户项目/.overview.md',
                  'viking://user/default/peers/grok/memories/x.md',
                  'viking://user/default/sessions/2026/x.md',
                  'viking://user/otheruser/memories/anything.md',
                  'viking://user/default/memories/cloud-agent-safe/../profile.md',
                  'viking://user/default/memories/cloud-agent-safe/%2e%2e.md',
                  'viking://user/default/memories/entities/项目/示例项目B.md ',
                  'https://example.com/a.md'):
            self.assertFalse(allowed_uri(s),s)

    def test_business_and_fitness_path_examples(self):
        root='viking://user/default/memories/entities/客户项目/'
        for name in ('示例客户A-财务流水梳理.md','直播训练营方案.md','员工培训计划.md'):
            self.assertTrue(allowed_uri(root+name),name)
        for name in ('理财项目.md','健身训练日志.md','力量训练计划.md','体检报告.md','凭据.md','Workout.md'):
            self.assertFalse(allowed_uri(root+name),name)
        self.assertFalse(allowed_uri(SAFE+'健身训练日志.md'))
        self.assertTrue(allowed_uri(SAFE+'客户项目/业务资料.md'))

    def test_lookup_accepts_only_published_keys(self):
        p={'work':{'projects':SAFE+'工作入口.md'},'context':{'rules':'viking://user/default/rules/09-云端Agent协同规则.md'}}
        self.assertEqual(lookup(p,'rules'),p['context']['rules'])
        self.assertEqual(lookup(p,'projects'),p['work']['projects'])
        for s in ('profile','../rules','projects/','otheruser','私密','RAW'):
            self.assertIsNone(lookup(p,s),s)

    def test_task_entry_requires_published_card(self):
        m={'tasks':{'TASK-20261129-01':{'project':'p','card':DISPATCH+'TASK-20261129-01.md','materials':{'a':'viking://user/default/memories/entities/项目/理财项目.md'}},
                    'TASK-20261129-02':{'project':'p','card':'viking://user/default/memories/profile.md'}}}
        self.assertIsNotNone(task_entry(m,'TASK-20261129-01'))
        self.assertEqual(task_materials(m,'TASK-20261129-01'),[])
        self.assertIsNone(task_entry(m,'TASK-20261129-02'))
        self.assertIsNone(task_entry(m,'TASK-20261129-99'))

    def test_task_id_rejects_traversal_and_fake_date(self):
        self.assertTrue(valid_task('TASK-20261128-01'))
        for s in ('../../x','TASK-20260230-01','TASK-20261128-01\n','task-20261128-01','TASK-20261128-001'):
            self.assertFalse(valid_task(s),s)

    def test_artifact_is_bound_to_client_capability(self):
        for s in ('archive:example-20261129-report',''):
            self.assertTrue(artifact_allowed(s,'muse'),s)
        self.assertFalse(artifact_allowed('archive:example-20261129-report','grok-a'))
        self.assertTrue(artifact_allowed('drive:1AbCdEfGhIjKlMnOpQrStUv','gemini-web'))
        self.assertFalse(artifact_allowed('drive:1AbCdEfGhIjKlMnOpQrStUv','muse'))
        self.assertTrue(artifact_allowed('archive:example-x','gemini-web'))
        self.assertFalse(artifact_allowed('archive:example-x',''))
        for s in ('https://drive.google.com/x','/Users/owner/a.md','archive:a/b','archive:../x',
                  'drive:1AbCdEfGhIjKlMnOpQrStUv ','file:///x','archive:a b','archive:x@y'):
            self.assertFalse(artifact_allowed(s,'muse'),s)
            self.assertFalse(artifact_allowed(s,'gemini-web'),s)

    def test_writable_memory_uri_boundary(self):
        self.assertTrue(writable_memory_uri('viking://user/default/memories/entities/工具/muse_云端作图与视频能力边界.md'))
        self.assertTrue(writable_memory_uri('viking://user/default/memories/entities/客户项目/示例客户A/财务流水.md'))
        self.assertTrue(writable_memory_uri('viking://user/default/memories/events/2026/12/04/muse-smoke.md'))
        self.assertTrue(writable_memory_uri(STAGING+'项目/子项/测试.md'))
        self.assertTrue(writable_memory_uri(STAGING+'项目/子项/测试.md','gemini-web'))
        self.assertFalse(writable_memory_uri(STAGING+'项目/子项/测试.md','grok-a'))
        self.assertFalse(writable_memory_uri('viking://user/default/memories/entities/理财/账户.md','gemini-web'))
        for bad in (
            'viking://user/default/rules/00-索引.md',
            'viking://user/default/memories/profile.md',
            'viking://user/default/memories/entities/客户项目/a/b/c.md',
            'viking://user/default/memories/entities/工具/.overview.md',
            'viking://user/default/memories/entities/工具/理财工具.md',
            'viking://user/default/memories/entities/工具/../profile.md',
            'viking://user/default/memories/events/a/b/c/d/e.md',
            'viking://user/default/peers/dsh/memories/events/a.md',
            STAGING+'a/b/c/d.md',
        ):
            self.assertFalse(writable_memory_uri(bad), bad)


if __name__=='__main__':
    unittest.main()
