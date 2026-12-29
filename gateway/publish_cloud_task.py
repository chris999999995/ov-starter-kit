#!/usr/bin/env python3
"""Publish one cloud task for Gemini Web / Muse, or remove it.

Writes the sanitised dispatch card to viking://user/default/memories/dispatch/<TASK>.md,
registers it plus its material keys in the gateway manifest, and prints a JSON summary.
Refuses cards that leak local absolute paths, links or privacy markers.
"""
import argparse, json, os, subprocess, sys, tempfile
from pathlib import Path

HOME = Path.home()
OV = str(HOME / '.local/bin/ov')
MANIFEST = Path(os.environ.get('CLOUD_OV_STATE', str(HOME / '.local/state/cloud-ov'))) / 'manifest.json'
sys.path.insert(0, str(HOME / '.local/share/cloud-ov-gateway'))
from policy import DISPATCH, KEY, RULE, SAFE, allowed_uri, valid_task  # noqa: E402
from artifacts import archive_path  # noqa: E402

LEAK = ('/Users/', '/home/', 'file://', '{{ov_privacy:', 'http://')
SECRET = ('api_key', 'apikey', 'bearer ', '-----BEGIN', 'password')


def ov(*args, **kw):
    p = subprocess.run([OV, *args], capture_output=True, text=True, timeout=30, **kw)
    if p.returncode:
        raise SystemExit(f'OpenViking failed: {p.stderr.strip()[:300]}')
    return p.stdout.strip()


def load():
    if MANIFEST.exists():
        return json.loads(MANIFEST.read_text())
    return {'context': {'rules': RULE, 'profile': SAFE + '基本背景.md'},
            'work': {'projects': SAFE + '工作入口.md'}, 'tasks': {}}


def save(data):
    MANIFEST.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=MANIFEST.parent)
    with os.fdopen(fd, 'w', encoding='utf8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, MANIFEST)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--task', required=True)
    ap.add_argument('--title', default='')
    ap.add_argument('--card')
    ap.add_argument('--material', action='append', default=[], metavar='KEY=URI')
    ap.add_argument('--work-key', action='append', default=[], metavar='KEY=URI')
    ap.add_argument('--archive-dir', help='Existing project archive path ending in 01-派工交付/<TASK>')
    ap.add_argument('--overwrite', action='store_true')
    ap.add_argument('--remove', action='store_true')
    a = ap.parse_args()

    if not valid_task(a.task):
        raise SystemExit('Task id must look like TASK-YYYYMMDD-NN with a real date')
    archive = None
    if a.archive_dir is not None:
        try:
            archive = archive_path(HOME, a.task, a.archive_dir)
        except (OSError, ValueError) as exc:
            ap.error(str(exc))
    data = load()
    tasks = data.setdefault('tasks', {})

    if a.remove:
        tasks.pop(a.task, None)
        save(data)
        print(json.dumps({'removed': a.task, 'remaining': sorted(tasks)}, ensure_ascii=False))
        return

    if not a.card:
        raise SystemExit('--card is required to publish a task')
    text = Path(a.card).read_text(encoding='utf8').strip()
    bad = [w for w in LEAK + SECRET if w.lower() in text.lower()]
    if bad:
        raise SystemExit(f'Card contains material a cloud agent must not receive: {bad}. Rewrite it, then publish.')
    if len(text) > 30000:
        raise SystemExit('Card is too long for the cloud gateway (max 30000 bytes)')

    for pair in a.work_key:
        key, _, uri = pair.partition('=')
        if not KEY.fullmatch(key) or not allowed_uri(uri):
            raise SystemExit(f'Unpublishable work entry: {pair}')
        data.setdefault('work', {})[key] = uri

    card_uri = DISPATCH + a.task + '.md'
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf8', suffix='.md') as f:
        f.write(text + '\n')
        f.flush()
        ov('write', card_uri, '--from-file', f.name, '--mode', 'replace' if a.overwrite else 'create', '--wait')
    if ov('read', card_uri).strip() != text:
        raise SystemExit('Card read-back mismatch; not registered')

    materials = {}
    for pair in a.material:
        key, _, uri = pair.partition('=')
        if not KEY.fullmatch(key) or not allowed_uri(uri):
            raise SystemExit(f'Unpublishable material: {pair}')
        materials[key] = uri
    project = a.work_key[0].split('=', 1)[0] if a.work_key else 'projects'
    if project not in data.get('work', {}):
        raise SystemExit(f'Work key {project!r} is not published; pass --work-key {project}=<project card uri>')

    entry = {'project': project, 'title': a.title or a.task, 'card': card_uri, 'materials': materials}
    if archive is not None:
        entry['archive_dir'] = str(archive)
    tasks[a.task] = entry
    save(data)
    print(json.dumps({'task_id': a.task, 'project': project, 'card': card_uri,
                      'materials': sorted(materials), 'tasks': sorted(tasks)}, ensure_ascii=False, indent=1))


if __name__ == '__main__':
    main()
