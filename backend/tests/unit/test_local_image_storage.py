import hashlib
import os
from pathlib import Path
from uuid import uuid4

import pytest
from app.core.local_image_storage import LocalImageStorage


def key():
    return f'coffeehub-managed/test/unit-images/1/{uuid4()}.png'


def test_atomic_write_identity_delete_and_reopen(tmp_path):
    store = LocalImageStorage(tmp_path)
    name = key()
    payload = b'normalized-image'
    digest = hashlib.sha256(payload).hexdigest()
    store.upload_bytes(name, payload)
    assert LocalImageStorage(tmp_path).inspect_object(name) == digest
    assert not list(tmp_path.rglob('.upload-*'))
    with pytest.raises(ValueError):
        store.upload_bytes(name, b'overwrite')
    with pytest.raises(ValueError):
        store.delete_object(name, 'incorrect')
    assert store.inspect_object(name) == digest
    store.delete_object(name, digest)
    store.delete_object(name, digest)
    assert store.inspect_object(name) is None


@pytest.mark.parametrize('name', ['../secret.png', '/tmp/p.png', 'C:/secret.png',
    'coffeehub-managed/test/unit-images/../x.png', r'coffeehub-managed\test\x.png',
    'coffeehub-managed/test/unit-images/1/%2e%2e.png'])
def test_invalid_paths_rejected(tmp_path, name):
    store = LocalImageStorage(tmp_path)
    for operation in (lambda: store.upload_bytes(name, b'x'), lambda: store.inspect_object(name),
                      lambda: store.delete_object(name, 'hash')):
        with pytest.raises(ValueError):
            operation()


def test_rename_failure_removes_only_own_temp(tmp_path, monkeypatch):
    store = LocalImageStorage(tmp_path)
    name = key()
    def fail(*args):
        raise OSError('rename failed')
    # Linux uses renameat2 through the storage adapter; patch the shared
    # operation so this fault is actually injected on both supported platforms.
    monkeypatch.setattr(store, '_rename', fail)
    with pytest.raises(OSError):
        store.upload_bytes(name, b'x')
    assert store.inspect_object(name) is None
    assert not list(tmp_path.rglob('.upload-*'))


@pytest.mark.skipif(os.name != 'posix', reason='Linux descriptor fallback')
@pytest.mark.parametrize('code', [22, 38, 95])
def test_no_replace_fallback_on_unsupported_mount(tmp_path, monkeypatch, code):
    import app.core.local_image_storage as storage
    from types import SimpleNamespace
    from unittest.mock import Mock
    monkeypatch.setattr(storage.ctypes, 'CDLL', lambda *args, **kwargs:
                        SimpleNamespace(renameat2=Mock(return_value=-1)))
    monkeypatch.setattr(storage.ctypes, 'get_errno', lambda: code)
    store = LocalImageStorage(tmp_path)
    name = key()
    original = b'original-normalized-image'
    digest = hashlib.sha256(original).hexdigest()
    store.upload_bytes(name, original)
    assert store.inspect_object(name) == digest
    with pytest.raises(ValueError):
        store.upload_bytes(name, b'must-not-overwrite')
    assert store.inspect_object(name) == digest
    assert not list(tmp_path.rglob('.upload-*'))
    store.delete_object(name, digest)
    assert store.inspect_object(name) is None


@pytest.mark.skipif(os.name != 'posix', reason='Linux descriptor fallback')
def test_failed_fallback_does_not_publish_or_leave_temp(tmp_path, monkeypatch):
    import app.core.local_image_storage as storage
    from types import SimpleNamespace
    from unittest.mock import Mock
    monkeypatch.setattr(storage.ctypes, 'CDLL', lambda *args, **kwargs:
                        SimpleNamespace(renameat2=Mock(return_value=-1)))
    monkeypatch.setattr(storage.ctypes, 'get_errno', lambda: 22)
    def fail(*args, **kwargs):
        raise OSError('hard links unavailable')
    monkeypatch.setattr(os, 'link', fail)
    store = LocalImageStorage(tmp_path)
    name = key()
    with pytest.raises(OSError):
        store.upload_bytes(name, b'test')
    assert store.inspect_object(name) is None
    assert not list(tmp_path.rglob('.upload-*'))


def test_symlink_or_junction_rejected(tmp_path):
    inside, outside = tmp_path / 'inside', tmp_path / 'outside'
    inside.mkdir()
    outside.mkdir()
    link = inside / 'coffeehub-managed'
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        # Windows directory junctions do not require symlink privileges.
        import subprocess
        result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(outside)], capture_output=True)
        if result.returncode:
            pytest.skip('No link/junction support on this filesystem')
    try:
        with pytest.raises(ValueError):
            LocalImageStorage(inside).upload_bytes(key(), b'x')
        with pytest.raises(ValueError):
            LocalImageStorage(link)
        assert not list(outside.iterdir())
    finally:
        if link.is_symlink():
            link.unlink()
        else:
            os.rmdir(link)


def test_local_context_does_not_initialize_gcs(isolated_app, tmp_path, monkeypatch):
    from app.services import image_service
    from unittest.mock import Mock
    for name, value in {'IMAGE_STORAGE_BACKEND': 'local', 'IMAGE_STORAGE_ENABLED': True,
                        'IMAGE_STORAGE_SCOPE': 'unit-images', 'APP_ENV': 'test', 'IMAGE_ROOT': str(tmp_path)}.items():
        monkeypatch.setattr(image_service.settings, name, value, raising=False)
    fake = Mock(side_effect=AssertionError('GCS must not be used'))
    monkeypatch.setattr(image_service, 'gcs_storage', fake)
    assert image_service._storage()[:4] == ('local', 'unit-images', None, 'test')
    assert image_service._grace().days >= 30
    fake.assert_not_called()


from tests.unit.test_account_permissions import isolated_app


def test_directory_exchange_during_read_cannot_escape_root(tmp_path, monkeypatch):
    inside = tmp_path / 'inside'
    inside.mkdir(exist_ok=True)
    store = LocalImageStorage(inside)
    name = key()
    store.upload_bytes(name, b'original')
    parent = (inside / name).parent
    moved = parent.with_name('moved')
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / Path(name).name).write_bytes(b'outside')
    original = store._read
    attempted = []
    def exchange(directory, descriptor, filename):
        try:
            parent.rename(moved)
        except PermissionError:
            attempted.append('blocked')
        else:
            attempted.append('anchored')
            parent.symlink_to(outside, target_is_directory=True)
        return original(directory, descriptor, filename)
    monkeypatch.setattr(store, '_read', exchange)
    assert store.inspect_object(name) == hashlib.sha256(b'original').hexdigest()
    assert attempted in (['blocked'], ['anchored'])
    assert (outside / Path(name).name).read_bytes() == b'outside'


@pytest.mark.skipif(os.name != 'nt', reason='Windows handle semantics')
def test_verified_delete_handle_cannot_be_replaced(tmp_path, monkeypatch):
    import app.core.local_image_storage as storage
    store = LocalImageStorage(tmp_path)
    name = key()
    store.upload_bytes(name, b'original')
    replacement = tmp_path / 'replacement'
    replacement.write_bytes(b'changed')
    original_delete = storage._windows_delete
    def replace_then_delete(handle):
        with pytest.raises(PermissionError):
            os.replace(replacement, tmp_path / name)
        original_delete(handle)
    monkeypatch.setattr(storage, '_windows_delete', replace_then_delete)
    store.delete_object(name, hashlib.sha256(b'original').hexdigest())
    assert replacement.read_bytes() == b'changed'
    assert store.inspect_object(name) is None
