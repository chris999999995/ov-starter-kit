#!/usr/bin/python3
"""OV 本机入口（跨网容错代理 + 本地只读副本）。

随身设备上所有客户端（Claude、Antigravity、Codex、ov 命令）统一连 http://127.0.0.1:1933，由它转给常驻主机上的 OV。
正本只在常驻主机一份，这里只做五件事：
1. 读：先问正本，READ_DEADLINE 秒没回就先给本机副本，并注明同步时间；晚到的正本会更新副本。
2. 搜：没指定范围的搜索默认只搜现行卡（status=current），另附最近 7 天的新记录（刚定的事常常还没写进现行卡）；指定了 target_uri/tags 的原样转发。
3. 断线：读类隔几秒换连接再问，谁先回用谁；搜索连不上时用副本做关键词搜索，并注明；写类先等连通、只发一次。
4. 同步：每 SYNC_EVERY 秒按修改时间拉有变化的现行卡、规则、偏好和最近 7 天的记录，私域文件不进副本。
5. 官方插件：每条消息自动带的记忆只取现行卡，另附这个 Agent 自己记过的几条；自动记录的会话先立规矩，
   只准写进 peers/<Agent>/，不碰规则、现行卡和偏好。
副本只在带正确密钥时给出；只监听 127.0.0.1。换掉它：把各客户端地址改回主机地址即可。
状态：curl -s http://127.0.0.1:1933/door/status
"""
import datetime, gzip, hmac, http.client, json, math, os, pathlib, queue, re, sys, threading, time, urllib.parse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOME = pathlib.Path(os.environ.get('OV_DOOR_HOME', pathlib.Path.home() / '.local/share/ov-door'))
CONF = pathlib.Path(os.environ.get('OV_DOOR_CONF', pathlib.Path.home() / '.openviking/ovcli.conf'))
UPSTREAM = os.environ.get('OV_DOOR_UPSTREAM', '127.0.0.1:1933')
NEAR = os.environ.get('OV_DOOR_NEAR', '127.0.0.1:1943')  # 主机侧压缩代理 ov_near.py；未开则自动直连 UPSTREAM
PORT = int(os.environ.get('OV_DOOR_PORT', '1933'))
READ_DEADLINE = float(os.environ.get('OV_DOOR_READ_DEADLINE', '2'))
SEARCH_DEADLINE = float(os.environ.get('OV_DOOR_SEARCH_DEADLINE', '10'))
SYNC_EVERY = float(os.environ.get('OV_DOOR_SYNC_EVERY', '180'))
RECALL_DEADLINE = float(os.environ.get('OV_DOOR_RECALL_DEADLINE', '3'))
RECALL_SCORE = float(os.environ.get('OV_DOOR_RECALL_SCORE', '0.77'))
RECALL_GAP = 5
TROUBLE_AFTER = float(os.environ.get('OV_DOOR_TROUBLE_AFTER', '10'))  # 分钟
RETRY_BUDGET = float(os.environ.get('OV_DOOR_RETRY_BUDGET', '100'))
DELAYS = [1, 2, 4, 8, 15]
ASK_AGAIN = (0, 4, 15, 35, 65)  # 读类：第几秒还没回就换新连接再问一次，谁先回用谁
IDLE, IDLE_MAX, NEAR_BAD = [], 45, [0.0]
# 限制并发请求，避免排队。
# 所以在本机排队：同时最多 LANES 个上线路，重复询问整个入口同时只许一个，有结果就掐掉其余的。
LANES, AGAIN = threading.BoundedSemaphore(4), threading.BoundedSemaphore(1)
ROOT = 'viking://user/default/'
DIRS = ('rules', 'memories/entities', 'memories/preferences')
TOP = ('profile.md', 'identity.md', 'soul.md')
CURRENT = {'target_uri': [ROOT + 'rules', ROOT + 'memories'], 'tags': ['status=current']}
EVENTS = ROOT + 'memories/events'
CAPTURE = re.compile(r'/api/v1/sessions/(cc-[\w.%-]+)/messages(?:/batch)?')  # 官方插件的 Claude Code 会话
FENCE = {'self': {'enabled': False}, 'peer': {'enabled': True}, 'memory_types': ['entities', 'events', 'preferences']}
FENCED, SHOWN = set(), {}
RECENT_DAYS, RECENT_SCORE = 7, 0.76
PRIVATE = re.compile('(?i)fitness|workout|gym|理财|健康|医疗|体检|就诊|证件|身份证|护照|银行卡|凭据|密码|密钥|健身|训练日志|体重|体脂')
READ_TOOLS = {'read', 'find', 'search', 'glob', 'grep', 'list', 'tree', 'health', 'get_acl', 'list_groups',
              'list_users', 'list_watches', 'privacy_tree', 'privacy_resolve', 'rule_search', 'session_history',
              'find_mcp_tools', 'download'}
SCOPED = ('target_uri', 'tags', 'filter', 'context_type', 'session_id', 'search_as_item', 'image')
HOP = {'connection', 'keep-alive', 'transfer-encoding', 'content-length', 'host', 'upgrade', 'te', 'trailer', 'date', 'server'}
HINT = ('\n\n默认只搜现行卡和最近 7 天的记录。要翻更早的历史，target_uri 填 ' + EVENTS + '；要搜全库，target_uri 填 viking://user/default。')
POOL = ThreadPoolExecutor(max_workers=24)
STATS = Counter()
# 缓存客户端启动时需要的元数据。
HANDSHAKE = {'initialize', 'tools/list', 'prompts/list', 'resources/list', 'resources/templates/list'}
HANDSHAKE_DEADLINE = float(os.environ.get('OV_DOOR_HANDSHAKE_DEADLINE', '4'))


class LinkDown(Exception):
    def __init__(self, why, sent=False):
        super().__init__(why)
        self.sent = sent


def clock(t):
    return time.strftime('%m-%d %H:%M', time.gmtime(t + 8 * 3600))


def api_key():
    return json.loads(CONF.read_text(encoding='utf-8'))['api_key']


def once(method, path, headers, body=None, timeout=30):
    """一次来回。连不上或网关类错误抛 LinkDown；sent 表示请求可能已经到了正本。"""
    conn = http.client.HTTPConnection(UPSTREAM, timeout=min(timeout, 10))
    sent = False
    try:
        conn.connect()
        conn.sock.settimeout(timeout)
        sent = True
        conn.request(method, path, body=body, headers=headers)
        r = conn.getresponse()
        data = r.read()
    except (OSError, http.client.HTTPException) as e:
        raise LinkDown(type(e).__name__, sent) from None
    finally:
        conn.close()
    if r.status in (502, 503, 504):
        raise LinkDown('HTTP %d' % r.status, True)
    return r.status, [(k, v) for k, v in r.getheaders() if k.lower() not in HOP], data


def ask(method, path, headers, body, timeout, reuse, slim, hold):
    """读类的一次来回：走近端转发，尽量复用连接。近端没开就直连正本。hold 让外面能掐断它。"""
    end = time.time() + timeout
    if not LANES.acquire(timeout=timeout):
        raise LinkDown('线路正忙，没排上')
    conn = None
    try:
        left = max(1, end - time.time())
        if hold.get('done'):
            raise LinkDown('已有结果')
        if time.time() < NEAR_BAD[0]:
            return once(method, path, headers, body, left)
        while reuse and conn is None:
            try:
                old, at = IDLE.pop()
            except IndexError:
                break
            if time.time() - at < IDLE_MAX:
                conn = old
            else:
                old.close()
        try:
            if conn is None:
                conn = http.client.HTTPConnection(NEAR, timeout=min(left, 10))
                conn.connect()
            hold[threading.get_ident()] = conn
            conn.sock.settimeout(left)
            conn.request(method, path, body=body, headers={**headers, 'Accept-Encoding': 'gzip', **({'X-OV-Slim': str(slim)} if slim else {})})
            r = conn.getresponse()
            data = r.read()
            if r.getheader('Content-Encoding') == 'gzip':
                data = gzip.decompress(data)
        except ConnectionRefusedError:
            NEAR_BAD[0] = time.time() + 60
            STATS['near_down'] += 1
            return once(method, path, headers, body, left)
        except (OSError, EOFError, AttributeError, ValueError, http.client.HTTPException) as e:
            conn.close()
            raise LinkDown(type(e).__name__, True) from None
        finally:
            hold.pop(threading.get_ident(), None)
        if r.will_close or len(IDLE) >= 4:
            conn.close()
        else:
            IDLE.append((conn, time.time()))
        if r.status in (502, 503, 504):
            raise LinkDown('HTTP %d' % r.status, True)
        return r.status, [(k, v) for k, v in r.getheaders() if k.lower() not in HOP and k.lower() != 'content-encoding'], data
    finally:
        LANES.release()


def patient(method, path, headers, body=None, budget=None, timeout=30, slim=0, again=True):
    """读类：没回就按 ASK_AGAIN 换新连接再问，先回来的算数，直到用完 budget 秒。"""
    budget, box, running, n, why, hold = budget or RETRY_BUDGET, queue.Queue(), 0, 0, '', {}
    start = time.time()

    def go(first, left):
        try:
            box.put(ask(method, path, headers, body, left, first, slim, hold))
        except LinkDown as e:
            box.put(e)
        except Exception as e:  # noqa: BLE001 线程里的意外也要报出来
            box.put(LinkDown(type(e).__name__))
        finally:
            if not first:
                AGAIN.release()

    try:
        for offset in [x for x in ASK_AGAIN if x < budget - 0.5 and (again or not x)] + [budget]:
            while (left := start + offset - time.time()) > 0 and (running or offset < budget):
                try:
                    got = box.get(timeout=left)
                except queue.Empty:
                    break
                if isinstance(got, tuple):
                    return got
                running, why = running - 1, str(got)
                if not running and not again:
                    break
            if offset < budget and (not n or AGAIN.acquire(blocking=False)):
                threading.Thread(target=go, args=(not n, max(1, min(timeout, start + budget - time.time()))), daemon=True).start()
                running, n = running + 1, n + 1
                STATS['asked_again'] += n > 1
        raise LinkDown('%s，试了 %d 次' % (why or '超时', n))
    finally:
        hold['done'] = True
        for k, conn in list(hold.items()):
            if k != 'done':
                try:
                    conn.sock.shutdown(2)
                except (OSError, AttributeError):
                    pass


def send_write(method, path, headers, body):
    """写类：先等连通，再只发一次；发出后断线不重发。"""
    end, n = time.time() + RETRY_BUDGET, 0
    while True:
        try:
            once('GET', '/health', {}, timeout=8)
            break
        except LinkDown:
            wait = DELAYS[min(n, len(DELAYS) - 1)]
            n += 1
            if time.time() + wait >= end:
                raise LinkDown('OV 连不上，已等 %d 秒，写入尚未发出' % RETRY_BUDGET) from None
            time.sleep(wait)
    try:
        return once(method, path, headers, body, 120)
    except LinkDown as e:
        if not e.sent:
            raise LinkDown('OV 刚断开，写入尚未发出，可以重试') from None
        raise LinkDown('写入发出后连接中断，可能已经写入：先读回核对，再决定是否重发', True) from None


class Replica:
    def __init__(self):
        self.dir, self.state_file = HOME / 'replica', HOME / 'state.json'
        self.lock, self.wake = threading.Lock(), threading.Event()
        self.dirty, self.error, self.index, self.last = {}, '', None, {}
        self.good = time.monotonic()  # 上次同步成功；合盖睡眠的时间不算
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            self.state = json.loads(self.state_file.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            self.state = {'synced': 0, 'files': {}}

    def path(self, uri):
        rel = uri[len(ROOT):] if uri.startswith(ROOT) else ''
        if not rel or '..' in rel.split('/') or '\0' in rel:
            return None
        return self.dir / rel

    def get(self, uri):
        p = self.path(uri)
        with self.lock:
            if p is None or uri in self.dirty or uri not in self.state['files']:
                return None
        try:
            return p.read_text(encoding='utf-8')
        except OSError:
            return None

    def put(self, uri, text, stamp=None):
        p = self.path(uri)
        p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = p.with_name('.%s.%d.tmp' % (p.name, threading.get_ident()))
        tmp.write_text(text, encoding='utf-8')
        os.chmod(tmp, 0o600)
        os.replace(tmp, p)
        with self.lock:
            if stamp:
                self.state['files'][uri] = stamp
            self.index = None

    def touched(self, uri):
        """有写入经过：在下一次同步完成前，这份只认正本。"""
        with self.lock:
            if uri:
                self.dirty[uri] = time.time()
        self.wake.set()

    def age(self):
        s = self.state['synced']
        return '还没同步过' if not s else clock(s) + '（UTC+8）同步'

    def sync(self):
        begin, key = time.time(), {'X-API-Key': api_key()}

        def tree(sub, level):
            q = urllib.parse.urlencode({'uri': ROOT + sub, 'node_limit': 20000, 'level_limit': level, 'include_abstract': 'false'})
            code, _, data = patient('GET', '/api/v1/fs/tree?' + q, key, budget=60)
            if code == 404 and sub.startswith('memories/events/'):  # 新的一月还没有记录
                return []
            if code != 200:
                raise LinkDown('列目录 HTTP %d' % code)
            return [x for x in json.loads(data)['result'] if not x.get('isDir')]
        jobs = [POOL.submit(tree, d, 12) for d in DIRS] + [POOL.submit(tree, 'memories', 1)]
        lists = [j.result() for j in jobs]
        days = recent_days()
        months = sorted({d[len(ROOT):-3] for d in days})
        fresh = [x for m in months for x in tree(m, 3) if x['uri'].rsplit('/', 1)[0] in days]
        items = fresh + [x for part in lists[:3] for x in part] + [x for x in lists[3] if x['uri'].rsplit('/', 1)[-1] in TOP]
        want = {x['uri']: '%s|%s' % (x.get('modTime'), x.get('size')) for x in items
                if x['uri'].endswith('.md') and x['uri'].startswith(ROOT) and '/.' not in x['uri'] and not PRIVATE.search(x['uri'])}
        if len(want) < 30:
            raise LinkDown('目录只列出 %d 个文件，不可信' % len(want))
        have = dict(self.state['files'])
        skip = self.state.setdefault('skip', {})  # 不该落盘的，记下版本，没变就不再拉
        changed = [u for u, s in want.items() if skip.get(u) != s and (have.get(u) != s or not self.path(u).exists())]

        def fetch(uri):
            code, _, data = patient('GET', '/api/v1/content/read?' + urllib.parse.urlencode({'uri': uri}), key, budget=60)
            text = json.loads(data).get('result') if code == 200 else None
            hidden = uri.startswith(EVENTS) and re.search(r'(?m)^domain:\s*(private|personal)', (text or '')[:400])  # 标了私人的记录不落到本地副本
            if isinstance(text, str) and '{{ov_privacy:' not in text and not hidden:
                self.put(uri, text, want[uri])
                return True
            if isinstance(text, str):
                with self.lock:
                    skip[uri] = want[uri]
            return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            ok = list(pool.map(fetch, changed))
        with self.lock:
            for uri in set(self.state['files']) - set(want):
                self.state['files'].pop(uri)
                try:
                    self.path(uri).unlink()
                except OSError:
                    pass
            self.dirty = {u: t for u, t in self.dirty.items() if t > begin}
            self.state['synced'], self.index = begin, None
        return sum(ok)

    def trouble(self):
        """给用户看的故障说明；没故障是空串。线路断几十秒是常态，满 10 分钟才算。"""
        gone = (time.monotonic() - self.good) / 60
        return '' if gone < TROUBLE_AFTER else 'OV 已经连不上 %d 分钟，现在读到的是本机副本（%s）' % (gone, self.age())

    def save(self):
        with self.lock:
            tmp = self.state_file.with_suffix('.tmp')
            tmp.write_text(json.dumps(self.state, ensure_ascii=False), encoding='utf-8')
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.state_file)

    def loop(self):
        while True:
            self.wake.clear()
            try:
                self.sync()
                self.error, self.good = '', time.monotonic()
            except Exception as e:  # noqa: BLE001 同步失败只记状态，下轮再来
                self.error = '%s %s: %s' % (clock(time.time()), type(e).__name__, str(e)[:120])
            self.save()  # 拉到一半断线也存盘，下轮只补剩下的
            self.wake.wait(SYNC_EVERY if not self.error else min(30, SYNC_EVERY))
            time.sleep(min(2, SYNC_EVERY))

    def keywords(self, query, limit):
        """断线时的关键词搜索：中文按两字切、英文按词，BM25 打分，标题加权。"""
        def cut(s):
            s = s.lower()
            zh = re.findall(r'[\u4e00-\u9fff]+', s)
            return re.findall(r'[a-z0-9_.-]{2,}', s) + [z[i:i + 2] for z in zh for i in range(max(1, len(z) - 1))]
        index = self.index
        if index is None:
            index = []
            for uri in list(self.state['files']):
                text = self.get(uri)
                if text and not re.search(r'历史|归档|召回考卷|固定评估集|/mem_', uri) and '⚠️ 历史卡' not in text[:400]:
                    index.append((uri, text, Counter(cut(uri.rsplit('/', 1)[-1]) * 8 + cut(text))))
            self.index = index
        if not index:
            return []
        avg = sum(sum(c.values()) for _, _, c in index) / len(index)
        words, scores = set(cut(query)), []
        df = {w: sum(1 for _, _, c in index if w in c) for w in words}
        for uri, text, c in index:
            n = sum(c.values())
            s = sum(math.log(1 + (len(index) - df[w] + .5) / (df[w] + .5)) * c[w] * 2.2 / (c[w] + 1.2 * (.25 + .75 * n / avg))
                    for w in words if c[w])
            if s:
                scores.append((s, uri, text))
        return [(u, t) for _, u, t in sorted(scores, reverse=True)[:limit]]


COPY = Replica()


def brief(text, n):
    text = re.sub(r'(?m)^(project|writer|device|as-of|domain|version):.*$', '', str(text or ''))
    return ' '.join(text.split())[:n]


def recent_days():
    """最近 7 天的事件目录（北京时间），今天在前。"""
    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).date()
    return ['%s/%s' % (EVENTS, (today - datetime.timedelta(days=i)).strftime('%Y/%m/%d')) for i in range(RECENT_DAYS)]


def day(uri):
    return '-'.join(uri[len(EVENTS) + 1:].split('/')[1:3])


def rows(data):
    result = json.loads(data).get('result') or {}
    return [x for k in ('memories', 'resources', 'skills') for x in (result.get(k) or [])]


def is_default(args):
    return str(args.get('query') or '').strip() and args.get('mode', 'list') in (None, '', 'list') and not any(args.get(k) for k in SCOPED)


def search_current(args, auth):
    """默认搜索：现行卡在前，另附最近 7 天的新记录。"""
    limit = max(1, min(int(args.get('limit') or 10), 50))
    head = dict(auth, **{'Content-Type': 'application/json'})
    main = {'query': args['query'], 'limit': limit, **CURRENT}
    for a, b in (('min_score', 'score_threshold'), ('level', 'level')):
        if args.get(a) is not None:
            main[b] = args[a]
    new = {'query': args['query'], 'limit': 5, 'score_threshold': RECENT_SCORE, 'target_uri': recent_days()}
    send = lambda body, slim=600: patient('POST', '/api/v1/search/find', head, json.dumps(body).encode(), budget=SEARCH_DEADLINE, slim=slim, again=slim > 100)
    j1, j2 = POOL.submit(send, main), POOL.submit(send, new, 300)
    code, _, data = j1.result()
    if code != 200:
        raise ValueError('HTTP %d %s' % (code, data[:200].decode(errors='replace')))
    found = rows(data)
    out = 'Found %d item(s):\n' % len(found)
    for x in found:
        out += '\n- [%s %d%%] %s\n    %s' % (x.get('context_type') or 'memory', round(float(x.get('score') or 0) * 100), x['uri'], brief(x.get('abstract'), 600))
    try:
        code, _, data = j2.result(timeout=5)
        fresh = [x for x in rows(data) if not x['uri'].rsplit('/', 1)[-1].startswith('.')][:4] if code == 200 else None
    except Exception:  # noqa: BLE001 新记录拿不到不影响主结果，但要说明
        fresh = None
    if fresh:
        out += '\n\n最近 7 天的新记录（可能比上面的卡新；问最新进展先读这里的全文，和卡说法不同时看日期）：' \
            + ''.join('\n- [%s] %s\n    %s' % (day(x['uri']), x['uri'], brief(x.get('abstract'), 220)) for x in fresh)
    elif fresh is None:
        out += '\n\n【最近 7 天的新记录这次没取到。问最新进展的话，请再搜一次。】'
    return out + HINT


def search_copy(query, limit):
    hits = COPY.keywords(query, limit)
    out = '【OV 暂时连不上，下面是本机只读副本的关键词结果，%s；只含规则、现行卡、偏好和最近 7 天的记录】\nFound %d item(s):\n' % (COPY.age(), len(hits))
    return out + ''.join('\n- [副本] %s\n    %s' % (u, brief(t, 400)) for u, t in hits)


def recall(args, head):
    """插件每条消息自动带的记忆：和默认搜索同一条路，只取够相关的现行卡，另附这个 Agent 自己记过的；慢了用副本。"""
    peer = next((v for k, v in head.items() if k.lower() == 'x-openviking-actor-peer'), '')
    session, query = str(args.get('session_id') or ''), str(args['query'])[:600]
    head = {**head, 'Content-Type': 'application/json'}
    send = lambda body: rows(patient('POST', '/api/v1/search/find', head, json.dumps(body).encode(), RECALL_DEADLINE, slim=300)[2])
    main = POOL.submit(send, {'query': query, 'limit': 6, 'score_threshold': RECALL_SCORE, **CURRENT})
    new = POOL.submit(send, {'query': query, 'limit': 3, 'score_threshold': RECALL_SCORE, 'target_uri': recent_days()})
    own = POOL.submit(send, {'query': query, 'limit': 3, 'score_threshold': RECALL_SCORE, 'target_uri': '%speers/%s/memories' % (ROOT, peer)}) \
        if re.fullmatch(r'[\w.-]{1,60}', peer) else None
    end = time.time() + RECALL_DEADLINE
    try:
        found, note = [(x['uri'], x.get('abstract'), round(float(x.get('score') or 0), 3)) for x in main.result(timeout=RECALL_DEADLINE)], ''
        STATS['recall_live'] += 1
    except Exception:  # noqa: BLE001 超时或断线
        hits = [(u, t, 0) for u, t in COPY.keywords(query, 6)]
        found, note = [x for x in hits if not x[0].startswith(EVENTS)][:4], '（OV 这会儿慢，下面来自本机副本，%s）' % COPY.age()
        STATS['recall_copy'] += 1
    try:
        fresh = [(x['uri'], x.get('abstract'), round(float(x.get('score') or 0), 3)) for x in new.result(timeout=max(0.1, end - time.time()))]
    except Exception:  # noqa: BLE001 慢了用副本里的
        fresh = [(u, t, 0) for u, t in COPY.keywords(query, 6) if u.startswith(EVENTS)]
    try:
        mine = [(x['uri'], x.get('abstract'), round(float(x.get('score') or 0), 3)) for x in own.result(timeout=max(0.1, end - time.time()))] if own else []
    except Exception:  # noqa: BLE001 自己的记录拿不到不影响主结果
        mine = []
    past = SHOWN.setdefault(session, []) if session else []  # 同一会话最近几条消息带过的，不重复带
    seen = {u for turn in past[-RECALL_GAP:] for u in turn}
    found, fresh, mine = [[x for x in part if x[0] not in seen and not x[0].rsplit('/', 1)[-1].startswith('.')][:n] for part, n in ((found, 5), (fresh, 2), (mine, 2))]
    past.append([x[0] for x in found + fresh + mine])
    del past[:-RECALL_GAP]
    while len(SHOWN) > 200:
        SHOWN.pop(next(iter(SHOWN)))
    text = ''
    if found:
        text = '可能有关的现行卡%s，要用先读全文：' % note + ''.join('\n- %s\n  %s' % (u, brief(t, 220)) for u, t, _ in found)
    if fresh:
        text += '\n最近 7 天的新记录（可能比卡新，和卡说法不同时看日期）：'.lstrip('' if text else '\n') + ''.join('\n- [%s] %s\n  %s' % (day(u), u, brief(t, 220)) for u, t, _ in fresh)
    if mine:
        text += '\n以前会话自动记下的（没人核对过，和现行卡冲突时以现行卡为准）：'.lstrip('' if text else '\n') + ''.join('\n- %s\n  %s' % (u, brief(t, 220)) for u, t, _ in mine)
    entries = [{'uri': u, 'category': 'memory', 'detail': 'abstract', 'score': n, 'text': brief(t, 220)} for u, t, n in found + fresh + mine]
    return 200, [('Content-Type', 'application/json')], json.dumps(
        {'status': 'ok', 'result': {'entries': entries, 'rendered': text, 'digest': '', 'stats': {}}}, ensure_ascii=False).encode()


def fence(sid, head):
    """自动记录的会话，第一条消息之前先定好只写 peers/。没定成就不放行，插件会留着下次再发。"""
    if sid in FENCED:
        return None
    body = json.dumps({'session_id': urllib.parse.unquote(sid), 'memory_policy': FENCE}).encode()
    code, headers, data = send_write('POST', '/api/v1/sessions', {**head, 'Content-Type': 'application/json'}, body)
    if code == 409:  # 已经建过：核一遍规矩还在
        code, headers, data = patient('GET', '/api/v1/sessions/' + sid, head)
        policy = (json.loads(data).get('result') or {}).get('memory_policy') if code == 200 else None
        if not policy or (policy.get('self') or {}).get('enabled') is not False:
            return 409, [('Content-Type', 'application/json')], json.dumps(
                {'status': 'error', 'error': {'code': 'FENCE', 'message': '这个会话没有限定写入范围，自动记录不放行'}}, ensure_ascii=False).encode()
    if code not in (200, 201):
        return code, headers, data
    FENCED.add(sid)
    STATS['capture_sessions'] += 1
    return None


def race(live, uris):
    """先问正本；到点没回、且副本齐全，就给副本。返回 ('live', 结果) 或 ('copy', [文字…])。
    有副本兜底时，正本只问一次、最多等 12 秒，不占线路。"""
    copies = [COPY.get(u) for u in uris]
    job = POOL.submit(live, bool(copies) and None not in copies)
    if any(c is None for c in copies) or not copies:
        return 'live', job.result()
    try:
        return 'live', job.result(timeout=READ_DEADLINE)
    except Exception:  # noqa: BLE001 超时或断线都先给副本
        return 'copy', [COPY.get(u) or c for u, c in zip(uris, copies)]


class Door(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'ov-door'

    def log_message(self, *a):
        pass

    def reply(self, code, headers, data):
        self.send_response(code)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    def reply_json(self, code, value):
        self.reply(code, [('Content-Type', 'application/json; charset=utf-8')], json.dumps(value, ensure_ascii=False).encode())

    def fail(self, e, message=None):
        STATS['failed'] += 1
        text = 'OV 连不上（%s）。这是网络问题，不是 OV 没有内容；仍不通就停下来告诉用户，不要跳过 OV 继续做。' % e
        if message is not None:
            if 'id' in message:
                self.rpc(message, error={'code': -32000, 'message': text})
            else:
                self.reply(202, [], b'')
        else:
            self.reply_json(503, {'status': 'error', 'error': {'code': 'UNAVAILABLE', 'message': text}})

    def rpc(self, message, result=None, error=None):
        item = {'jsonrpc': '2.0', 'id': message.get('id')}
        item.update({'error': error} if error else {'result': result})
        raw = json.dumps(item, ensure_ascii=False).encode()
        if 'text/event-stream' in (self.headers.get('Accept') or ''):
            self.reply(200, [('Content-Type', 'text/event-stream'), ('Cache-Control', 'no-cache')], b'event: message\ndata: ' + raw + b'\n\n')
        else:
            self.reply(200, [('Content-Type', 'application/json')], raw)

    def owner(self):
        given = self.headers.get('X-API-Key') or (self.headers.get('Authorization') or '').replace('Bearer ', '', 1)
        try:
            return bool(given) and hmac.compare_digest(given.encode(), api_key().encode()) \
                and self.headers.get('X-OpenViking-Account', 'default') == 'default' \
                and self.headers.get('X-OpenViking-User', 'default') == 'default'
        except (OSError, ValueError, KeyError):
            return False

    def handle_any(self):
        if (self.headers.get('Host') or '').rsplit(':', 1)[0] not in ('127.0.0.1', 'localhost'):
            return self.reply_json(403, {'error': 'local only'})
        body = self.rfile.read(int(self.headers.get('Content-Length') or 0)) or None
        path, _, query = self.path.partition('?')
        if path == '/door/status':
            return self.reply_json(200, {'upstream': UPSTREAM, 'files': len(COPY.state['files']), 'synced': COPY.age(),
                                         'synced_epoch': COPY.state['synced'], 'sync_error': COPY.error, 'trouble': COPY.trouble(), 'counts': dict(STATS)})
        if path == '/door/last':  # 给 ov-wait 用：刚才那次读到的是正本还是副本
            return self.reply_json(200, {'kind': COPY.last.get(dict(urllib.parse.parse_qsl(query)).get('uri'), ''), 'synced': COPY.age()})
        head = {k: v for k, v in self.headers.items() if k.lower() not in HOP and k.lower() != 'accept-encoding'}
        try:
            if path == '/health':
                return self.reply(*once('GET', '/health', {}, timeout=6))
            if path == '/mcp' and self.command == 'POST' and self.owner():
                return self.mcp(head, body)
            if path == '/mcp' and self.command == 'GET':
                return self.reply_json(405, {'error': 'no server stream'})
            return self.rest(path, query, head, body)
        except LinkDown as e:
            return self.fail(e)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = handle_any

    def rest(self, path, query, head, body):
        full = path + ('?' + query if query else '')
        own = self.owner()
        if self.command == 'GET' and path == '/api/v1/content/read' and own:
            args = dict(urllib.parse.parse_qsl(query))
            uri = args.pop('uri', '')
            plain = all((k, v) in (('offset', '0'), ('limit', '-1'), ('raw', 'false')) for k, v in args.items())
            kind, got = race(lambda backed: patient('GET', full, head, budget=12 if backed else 45, again=not backed), [uri] if plain else [])
            STATS['read_' + kind] += 1
            COPY.last = {**dict(list(COPY.last.items())[-200:]), uri: kind}
            if kind == 'copy':
                return self.reply(200, [('Content-Type', 'application/json'), ('X-OV-Door', 'copy')],
                                  json.dumps({'status': 'ok', 'result': got[0]}, ensure_ascii=False).encode())
            return self.reply(*got)
        if self.command == 'POST' and path in ('/api/v1/search/find', '/api/v1/search/search') and own:
            args = json.loads(body or b'{}')
            if args.get('mode') == 'context' and args.get('query') and not args.get('tags') and not args.get('filter'):
                return self.reply(*recall(args, head))
            slim = 0
            if is_default(args):
                STATS['search_default'] += 1
                new = {'query': args['query'], 'limit': 5, 'score_threshold': RECENT_SCORE, 'target_uri': recent_days()}
                job = POOL.submit(patient, 'POST', full, head, json.dumps(new).encode(), SEARCH_DEADLINE, 30, 800)
                got = patient('POST', full, head, json.dumps({**args, **CURRENT}).encode(), budget=45, slim=800)
                try:
                    if got[0] == 200:
                        data, more = json.loads(got[2]), [x for x in rows(job.result(timeout=5)[2]) if not x['uri'].rsplit('/', 1)[-1].startswith('.')][:4]
                        data['result']['memories'] = sorted((data['result'].get('memories') or []) + more, key=lambda x: -float(x.get('score') or 0))
                        got = 200, [('Content-Type', 'application/json')], json.dumps(data, ensure_ascii=False).encode()
                except Exception:  # noqa: BLE001 新记录拿不到就只给现行卡
                    STATS['recent_missed'] += 1
                return self.reply(*got)
            return self.reply(*patient('POST', full, head, body, budget=45, slim=slim))
        if self.command in ('GET', 'HEAD') or path.startswith('/api/v1/search/'):
            return self.reply(*patient(self.command, full, head, body, budget=45))
        session = CAPTURE.fullmatch(path) if self.command == 'POST' else None
        refused = fence(session.group(1), head) if session else None
        if refused:
            return self.reply(*refused)
        got = send_write(self.command, full, head, body)
        if session:
            STATS['capture_messages'] += got[0] == 200
            return self.reply(*got)
        uris = re.findall(r'viking://[^"\\\s&]+', (body or b'').decode(errors='ignore')[:4000] + ' ' + urllib.parse.unquote(query))
        for uri in uris[:3] or ['']:
            COPY.touched(uri)
        return self.reply(*got)

    def mcp(self, head, body):
        try:
            message = json.loads(body or b'')
        except ValueError:
            message = None
        if not isinstance(message, dict):
            return self.reply(*patient('POST', '/mcp', head, body))
        live = lambda backed=False: patient('POST', '/mcp', head, body, budget=12 if backed else None, timeout=60, again=not backed)
        method, params = message.get('method') or '', message.get('params') or {}
        name, args = params.get('name'), params.get('arguments') or {}
        try:
            if method.startswith('notifications/') and 'id' not in message:
                return self.reply(202, [], b'')  # 正本不记会话，通知送不送都一样，不为它等线路
            if method in HANDSHAKE and not params.get('cursor'):
                return self.handshake(message, method, live)
            if method != 'tools/call':
                return self.reply(*live())
            if name == 'read':
                uris = [args['uri']] if args.get('uri') else list(args.get('uris') or [])
                plain = not args.get('offset') and args.get('limit') in (None, -1) and not args.get('raw')
                kind, got = race(live, uris if plain else [])
                STATS['read_' + kind] += 1
                if kind == 'live':
                    return self.reply(*got)
                text = got[0] if args.get('uri') else '\n\n'.join('=== %s ===\n%s' % p for p in zip(uris, got))
                note = '【线路慢，这是本机只读副本，%s。要改这份文件，先再读一次正本】' % COPY.age()
                return self.rpc(message, {'content': [{'type': 'text', 'text': text}, {'type': 'text', 'text': note}], 'isError': False})
            if name in ('find', 'search') and is_default(args):
                STATS['search_default'] += 1
                auth = {k: v for k, v in head.items() if k.lower() in ('x-api-key', 'authorization') or k.lower().startswith('x-openviking')}
                try:
                    text = search_current(args, auth)
                except LinkDown:
                    STATS['search_copy'] += 1
                    text = search_copy(args['query'], max(1, min(int(args.get('limit') or 10), 20)))
                return self.rpc(message, {'content': [{'type': 'text', 'text': text}], 'isError': False})
            if name in READ_TOOLS:
                return self.reply(*live())
            got = send_write('POST', '/mcp', head, body)
            for uri in [v for k, v in args.items() if k in ('uri', 'from_uri', 'to_uri') and isinstance(v, str)] or ['']:
                COPY.touched(uri)
            return self.reply(*got)
        except LinkDown as e:
            return self.fail(e, message)
        except (ValueError, KeyError, TypeError) as e:
            return self.rpc(message, error={'code': -32000, 'message': 'OV 本机入口处理失败：%s' % str(e)[:200]})

    def handshake(self, message, method, live):
        """握手和工具清单：正本慢时用上次存下的，会话开场不会因为线路慢而丢掉 OV 工具。"""
        store = HOME / (method.replace('/', '-') + '.json')
        backed = store.exists()

        def fetch():
            got = live(backed)
            if got[0] == 200:  # 在后台存，晚到的也能更新本机这份
                line = next((x[5:] for x in got[2].splitlines() if x.startswith(b'data:')), got[2])
                try:
                    result = json.loads(line)['result']
                    tmp = store.with_suffix('.%d.tmp' % threading.get_ident())
                    tmp.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
                    os.replace(tmp, store)
                except (ValueError, KeyError, OSError):
                    pass
            return got

        try:
            return self.reply(*POOL.submit(fetch).result(timeout=HANDSHAKE_DEADLINE if backed else None))
        except (LinkDown, FutureTimeout):
            if not backed:
                raise
        STATS['handshake_copy'] += 1
        result = json.loads(store.read_text(encoding='utf-8'))
        if method == 'initialize' and (message.get('params') or {}).get('protocolVersion'):
            result['protocolVersion'] = message['params']['protocolVersion']
        return self.rpc(message, result)


def main():
    if CONF.stat().st_mode & 0o077:
        sys.exit('ovcli.conf 权限不对，应为 600')
    threading.Thread(target=COPY.loop, daemon=True).start()
    server = ThreadingHTTPServer(('127.0.0.1', PORT), Door)
    server.daemon_threads = True
    server.serve_forever()


if __name__ == '__main__':
    main()
