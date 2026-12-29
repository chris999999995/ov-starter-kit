"""Task-scoped artifact storage and provenance for Feishu imports."""
import base64
import hashlib
import os
import secrets
import sqlite3
import stat
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path

from policy import task_entry, valid_task

MAX_REQUEST_BODY = 50 * 1024 * 1024
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def archive_path(home, task_id, value):
    """Validate a locally configured archive, relative to the Documents root."""
    documents = home / 'Documents'
    path = Path(value.replace('~/', str(home) + '/', 1) if value.startswith('~/') else value)
    if not valid_task(task_id) or not path.is_relative_to(documents):
        raise ValueError('Archive must be under ~/Documents')
    parts = path.relative_to(documents).parts
    if (len(parts) != 4 or parts[0] != '工作项目' or parts[1].startswith('.')
            or parts[2:] != ('01-派工交付', task_id)):
        raise ValueError('Archive must match ~/Documents/工作项目/<项目>/01-派工交付/<TASK>')
    project = documents / parts[0] / parts[1]
    if project.parent.is_symlink() or project.is_symlink() or not project.is_dir():
        raise ValueError('Archive project folder must already exist')
    if (path.parent.is_symlink() or path.is_symlink()
            or any(p.exists() and not p.is_dir() for p in (path.parent, path))):
        raise ValueError('Archive must use real directories')
    return path


def artifact_path(home, manifest, task_id, filename):
    task = task_entry(manifest, task_id)
    if task is None:
        raise ValueError('Task not registered for cloud collaboration')
    if (not filename or filename.startswith('.') or '..' in filename or not filename.isprintable()
            or any(char in filename for char in '/\\:') or len(filename.encode('utf8')) > 255):
        raise ValueError('Filename must be a single visible file name')
    archive = task.get('archive_dir')
    if archive is not None:
        if not isinstance(archive, str):
            raise ValueError('Invalid archive directory')
        folder = archive_path(home, task_id, archive)
    else:
        folder = home / 'Documents' / '00-收件箱' / task_id
    return folder / filename


@contextmanager
def open_folder(documents, path, create=False):
    parts = path.relative_to(documents).parts
    with ExitStack() as stack:
        fd = os.open(documents.resolve(strict=True), DIR_FLAGS)
        stack.callback(os.close, fd)
        for index, part in enumerate(parts):
            if create and (parts[0] != '工作项目' or index >= 2):
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            fd = os.open(part, DIR_FLAGS, dir_fd=fd)
            stack.callback(os.close, fd)
        yield fd


def fingerprint(folder, filename):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(filename, flags, dir_fd=folder), 'rb') as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_REQUEST_BODY:
            raise ValueError('Invalid artifact file')
        digest = hashlib.sha256()
        byte_count = 0
        for block in iter(lambda: file.read(1024 * 1024), b''):
            byte_count += len(block)
            if byte_count > MAX_REQUEST_BODY:
                raise ValueError('Invalid artifact size')
            digest.update(block)
        return byte_count, digest.hexdigest()


def provenance(state):
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    return sqlite3.connect(state / 'artifacts.db')


def put_artifact(home, state, path, content_base64):
    try:
        content = base64.b64decode(content_base64, validate=True)
    except ValueError:
        raise ValueError('Invalid base64 content') from None
    if len(content) > MAX_REQUEST_BODY:
        raise ValueError('Artifact exceeds the request size limit')

    documents = home / 'Documents'
    relative_path = path.relative_to(documents).as_posix()
    expected = len(content), hashlib.sha256(content).hexdigest()
    with open_folder(documents, path.parent, create=True) as folder:
        temporary = '.upload-' + secrets.token_hex(16)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=folder)
        try:
            with os.fdopen(fd, 'wb') as file:
                file.write(content)
                file.flush()
                os.fsync(file.fileno())
            try:
                os.link(temporary, path.name, src_dir_fd=folder, dst_dir_fd=folder)
            except FileExistsError:
                raise ValueError('An artifact with this name already exists') from None
            try:
                actual = fingerprint(folder, path.name)
                if actual != expected:
                    raise ValueError('Artifact read-back verification failed')
                with closing(provenance(state)) as db, db:
                    db.execute('CREATE TABLE IF NOT EXISTS artifacts (path TEXT PRIMARY KEY, size INTEGER, digest TEXT)')
                    db.execute('INSERT OR REPLACE INTO artifacts VALUES (?, ?, ?)', (relative_path, *actual))
            except (OSError, sqlite3.Error, ValueError):
                if os.path.samestat(os.stat(temporary, dir_fd=folder),
                                    os.stat(path.name, dir_fd=folder, follow_symlinks=False)):
                    os.unlink(path.name, dir_fd=folder)
                raise
        finally:
            os.unlink(temporary, dir_fd=folder)
    return {'path': relative_path, 'bytes': actual[0], 'sha256': actual[1]}


def verified_import_path(home, state, path):
    documents = home / 'Documents'
    try:
        with closing(sqlite3.connect((state / 'artifacts.db').as_uri() + '?mode=ro', uri=True)) as db:
            expected = db.execute('SELECT size, digest FROM artifacts WHERE path=?',
                                  (path.relative_to(documents).as_posix(),)).fetchone()
        if expected is not None:
            with open_folder(documents, path.parent) as folder:
                if fingerprint(folder, path.name) == expected:
                    return str(path)
    except (OSError, sqlite3.Error, ValueError):
        pass
    raise ValueError('Import requires an intact artifact submitted with put_artifact for this task')
