#!/usr/bin/env python3
"""读取问题模板，检查搜索结果和索引链接，输出 JSON。"""
import json, os, re, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

OV = os.environ.get("OV_BIN", os.path.expanduser("~/.local/bin/ov"))
D = "viking://user/default/"
EXAM = D + "memories/entities/工具/召回考卷.md"
INDEX = D + "rules/00-索引.md"
REGISTRY = D + "memories/entities/工具/Agent注册表.md"
UTC8 = timezone(timedelta(hours=8))
AGENTS = os.environ.get("OV_EXAM_AGENTS", r"(Claude|Antigravity|Codex|Gemini|Hermes|CloudAgent)")
CHANGE = r"(打通|接入|停用|停派|吊销|退役|放宽|开通)"
SYNCED = "已同步注册表"


def ov(*args, timeout=60):
    p = subprocess.run([OV, "-o", "json", *args], capture_output=True, text=True, timeout=timeout)
    out = p.stdout
    out = out[out.find("{"):] if "{" in out else ""
    return json.loads(out) if out else {}


def read(uri):
    p = subprocess.run([OV, "read", uri], capture_output=True, text=True, timeout=60)
    if p.returncode != 0 or "NOT_FOUND" in p.stdout[:400] or "NOT_FOUND" in p.stderr[:400]:
        return None
    return p.stdout


def find(q, *extra):
    try:
        r = ov("find", q, "-n", "5", *extra).get("result", {})
    except Exception:
        return []
    return [x["uri"] for v in r.values() if isinstance(v, list) for x in v if "uri" in x]


def grep(pattern, uri):
    try:
        return ov("grep", pattern, "-u", uri).get("result", {}).get("matches", [])
    except Exception:
        return []


def table(text, heading):
    m = re.search(r"^## " + re.escape(heading) + r"\s*$(.*?)(?=^## |\Z)", text, re.M | re.S)
    rows = []
    for line in (m.group(1) if m else "").splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 2 and cells[0] and not set(cells[0]) <= set("-: ") and cells[0] not in ("问题", "过期说法"):
            rows.append(cells)
    return rows


def as_of(text):
    m = re.search(r"^as-of:\s*(\d{4}-\d{2}-\d{2})(?:[ T](\d{2}:\d{2}))?", text or "", re.M)
    if not m:
        return None
    return datetime.strptime(m.group(1) + " " + (m.group(2) or "00:00"), "%Y-%m-%d %H:%M")


def exam_questions(rows, pool):
    def one(row):
        q, answers = row[0], [a.strip() for a in re.split(r"[、,，]", row[1]) if a.strip()]
        current = pool.submit(find, q, "--tags", "status=current", "-u", D + "rules")
        current2 = pool.submit(find, q, "--tags", "status=current", "-u", D + "memories")
        full = pool.submit(find, q)
        cur = current.result() + current2.result()
        return q, any(a in u for a in answers for u in cur), any(a in u for a in answers for u in full.result())
    return [one(r) for r in rows]


def check_links(index_text, pool):
    m = re.search(r"^## 现况直达.*?$(.*?)(?=^## |\Z)", index_text or "", re.M | re.S)
    uris = sorted(u for u in set(re.findall(r"viking://[^\s`）)|]+", m.group(1) if m else "")) if u.endswith(".md"))
    found = list(pool.map(lambda u: read(u) is not None, uris))
    return len(uris), [u for u, ok in zip(uris, found) if not ok]


def stale(phrases, pool):
    def hits(p):
        out = []
        for scope in (D + "rules", D + "memories/entities/工具"):
            for x in grep(p, scope):
                u = x.get("uri", "")
                if any(s in u for s in ("历史", "归档", "召回考卷")):
                    continue
                head = (read(u) or "")[:600]
                if "历史卡" in head or "历史快照" in head:
                    continue
                out.append(u)
        return [(p, u) for u in sorted(set(out))]
    return [h for hs in pool.map(hits, phrases) for h in hs]


def events(registry_text):
    reg = as_of(registry_text)
    if reg is None:
        return None, []
    today = datetime.now(UTC8).date()
    months = sorted({(today - timedelta(days=i)).strftime("%Y/%m") for i in range(8)})
    pat = f"{AGENTS}.*{CHANGE}|{CHANGE}.*{AGENTS}"
    uris = set()
    for mth in months:
        for x in grep(pat, D + "memories/events/" + mth):
            u = x.get("uri", "")
            m = re.search(r"/events/(\d{4})/(\d{2})/(\d{2})/", u)
            if not m:
                continue
            day = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).date()
            if (today - day).days <= 7 and day >= reg.date():
                uris.add(u)
    late = []
    for u in sorted(uris):
        text = read(u) or ""
        t = as_of(text)
        if t and t > reg and SYNCED not in text:
            late.append(u)
    return reg.strftime("%Y-%m-%d %H:%M"), late


def main():
    t0 = time.time()
    exam = read(EXAM)
    if exam is None:
        print(json.dumps({"error": "考卷读不到"}, ensure_ascii=False))
        return 0
    qs = table(exam, "题目")
    phrases = [r[0] for r in table(exam, "过期说法黑名单")]
    with ThreadPoolExecutor(max_workers=6) as pool:
        qres = exam_questions(qs, pool)
        nlinks, broken = check_links(read(INDEX), pool)
        stale_hits = stale(phrases, pool)
    reg, late = events(read(REGISTRY))
    print(json.dumps({
        "total": len(qres),
        "current": sum(1 for _, c, _ in qres if c),
        "current_miss": [q for q, c, _ in qres if not c],
        "full": sum(1 for _, _, f in qres if f),
        "links": nlinks, "broken": [u.replace(D, "") for u in broken],
        "stale": [[p, u.replace(D, "")] for p, u in stale_hits],
        "registry_as_of": reg, "late_events": [u.replace(D, "") for u in late],
        "seconds": round(time.time() - t0),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
