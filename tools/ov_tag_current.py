#!/usr/bin/python3
"""现行卡自动打标签（纯脚本，零 Token）。

规则：rules/、memories/entities/、memories/preferences/ 和画像三件里，开头没写停用的卡就是现行卡，
打 status=current；开头写了「历史卡 / 历史归档 / 已被取代 / 已归档」的摘掉标签。
不碰 历史/ 与 归档/ 目录，也不标考卷和评估集（里面是题目，会抢走真答案的位置）。
纯脚本，零 token。用法：ov-tag-current.py [--dry]；没变化不出声。
"""
import json, os, pathlib, re, subprocess, sys, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor

H = pathlib.Path.home()
BASE = pathlib.Path(os.environ.get('OV_DATA_BASE', H / 'data/viking/default/user/default'))
ROOT = 'viking://user/default/'
STOPPED = re.compile(r'(?m)^(>\s*\**\s*⚠️.*(历史卡|历史快照|历史归档|已被取代|已归档|不再维护)|#+ .*(历史归档|已归档|历史快照))')
SKIP = re.compile(r'(^|/)(历史|归档)(/|$)|历史[^/]*\.md$|召回考卷|固定评估集|/mem_[0-9a-f]+\.md$')
PRIVATE = re.compile('理财|健康|医疗|体检|就诊|证件|身份证|护照|银行卡|凭据|密码|密钥|健身|训练日志|体重|体脂')


def tagged():
    c = json.loads((H / '.openviking/ovcli.conf').read_text())
    q = urllib.parse.urlencode({'uri': ROOT, 'node_limit': 20000, 'level_limit': 12, 'tags': 'status=current'})
    r = urllib.request.Request(c['url'] + '/api/v1/fs/tree?' + q,
                               headers={'X-API-Key': c['api_key'], 'X-OpenViking-Actor-Peer': os.environ.get('OV_ACTOR_PEER', 'tagger')})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(r, timeout=60) as f:
        return set(re.findall(re.escape(ROOT) + r'([^"\s][^"]*\.md)"', json.dumps(json.load(f), ensure_ascii=False)))


def live(path):
    text = re.sub(r'(?m)^(project|writer|device|as-of|domain|version|scope):.*$', '', path.read_text(errors='replace'))
    return not STOPPED.search(text.strip()[:400])


def set_tag(rel, on):
    args = ['--tags', 'status=current', '--mode', 'append'] if on else ['--mode', 'clear']
    p = subprocess.run([str(H / '.local/bin/ov'), 'set-tags', ROOT + rel, *args], capture_output=True, text=True, timeout=120)
    return rel, p.returncode == 0


def main():
    dry = '--dry' in sys.argv
    files = [p for d in ('rules', 'memories/entities', 'memories/preferences') for p in (BASE / d).rglob('*.md')]
    files += [BASE / 'memories' / n for n in ('profile.md', 'identity.md', 'soul.md')]
    want = {str(p.relative_to(BASE)) for p in files
            if p.is_file() and not p.name.startswith('.') and not SKIP.search(str(p.relative_to(BASE))) and live(p)}
    min_cards = int(os.environ.get('OV_MIN_LIVE_CARDS', '5'))
    if len(want) < min_cards:
        print('🟡 现行标签：只认出 %d 张现行卡，明显不对，没有改动' % len(want))
        return 1
    have = tagged()
    add, drop = sorted(want - have), sorted(r for r in have - want if (BASE / r).exists())
    show = lambda xs: '、'.join(pathlib.Path(x).stem for x in xs if not PRIVATE.search(x))
    if dry:
        print('现行', len(want), '已标', len(have), '要加', len(add), '其中私域', sum(bool(PRIVATE.search(x)) for x in add), '要摘', len(drop))
        print('加：', show(add)); print('摘：', show(drop))
        return 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        res = list(pool.map(lambda x: set_tag(*x), [(r, True) for r in add] + [(r, False) for r in drop]))
    bad = [r for r, ok in res if not ok]
    if add or drop:
        print('现行标签：新标 %d 张、摘掉 %d 张、失败 %d 张，现行卡共 %d 张' % (len(add), len(drop), len(bad), len(want)))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
