# Copyright (c) 2026 NASK. All rights reserved.

from __future__ import annotations

import contextlib
import datetime as dt
import errno
import io
import itertools
import os
import random
import stat
import sys
import tempfile
import time
from collections.abc import (
    Callable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from pathlib import Path
from typing import (
    Literal,
    Union,
    cast,
)
from unittest.mock import (
    ANY,
    MagicMock,
    call,
)

import pytest

from n6lib.common_helpers import (
    as_bytes,
    call_in_separate_thread,
)
from n6lib.file_helpers import (
    ATOMIC_WRITER_MODES,
    AnyPath,
    AtomicWriterProvider,
    AtomicWriterTextMode,
    AtomicWriterBinaryMode,
    AtomicWriterMode,
    flush_and_fsync_file,
    fsync_dir,
)


#
# Global constants and fixtures
#


VALID_TEXT_MODE_VALUES: Sequence[AtomicWriterTextMode] = ['w', 'wt', 'tw']
VALID_BINARY_MODE_VALUES: Sequence[AtomicWriterBinaryMode] = ['wb', 'bw']
VALID_MODE_VALUES: Sequence[AtomicWriterMode] = [
    *VALID_TEXT_MODE_VALUES,
    *VALID_BINARY_MODE_VALUES
]

assert set(VALID_MODE_VALUES) == set(ATOMIC_WRITER_MODES), "test module's self-test"
assert set(VALID_BINARY_MODE_VALUES).issubset(ATOMIC_WRITER_MODES), "test module's self-test"
assert set(VALID_TEXT_MODE_VALUES).issubset(ATOMIC_WRITER_MODES), "test module's self-test"
assert all('b' in mode for mode in VALID_BINARY_MODE_VALUES), "test module's self-test"
assert all('b' not in mode for mode in VALID_TEXT_MODE_VALUES), "test module's self-test"


@pytest.fixture(params=[True, False])
def dest_already_exists(request) -> bool:
    """Whether, initially, the destination path exists or not."""
    return request.param


@pytest.fixture
def relative_dest_parent(request) -> Path | str:
    """Destination's parent (relative; to be created on top of `tmp_path`)."""
    return 'some-dir'


@pytest.fixture
def dest_path(tmp_path, dest_already_exists, relative_dest_parent) -> Path:
    """Resolved destination path (already existing or not-yet-existing)."""
    assert not Path(relative_dest_parent).is_absolute(), (
        "tests' internal contract"
    )
    dest_dir = tmp_path.resolve(strict=True) / relative_dest_parent
    dest_dir.mkdir(parents=True)
    dest_path = dest_dir / 'our-destination-file'
    if dest_already_exists:
        dest_path.touch()

    resolved_temp_dir = Path(tempfile.gettempdir()).resolve(strict=True)
    assert not dest_path.is_relative_to(resolved_temp_dir), (
        # It must not be a subpath of resolved `tempfile.gettempdir()` --
        # as we want to preserve, for most tests, the typical behavior of
        # `do_fsync=auto` (specific to *non-temporary* destination paths).
        "tests' internal contract"
    )
    assert dest_path == dest_path.resolve(), (
        "tests' internal contract"
    )
    return dest_path


@pytest.fixture(autouse=True)
def patch_tempdir_path(tmp_path, monkeypatch) -> None:
    """To avoid making `dest_path` a subpath of `tempfile.gettempdir()`..."""
    new_tempdir_path = (tmp_path / 'patched-tempdir').resolve()
    new_tempdir_path.mkdir()
    monkeypatch.setattr('tempfile.gettempdir', lambda: str(new_tempdir_path))

    assert (
        Path(tempfile.gettempdir()).resolve(strict=True) == new_tempdir_path
    ), "tests' internal contract"


@pytest.fixture(params=VALID_MODE_VALUES)
def mode(request) -> AtomicWriterMode:
    """`mode` argument to `AtomicWriterProvider`."""
    return request.param


@pytest.fixture
def content(mode) -> str | bytes:
    """Sample text or binary content."""
    if 'b' in mode:
        return b'\x00\x01\xfe\xff \n\n\n \xdd'
    else:
        return "żółw\n gęś\n"


@pytest.fixture(params=[
    ZeroDivisionError('oops'),
    OSError(2, 'Niestety!'),
    KeyboardInterrupt(),
])
def exception(request) -> BaseException:
    """Arbitrary exception that can prevent destination commit."""
    return request.param


#
# Actual tests
#


class TestDestinationPath:

    def test_accepts_str_path(self, dest_path, mode):
        inst = AtomicWriterProvider(
            str(dest_path), mode,
        )
        assert inst.dest_path == dest_path

    def test_accepts_bytes_path(self, dest_path, mode):
        inst = AtomicWriterProvider(
            os.fsencode(dest_path), mode,
        )
        assert inst.dest_path == dest_path

    def test_accepts_path_object(self, dest_path, mode):
        inst = AtomicWriterProvider(
            dest_path, mode,
        )
        assert inst.dest_path == dest_path

    def test_accepts_custom_path_like(self, dest_path, mode):
        class P:
            def __fspath__(self):
                return os.fsencode(dest_path)

        inst = AtomicWriterProvider(
            P(), mode,
        )
        assert inst.dest_path == dest_path

    @pytest.mark.parametrize('bad_file_arg', [
        42,
        tempfile.TemporaryFile(),
        object(),
        None,
    ])
    def test_non_path_like_type_fails_immediately(self, bad_file_arg, mode):
        with pytest.raises(TypeError, match='not a str/bytes/os.PathLike'):
            AtomicWriterProvider(   # type: ignore
                bad_file_arg, mode,
            )

    def test_path_with_symlink_to_dest_file_is_resolved(
        self, tmp_path, dest_path, mode,
    ):
        link = tmp_path / 'link-to-dest-file'
        link.symlink_to(dest_path)
        inst = AtomicWriterProvider(
            link, mode,
        )
        assert inst.dest_path == dest_path

    @pytest.mark.parametrize(
        'link_target_is_dest_parent_itself', [True, False],
    )
    def test_path_with_symlink_to_dest_file_ancestor_is_resolved(
        self, tmp_path, dest_path, mode, link_target_is_dest_parent_itself,
    ):
        link_target = (
            dest_path.parent if link_target_is_dest_parent_itself
            else dest_path.parent.parent
        )
        link = tmp_path / 'link-to-ancestor'
        link.symlink_to(link_target)
        dest_tail_path = dest_path.relative_to(link_target)
        detour = link / dest_tail_path
        inst = AtomicWriterProvider(
            detour, mode,
        )
        assert inst.dest_path == dest_path

    def test_path_with_dotdot_is_resolved(self, dest_path, mode):
        (dest_path.parent / 'sub').mkdir()
        detour = dest_path.parent / 'sub' / '..' / dest_path.name
        inst = AtomicWriterProvider(
            detour, mode,
        )
        assert inst.dest_path == dest_path
        assert '..' not in inst.dest_path.parts

    def test_relative_path_is_resolved_to_absolute(
        self, dest_path, monkeypatch, mode,
    ):
        monkeypatch.chdir(dest_path.parent)
        inst = AtomicWriterProvider(
            dest_path.name, mode,
        )
        assert inst.dest_path.is_absolute()
        assert inst.dest_path == dest_path

    def test_path_with_missing_parent_dir_fails_immediately(
        self, tmp_path, mode,
    ):
        path = tmp_path / 'no_such_dir' / 'file'
        with pytest.raises(FileNotFoundError):
            AtomicWriterProvider(
                path, mode,
            )

    def test_non_regular_file_path_fails_immediately(self, tmp_path, mode):
        dir_path = tmp_path / 'a_dir'
        dir_path.mkdir()
        with pytest.raises(OSError, match='not a regular file'):
            AtomicWriterProvider(
                dir_path, mode,
            )


class TestDestinationCommitAndRollback:

    def test_dest_has_new_content_after_clean_exit(
        self, dest_path, mode, content,
    ):
        with AtomicWriterProvider(dest_path, mode) as f:
            f.write(content)
        assert dest_path.read_bytes() == as_bytes(content)
        assert AtomicWriterProvider.actually_written(f)

    @pytest.mark.parametrize('dest_already_exists', [True])
    def test_existing_dest_untouched_until_clean_exit_then_overwritten(
        self, dest_path, mode, content,
    ):
        dest_path.write_bytes(b'original')
        initial_mtime = dest_path.stat().st_mtime

        with AtomicWriterProvider(dest_path, mode) as f:
            time.sleep(0.01)
            f.write(content)
            f.flush()
            # Destination not touched at all, yet...
            assert dest_path.read_bytes() == b'original' != as_bytes(content)
            assert dest_path.stat().st_mtime == initial_mtime

        # ...and then: modified on *clean* exit.
        assert dest_path.read_bytes() == as_bytes(content)
        assert dest_path.stat().st_mtime > initial_mtime
        assert AtomicWriterProvider.actually_written(f)

    @pytest.mark.parametrize('dest_already_exists', [False])
    def test_initially_non_existent_dest_not_created_until_clean_exit(
        self, dest_path, mode, content,
    ):
        with AtomicWriterProvider(dest_path, mode) as f:
            f.write(content)
            f.flush()
            # Destination not created yet...
            assert not dest_path.exists()

        # ...and then: created on *clean* exit.
        assert dest_path.read_bytes() == as_bytes(content)
        assert AtomicWriterProvider.actually_written(f)

    @pytest.mark.parametrize('dest_already_exists', [True])
    def test_lack_of_explicit_writes_still_overwrites_existing_dest(
        self, dest_path, mode,
    ):
        dest_path.write_bytes(b'original')
        with AtomicWriterProvider(dest_path, mode) as f:
            pass
        assert dest_path.read_bytes() == b''
        assert AtomicWriterProvider.actually_written(f)

    @pytest.mark.parametrize('dest_already_exists', [True])
    def test_exit_with_exception_never_touches_existing_dest(
        self, dest_path, mode, content, exception,
    ):
        dest_path.write_bytes(b'original')
        initial_mtime = dest_path.stat().st_mtime

        with pytest.raises(type(exception)):
            with AtomicWriterProvider(dest_path, mode) as f:
                time.sleep(0.01)
                f.write(content)
                f.flush()
                # Destination not touched at all...
                assert dest_path.read_bytes() == b'original' != as_bytes(content)
                assert dest_path.stat().st_mtime == initial_mtime
                raise exception

        # ...and nothing changed on *non*-clean exit.
        assert dest_path.read_bytes() == b'original'
        assert dest_path.stat().st_mtime == initial_mtime
        assert not AtomicWriterProvider.actually_written(f)

    @pytest.mark.parametrize('dest_already_exists', [False])
    def test_exit_with_exception_preserves_non_existence_of_dest(
        self, dest_path, mode, content, exception,
    ):
        with pytest.raises(type(exception)):
            with AtomicWriterProvider(dest_path, mode) as f:
                f.write(content)
                raise exception
        assert not dest_path.exists()
        assert not AtomicWriterProvider.actually_written(f)

    @pytest.mark.parametrize('dest_already_exists', [True])
    def test_exit_with_exception_preserves_existing_empty_dest(
        self, dest_path, mode, content, exception,
    ):
        assert dest_path.read_bytes() == b'', "test's prerequisite"
        with pytest.raises(type(exception)):
            with AtomicWriterProvider(dest_path, mode) as f:
                f.write(content)
                raise exception
        assert dest_path.read_bytes() == b''
        assert not AtomicWriterProvider.actually_written(f)

    def test_calling_actually_written_method_via_instance_is_also_ok(
        self, dest_path, mode, content,
    ):
        inst = AtomicWriterProvider(dest_path, mode)
        with inst as f:
            f.write(content)
        assert inst.actually_written(f)

    def test_calling_actually_written_method_with_wrong_argument_fails_immediately(
        self,
    ):
        with pytest.raises(RuntimeError, match='unknown write status'):
            assert AtomicWriterProvider.actually_written(io.BytesIO())

    def test_calling_actually_written_method_too_early_fails_immediately(
        self, dest_path, mode,
    ):
        with AtomicWriterProvider(dest_path, mode) as f:
            with pytest.raises(RuntimeError, match='unknown write status'):
                assert AtomicWriterProvider.actually_written(f)


class TestFsyncOnCommitIfShould:

    # * Class-local fixtures:

    @pytest.fixture
    def patched_flush_and_fsync_file(self, monkeypatch) -> MagicMock:
        spy = MagicMock(wraps=flush_and_fsync_file)
        monkeypatch.setattr('n6lib.file_helpers.flush_and_fsync_file', spy)
        return spy

    @pytest.fixture
    def patched_fsync_dir(self, monkeypatch) -> MagicMock:
        spy = MagicMock(wraps=fsync_dir)
        monkeypatch.setattr('n6lib.file_helpers.fsync_dir', spy)
        return spy

    @pytest.fixture
    def patched_os_fsync(self, monkeypatch) -> MagicMock:
        spy = MagicMock(wraps=os.fsync)
        monkeypatch.setattr('os.fsync', spy)
        return spy

    @pytest.fixture
    def relevant_funcs_spy(
        self,
        patched_flush_and_fsync_file,
        patched_fsync_dir,
        patched_os_fsync,
    ) -> MagicMock:
        spy = MagicMock(name='relevant_calls')
        spy.attach_mock(patched_flush_and_fsync_file, 'flush_and_fsync_file')
        spy.attach_mock(patched_fsync_dir, 'fsync_dir')
        spy.attach_mock(patched_os_fsync, 'os_fsync')
        return spy

    @pytest.fixture(params=[
        dict(),  # <- `do_fsync` argument's default is "auto"
        dict(do_fsync='auto'),
    ])
    def auto_fsync_kw(self, request) -> Mapping[str, Literal['auto']]:
        return request.param

    @pytest.fixture
    def get_resolved_tempdir_path(self) -> Callable[..., Path]:
        def get_current_tempdir_path_impl(*, strict):
            return Path(tempfile.gettempdir()).resolve(strict=strict)
        return get_current_tempdir_path_impl

    @pytest.fixture
    def relative_dest_parent(self) -> Path:
        # Note: this one overrides the global `relative_dest_parent` fixture.
        return Path('some') / 'tmp' / 'foo' / 'bar' / 'spam' / 'dest-parent'

    @pytest.fixture
    def dest_under_tempdir(
        self, request, monkeypatch, dest_path, get_resolved_tempdir_path,
    ) -> bool | Literal['tempdir_is_dest_parent_itself']:
        # Needs to be parametrized on a per-test basis (with `indirect=True`).
        dest_under_tempdir = request.param
        if dest_under_tempdir:
            monkeypatch.setattr(
                'tempfile.gettempdir',
                lambda: str(
                    dest_path.parent
                    if dest_under_tempdir == 'tempdir_is_dest_parent_itself'
                    else dest_path.parent.parent.parent
                ),
            )
            tdp = get_resolved_tempdir_path(strict=True)
            assert dest_path.is_relative_to(tdp), "test's prerequisite"
            assert 'tmp' in tdp.parts, "test's prerequisite"
        else:
            tdp = get_resolved_tempdir_path(strict=True)
            assert not dest_path.is_relative_to(tdp), "test's prerequisite"
        return dest_under_tempdir

    # * Actual tests:

    # (Note: on *non*-clean exit, no destination changes are expected
    # -- so it is *unimportant* whether `fsync` is called then or not.
    # Therefore, we do *not* test that.)

    @pytest.mark.parametrize(
        'dest_under_tempdir',
        [True, 'tempdir_is_dest_parent_itself', False],
        indirect=True,
    )
    def test_do_fsync_being_true_always_fsyncs_tmp_file_and_dest_dir(
        self, dest_path, mode, content,
        relevant_funcs_spy, dest_under_tempdir,
    ):
        with AtomicWriterProvider(dest_path, mode, do_fsync=True) as f:
            f.write(content)
            fd = f.fileno()
            assert not relevant_funcs_spy.mock_calls
        assert relevant_funcs_spy.mock_calls == [
            call.flush_and_fsync_file(ANY),
            call.os_fsync(fd),  # flush_and_fsync_file → os.fsync(tmp_file_fd)
            call.fsync_dir(dest_path.parent),
            call.os_fsync(ANY),  # fsync_dir → os.fsync(dir_fd)
        ]
        assert dest_path.read_bytes() == as_bytes(content)

    @pytest.mark.parametrize(
        'dest_under_tempdir',
        [True, 'tempdir_is_dest_parent_itself', False],
        indirect=True,
    )
    def test_do_fsync_being_false_never_fsyncs_tmp_file_or_dest_dir(
        self, dest_path, mode, content,
        relevant_funcs_spy, dest_under_tempdir,
    ):
        with AtomicWriterProvider(dest_path, mode, do_fsync=False) as f:
            f.write(content)
            assert not relevant_funcs_spy.mock_calls
        assert not relevant_funcs_spy.mock_calls
        assert dest_path.read_bytes() == as_bytes(content)

    @pytest.mark.parametrize(
        'dest_under_tempdir',
        [False],
        indirect=True,
    )
    def test_do_fsync_being_auto_does_fsync_if_dest_is_not_under_tempdir(
        self, dest_path, mode, content,
        relevant_funcs_spy, auto_fsync_kw,
        get_resolved_tempdir_path, dest_under_tempdir,
    ):
        assert not dest_under_tempdir, "test's prerequisite"
        with AtomicWriterProvider(dest_path, mode, **auto_fsync_kw) as f:
            f.write(content)
            fd = f.fileno()
            assert not relevant_funcs_spy.mock_calls
        assert relevant_funcs_spy.mock_calls == [
            call.flush_and_fsync_file(ANY),
            call.os_fsync(fd),  # flush_and_fsync_file → os.fsync(tmp_file_fd)
            call.fsync_dir(dest_path.parent),
            call.os_fsync(ANY),  # fsync_dir → os.fsync(dir_fd)
        ]
        assert dest_path.read_bytes() == as_bytes(content)

    @pytest.mark.parametrize(
        'dest_under_tempdir',
        [True, 'tempdir_is_dest_parent_itself'],
        indirect=True,
    )
    def test_do_fsync_being_auto_does_not_fsync_if_dest_is_under_typical_tempdir(
        self, dest_path, mode, content,
        relevant_funcs_spy, auto_fsync_kw,
        get_resolved_tempdir_path, dest_under_tempdir,
    ):
        assert dest_under_tempdir, "test's prerequisite"
        with AtomicWriterProvider(dest_path, mode, **auto_fsync_kw) as f:
            f.write(content)
            assert not relevant_funcs_spy.mock_calls
        assert not relevant_funcs_spy.mock_calls
        assert dest_path.read_bytes() == as_bytes(content)

    def test_do_fsync_being_auto_does_fsync_if_dest_is_under_tempdir_without_tmp_segment(
        self, monkeypatch, dest_path, mode, content,
        relevant_funcs_spy, auto_fsync_kw, get_resolved_tempdir_path,
    ):
        # (`tempfile.gettempdir()` returning "/" is unlikely, but here
        # we just need a path which does *not* include a `tmp` segment,
        # but *is* an ancestor of `dest_path`)
        monkeypatch.setattr(
            'tempfile.gettempdir',
            lambda: '/',
        )
        tdp = get_resolved_tempdir_path(strict=True)
        assert dest_path.is_relative_to(tdp), "test's prerequisite"
        assert 'tmp' not in tdp.parts, "test's prerequisite"

        with AtomicWriterProvider(dest_path, mode, **auto_fsync_kw) as f:
            f.write(content)
            fd = f.fileno()
            assert not relevant_funcs_spy.mock_calls
        assert relevant_funcs_spy.mock_calls == [
            call.flush_and_fsync_file(ANY),
            call.os_fsync(fd),  # flush_and_fsync_file → os.fsync(tmp_file_fd)
            call.fsync_dir(dest_path.parent),
            call.os_fsync(ANY),  # fsync_dir → os.fsync(dir_fd)
        ]
        assert dest_path.read_bytes() == as_bytes(content)

    def test_do_fsync_being_auto_recognizes_tempdir_via_resolved_path(
        self, tmp_path, monkeypatch, dest_path, mode, content,
        relevant_funcs_spy, auto_fsync_kw, get_resolved_tempdir_path,
    ):
        real_tempdir = dest_path.parent
        link_parent = tmp_path / 'symlinked-tempdir-root'
        link_parent.mkdir()
        tempdir_link = link_parent / 'tempdir-link'
        tempdir_link.symlink_to(real_tempdir)
        monkeypatch.setattr(
            'tempfile.gettempdir',
            lambda: str(tempdir_link),
        )
        raw_tdp = Path(tempfile.gettempdir())
        resolved_tdp = get_resolved_tempdir_path(strict=True)
        assert not dest_path.is_relative_to(raw_tdp), "test's prerequisite"
        assert dest_path.is_relative_to(resolved_tdp), "test's prerequisite"
        assert 'tmp' in resolved_tdp.parts, "test's prerequisite"

        with AtomicWriterProvider(dest_path, mode, **auto_fsync_kw) as f:
            f.write(content)
            assert not relevant_funcs_spy.mock_calls
        assert not relevant_funcs_spy.mock_calls
        assert dest_path.read_bytes() == as_bytes(content)

    def test_do_fsync_being_auto_treats_non_resolvable_tempdir_as_non_temporary(
        self, monkeypatch, dest_path, mode, content,
        relevant_funcs_spy, auto_fsync_kw, get_resolved_tempdir_path,
    ):
        monkeypatch.setattr(
            'tempfile.gettempdir',
            lambda: str(dest_path.parent / 'non-existent-segment' / '..'),
        )
        with pytest.raises(OSError):
            get_resolved_tempdir_path(strict=True)
        non_strict_tdp = get_resolved_tempdir_path(strict=False)
        assert dest_path.is_relative_to(non_strict_tdp), "test's prerequisite"
        assert 'tmp' in non_strict_tdp.parts, "test's prerequisite"

        with AtomicWriterProvider(dest_path, mode, **auto_fsync_kw) as f:
            f.write(content)
            fd = f.fileno()
            assert not relevant_funcs_spy.mock_calls
        assert relevant_funcs_spy.mock_calls == [
            call.flush_and_fsync_file(ANY),
            call.os_fsync(fd),  # flush_and_fsync_file -> os.fsync(tmp_file_fd)
            call.fsync_dir(dest_path.parent),
            call.os_fsync(ANY),  # fsync_dir -> os.fsync(dir_fd)
        ]
        assert dest_path.read_bytes() == as_bytes(content)


class TestModeAndWrittenContent:

    @pytest.mark.parametrize('mode', VALID_TEXT_MODE_VALUES)
    def test_text_mode_accepts_str_content(
        self, dest_path, mode: AtomicWriterTextMode,
    ):
        with AtomicWriterProvider(dest_path, mode) as f:
            f.write('some text')
        assert dest_path.read_bytes() == b'some text'

    @pytest.mark.parametrize('mode', VALID_TEXT_MODE_VALUES)
    def test_text_mode_rejects_bytes_content(
        self, dest_path, mode: AtomicWriterTextMode,
    ):
        with AtomicWriterProvider(dest_path, mode) as f:
            with pytest.raises(TypeError):
                f.write(b'some bytes')  # type: ignore[arg-type,call-overload]
        assert dest_path.read_bytes() == b''

    @pytest.mark.parametrize('mode', VALID_TEXT_MODE_VALUES)
    def test_text_encoding_defaults_to_utf8(
        self, dest_path, mode: AtomicWriterTextMode,
    ):
        text = 'żółw'
        with AtomicWriterProvider(dest_path, mode) as f:
            f.write(text)
        assert dest_path.read_bytes() == text.encode('utf-8')

    @pytest.mark.parametrize('mode', VALID_TEXT_MODE_VALUES)
    def test_explicit_text_encoding_overrides_default(
        self, dest_path, mode: AtomicWriterTextMode,
    ):
        text = 'żółw'
        with AtomicWriterProvider(dest_path, mode, encoding='iso-8859-2') as f:
            f.write(text)
        assert dest_path.read_bytes() == text.encode('iso-8859-2')
        assert dest_path.read_bytes() != text.encode('utf-8')

    @pytest.mark.parametrize('mode', VALID_TEXT_MODE_VALUES)
    def test_text_mode_supports_custom_encode_error_handler(
        self, dest_path, mode: AtomicWriterTextMode,
    ):
        with AtomicWriterProvider(
            dest_path, mode, encoding='ascii', errors='replace',
        ) as f:
            f.write('żółw')
        assert dest_path.read_bytes() == b'???w'

    @pytest.mark.parametrize('mode', VALID_TEXT_MODE_VALUES)
    def test_text_mode_supports_custom_newline_translation(
        self, dest_path, mode: AtomicWriterTextMode,
    ):
        with AtomicWriterProvider(dest_path, mode, newline='\r\n') as f:
            f.write('a\nb\n')
        assert dest_path.read_bytes() == b'a\r\nb\r\n'

    @pytest.mark.parametrize('mode', VALID_BINARY_MODE_VALUES)
    def test_binary_mode_accepts_bytes_content(
        self, dest_path, mode: AtomicWriterBinaryMode,
    ):
        with AtomicWriterProvider(dest_path, mode) as f:
            f.write(b'\x00\x01\xfe\xff')
        assert dest_path.read_bytes() == b'\x00\x01\xfe\xff'

    @pytest.mark.parametrize('mode', VALID_BINARY_MODE_VALUES)
    def test_binary_mode_rejects_str_content(
        self, dest_path, mode: AtomicWriterBinaryMode,
    ):
        with AtomicWriterProvider(dest_path, mode) as f:
            with pytest.raises(TypeError):
                f.write('some text')  # type: ignore[arg-type,call-overload]
        assert dest_path.read_bytes() == b''

    @pytest.mark.parametrize('mode', VALID_BINARY_MODE_VALUES)
    @pytest.mark.parametrize('kwargs', [
        dict(encoding='iso-8859-2'),
        dict(errors='replace'),
        dict(newline='\r\n'),
    ])
    def test_binary_mode_with_text_mode_specific_argument_fails_immediately(
        self, dest_path, mode: AtomicWriterBinaryMode, kwargs,
    ):
        with pytest.raises(ValueError):
            AtomicWriterProvider(
                dest_path, mode, **kwargs,
            )

    def test_multiple_writes_always_compose_in_order(self, dest_path, mode):
        fmt = (
            b'%d'
            if 'b' in mode
            else '%d'
        )
        with AtomicWriterProvider(dest_path, mode) as f:
            f.write(fmt % 1)
            f.write(fmt % 2)
            f.write(fmt % 3)
        assert dest_path.read_bytes() == b'123'

    @pytest.mark.parametrize('mode', [
        'r', 'rb', 'a', 'ab', 'x', 'xb', 'r+', 'w+', 'wxb', '', None
    ])
    def test_unsupported_mode_fails_immediately(self, dest_path, mode):
        with pytest.raises(ValueError, match='is not supported'):
            AtomicWriterProvider(
                dest_path, mode,  # type: ignore
            )


class TestPreservingDestinationMetadata:

    @pytest.mark.parametrize('dest_already_exists', [True])
    @pytest.mark.parametrize('permissions', [0o640, 0o755])
    def test_permissions_are_preserved(
        self, dest_path, mode, content, permissions,
    ):
        os.chmod(dest_path, permissions)
        assert stat.S_IMODE(dest_path.stat().st_mode) == permissions

        with AtomicWriterProvider(dest_path, mode) as f:
            f.write(content)

        assert stat.S_IMODE(dest_path.stat().st_mode) == permissions

    @pytest.mark.skipif(
        not (hasattr(os, 'setxattr') and hasattr(os, 'getxattr')),
        reason='xattrs are not supported by this platform'
    )
    @pytest.mark.parametrize('dest_already_exists', [True])
    def test_xattrs_are_preserved(self, dest_path, mode, content):
        key = b'user.n6-atomic-writer-provider-test'
        value = b'value-kept-across-atomic-replace'
        try:
            os.setxattr(dest_path, key, value)
        except OSError as exc:
            if exc.errno in {errno.ENOTSUP, errno.EOPNOTSUPP, errno.EPERM, errno.EACCES}:
                pytest.skip(f'xattrs are unavailable in this environment: {exc}')
            raise
        assert os.getxattr(dest_path, key) == value

        with AtomicWriterProvider(dest_path, mode) as f:
            f.write(content)

        assert os.getxattr(dest_path, key) == value

    @pytest.mark.parametrize('dest_already_exists', [True])
    def test_ownership_is_preserved(
        self, dest_path, mode, content, _non_default_gid_of_dest,
    ):
        # Note: we cannot easily test if the owning *user* is preserved
        # -- so, at least, let us try to test if the owning *group* is.
        assert dest_path.stat().st_gid == _non_default_gid_of_dest

        with AtomicWriterProvider(dest_path, mode) as f:
            f.write(content)

        assert dest_path.stat().st_gid == _non_default_gid_of_dest

    # * `test_ownership_is_preserved()`-dedicated fixtures/helpers:

    @pytest.fixture
    def _non_default_gid_of_dest(self, dest_path, _default_gid) -> int:
        for gid in sorted(set(os.getgroups())):
            if gid == _default_gid:
                continue
            try:
                os.chown(dest_path, -1, gid)
            except OSError:
                continue
            return gid
        pytest.skip('cannot pick non-default gid to test ownership copying')

    @pytest.fixture
    def _default_gid(self, dest_path) -> int:
        gid = dest_path.stat().st_gid
        self._assert_gid_is_default_for_tmp_files(gid, dest_path)
        return gid

    @staticmethod
    def _assert_gid_is_default_for_tmp_files(gid: int, dest_path: Path):
        sibling_non_existent_path = dest_path.parent / '-non-existent-'
        assert not sibling_non_existent_path.exists(), 'internal prerequisite'
        with contextlib.suppress(ValueError):
            with AtomicWriterProvider(sibling_non_existent_path, 'wb') as f:
                assert Path(f.name).stat().st_gid == gid, 'internal prerequisite'
                raise ValueError


class TestContextManagerContract:

    def test_explicitly_not_reentrant(self, dest_path, mode):
        inst = AtomicWriterProvider(dest_path, mode)
        with inst:
            with pytest.raises(RuntimeError, match='already entered'):
                inst.__enter__()

    def test_reusable_after_clean_exit(self, dest_path, mode, content):
        inst = AtomicWriterProvider(dest_path, mode)

        with inst as f:
            f.write(content)
        after_1 = dest_path.read_bytes()
        with inst as f:
            f.write(content[::2])
        after_2 = dest_path.read_bytes()

        assert after_1 == as_bytes(content)
        assert after_2 == as_bytes(content[::2])

    def test_reusable_after_exit_with_exception(
        self, dest_already_exists, dest_path, mode, content, exception,
    ):
        if dest_already_exists:
            assert content != b'initial'
            dest_path.write_bytes(b'initial')
        inst = AtomicWriterProvider(dest_path, mode)

        with pytest.raises(type(exception)):
            with inst as f:
                f.write(content)
                raise exception
        with inst as f:
            f.write(content)

        assert dest_path.read_bytes() == as_bytes(content)

    def test_exit_without_enter_is_rejected(self, dest_path, mode):
        inst = AtomicWriterProvider(dest_path, mode)
        with pytest.raises(RuntimeError, match='is not entered'):
            inst.__exit__(None, None, None)

    def test_concurrent_enter_from_another_thread_is_rejected_and_does_not_interfere(
        self, dest_path, mode, content,
    ):
        inst = AtomicWriterProvider(dest_path, mode)
        result = []
        def try_enter():
            try:
                inst.__enter__()
                result.append('entered')
            except RuntimeError:
                result.append('rejected')

        with inst as f:
            f.write(content)
            call_in_separate_thread(try_enter)
            f.write(content)

        assert result == ['rejected']
        assert dest_path.read_bytes() == as_bytes(content * 2)


class TestTemporaryFileManagement:

    def test_tmp_file_lives_in_dest_dir(self, dest_path, mode):
        with AtomicWriterProvider(dest_path, mode) as f:
            assert Path(f.name).parent == dest_path.parent

    def test_tmp_file_name_starts_with_expected_prefix(self, dest_path, mode):
        prefix = AtomicWriterProvider._get_tmp_prefix(dest_path)
        with AtomicWriterProvider(dest_path, mode) as f:
            assert Path(f.name).name.startswith(prefix)

    def test_tmp_file_name_starts_with_dest_filename(self, dest_path, mode):
        with AtomicWriterProvider(dest_path, mode) as f:
            assert Path(f.name).name.startswith(dest_path.name)

    def test_no_tmp_file_left_after_clean_exit(
        self, dest_path, mode, content,
    ):
        prefix = AtomicWriterProvider._get_tmp_prefix(dest_path)
        with AtomicWriterProvider(dest_path, mode) as f:
            f.write(content)
        assert list(dest_path.parent.glob(f'{prefix}*')) == []

    def test_no_tmp_file_left_after_exit_with_exception(
        self, dest_path, mode, content, exception,
    ):
        prefix = AtomicWriterProvider._get_tmp_prefix(dest_path)
        with pytest.raises(type(exception)):
            with AtomicWriterProvider(dest_path, mode) as f:
                f.write(content)
                raise exception
        assert list(dest_path.parent.glob(f'{prefix}*')) == []

    def test_each_enter_creates_independent_tmp_file(self, dest_path, mode):
        inst = AtomicWriterProvider(dest_path, mode)
        with inst as f:
            first_tmp = f.name
        with inst as f:
            second_tmp = f.name
        assert first_tmp != second_tmp

    def test_tmp_filename_prefix_is_deterministic(self, dest_path):
        p1 = AtomicWriterProvider._get_tmp_prefix(dest_path)
        p2 = AtomicWriterProvider._get_tmp_prefix(dest_path)
        assert p1 == p2

    def test_tmp_filename_prefix_differs_for_different_dest_filenames(
        self, tmp_path,
    ):
        f1 = tmp_path / 'file1'
        f2 = tmp_path / 'file2'
        p1 = AtomicWriterProvider._get_tmp_prefix(f1)
        p2 = AtomicWriterProvider._get_tmp_prefix(f2)
        assert p1 != p2

    def test_tmp_filename_prefix_differs_for_different_dest_ancestor_paths(
        self, tmp_path,
    ):
        d1 = tmp_path / 'dir1'
        d2 = tmp_path / 'dir2'
        d1.mkdir()
        d2.mkdir()
        p1 = AtomicWriterProvider._get_tmp_prefix(d1 / 'same_name')
        p2 = AtomicWriterProvider._get_tmp_prefix(d2 / 'same_name')
        assert p1 != p2


class TestInitialCleanupOfStaleTemporaryFiles:

    # * Class-local helper:

    def _create_tmp_like_file(self, dest_path: Path, age_hours: int) -> Path:
        """Create a file, named like a temporary file, artificially aged."""
        age_seconds = age_hours * 3600

        prefix = AtomicWriterProvider._get_tmp_prefix(dest_path)
        tmp = dest_path.parent / f'{prefix}fake_stale'
        tmp.write_bytes(b'...temporary file content...')

        cur_time = time.time()
        mtime = cur_time - age_seconds
        os.utime(tmp, (cur_time, mtime))

        return tmp

    # * Actual tests:

    @pytest.mark.parametrize('age_hours', [
        # Default `stale_tmp_mtime_age` represents interval of 48h.
        49, 10000,
    ])
    def test_old_matching_files_are_removed(self, dest_path, mode, age_hours):
        tmp = self._create_tmp_like_file(dest_path, age_hours)
        AtomicWriterProvider(dest_path, mode)
        assert not tmp.exists()

    @pytest.mark.parametrize('age_hours', [
        # Default `stale_tmp_mtime_age` represents interval of 48h.
        -1, 0, 1, 47,
    ])
    def test_recent_matching_files_are_kept(self, dest_path, mode, age_hours):
        tmp = self._create_tmp_like_file(dest_path, age_hours)
        AtomicWriterProvider(dest_path, mode)
        assert tmp.exists()

    def test_disabled_with_none(self, dest_path, mode):
        tmp = self._create_tmp_like_file(dest_path, age_hours=49)
        AtomicWriterProvider(dest_path, mode, stale_tmp_mtime_age=None)
        assert tmp.exists()

    def test_custom_age_as_float_num_of_seconds(self, dest_path, mode):
        tmp = self._create_tmp_like_file(dest_path, age_hours=1)
        AtomicWriterProvider(dest_path, mode, stale_tmp_mtime_age=3594.99)
        assert not tmp.exists()

    def test_custom_age_as_int_num_of_seconds(self, dest_path, mode):
        tmp = self._create_tmp_like_file(dest_path, age_hours=2)
        AtomicWriterProvider(dest_path, mode, stale_tmp_mtime_age=7195)
        assert not tmp.exists()

    def test_custom_age_as_timedelta(self, dest_path, mode):
        tmp = self._create_tmp_like_file(dest_path, age_hours=1000)
        AtomicWriterProvider(
            dest_path, mode,
            stale_tmp_mtime_age=dt.timedelta(hours=999, minutes=55),
        )
        assert not tmp.exists()

    def test_non_matching_files_not_removed(self, dest_path, mode):
        unrelated = dest_path.parent / 'unrelated-file'
        unrelated.write_bytes(b'keep')
        old_time = time.time() - 360_000
        os.utime(unrelated, (old_time, old_time))
        AtomicWriterProvider(dest_path, mode)
        assert unrelated.exists()

    def test_cleanup_only_targets_same_dest_path(self, dest_path, mode):
        other_dest = dest_path.parent / 'other'
        other_dest.touch()
        tmp_for_other_dest = self._create_tmp_like_file(
            other_dest, age_hours=360_000,
        )
        AtomicWriterProvider(dest_path, mode)
        assert tmp_for_other_dest.exists()


class TestRepr:

    def test_outside_context_shows_dest_only(self, dest_path, mode):
        inst = AtomicWriterProvider(dest_path, mode)
        r = repr(inst)
        assert f'AtomicWriterProvider targeting {str(dest_path)!a}' in r
        assert 'via' not in r

    def test_inside_context_shows_dest_and_tmp(self, dest_path, mode):
        inst = AtomicWriterProvider(dest_path, mode)
        with inst as f:
            r = repr(inst)
        assert f'AtomicWriterProvider targeting {str(dest_path)!a}' in r
        assert f'via {f.name!a}' in r

    def test_after_exit_again_shows_dest_only(self, dest_path, mode):
        inst = AtomicWriterProvider(dest_path, mode)
        with inst as f:
            pass
        r = repr(inst)
        assert f'AtomicWriterProvider targeting {str(dest_path)!a}' in r
        assert 'via' not in r
        assert ascii(f.name) not in r


#
# Supplementary part: testing various combinations of arguments
#


#
# Helpers/constants


ArgValue = Union[
    AnyPath, str, int, float, None
]

ALL_SUPPORTED_OPEN_FUNC_SPECIFIC_ARG_NAMES: Sequence[str] = [
    'file', 'mode', 'buffering', 'encoding', 'errors', 'newline',
]

_ARG_NAME_TO_EXAMPLE_VALUES_SEQ: Mapping[str, Sequence[ArgValue]] = {
    'buffering': [-1, 0, 1, 42],
    'encoding': [None, 'utf-8', 'iso-8859-1'],
    'errors': [None, 'replace'],
    'newline': [None, '\r'],
}

_ARG_COMBINATIONS_CAUSING_VALUE_ERROR_ON_INIT: Sequence[Mapping[str, ArgValue]] = [
    # For text mode:
    *[
        {'mode': mode, 'buffering': 0}   # Cannot disable buffering for text I/O
        for mode in VALID_TEXT_MODE_VALUES
    ],

    # For binary mode:
    *[
        {'mode': mode, **some}
        for mode in VALID_BINARY_MODE_VALUES
        for some in (
            {'encoding': 'utf-8'},       # Only `encoding=None` is legal for binary I/O
            {'encoding': 'iso-8859-1'},
            {'errors': 'replace'},       # Only `errors=None` is legal for binary I/O
            {'newline': '\r'},           # Only `newline=None` is legal for binary I/O
        )
    ],
]

_ARG_COMBINATIONS_CAUSING_ENCODE_ERROR_ON_WRITE: Sequence[Mapping[str, ArgValue]] = [
    # Our test content ("żółw\n gęś\n") is unencodable with `iso-8859-1`.
    {
        'mode': mode,
        'encoding': 'iso-8859-1',
        'errors': None,   # Covers two `errors` variants: *unspecified* and *explicit None*
    }                     # (see use of `.get()` in `_includes_any_of_combinations()` below)
    for mode in VALID_TEXT_MODE_VALUES
]


def _includes_any_of_combinations(
    arg_mapping: Mapping[str, ArgValue],
    combinations: Sequence[Mapping[str, ArgValue]],
) -> bool:
    for c in combinations:
        # Here `.get(name)` is used deliberately: assuming `val` is None,
        # both *unspecified argument* and *argument being None* do match.
        if all(arg_mapping.get(name) == val for name, val in c.items()):
            return True
    return False

def valid(arg_mapping: Mapping[str, ArgValue]) -> bool:
    return not _includes_any_of_combinations(
        arg_mapping, _ARG_COMBINATIONS_CAUSING_VALUE_ERROR_ON_INIT,
    ) and not _includes_any_of_combinations(
        arg_mapping, _ARG_COMBINATIONS_CAUSING_ENCODE_ERROR_ON_WRITE,
    )

def causing_value_error_on_init(
    arg_mapping: Mapping[str, ArgValue],
) -> bool:
    return _includes_any_of_combinations(
        arg_mapping, _ARG_COMBINATIONS_CAUSING_VALUE_ERROR_ON_INIT,
    )

def causing_encode_error_on_write(
    arg_mapping: Mapping[str, ArgValue],
) -> bool:
    return _includes_any_of_combinations(
        arg_mapping, _ARG_COMBINATIONS_CAUSING_ENCODE_ERROR_ON_WRITE,
    ) and not _includes_any_of_combinations(
        arg_mapping, _ARG_COMBINATIONS_CAUSING_VALUE_ERROR_ON_INIT,
    )

def only_including_all_supported_open_func_specific_arguments(
    arg_mapping: Mapping[str, ArgValue],
) -> bool:
    arg_names = arg_mapping.keys()
    # (`file` argument is never present here, as it is added later...)
    assert 'file' not in arg_names, 'internal contract'
    return {'file', *arg_names} == {*ALL_SUPPORTED_OPEN_FUNC_SPECIFIC_ARG_NAMES}


def _generate_all_matching_arg_mappings(
    predicate: Callable[[Mapping[str, ArgValue]], bool],
) -> Iterator[Mapping[str, ArgValue]]:

    arg_name_to_val_seq: Mapping[str, Sequence[ArgValue]] = (
        _ARG_NAME_TO_EXAMPLE_VALUES_SEQ
    )
    arg_count: int
    arg_names: Iterable[str]
    arg_item_sequences: list[Sequence[tuple[str, ArgValue]]]
    arg_mapping_items: Iterable[tuple[str, ArgValue]]
    arg_mapping: Mapping[str, ArgValue]

    yielded = omitted = 0

    for arg_count in range(len(arg_name_to_val_seq) + 1):  # From 0 to max.
        for arg_names in itertools.combinations(arg_name_to_val_seq, arg_count):
            arg_item_sequences = [
                [('mode', val) for val in VALID_MODE_VALUES]
            ]
            arg_item_sequences.extend(
                [(name, val) for val in arg_name_to_val_seq[name]]
                for name in arg_names
            )
            for arg_mapping_items in itertools.product(*arg_item_sequences):
                arg_mapping = dict(arg_mapping_items)
                if predicate(arg_mapping):
                    yield arg_mapping
                    yielded += 1
                else:
                    omitted += 1

    assert yielded, "helper's self-test"
    assert yielded + omitted == 900, "helper's self-test"

_random_gen = random.Random()

def generate_arg_mappings(
    predicate: Callable[[Mapping[str, ArgValue]], bool],
    *,
    n: int,
) -> Iterable[Mapping[str, ArgValue]]:
    arg_mappings = list(_generate_all_matching_arg_mappings(predicate))
    # We acknowledge that the *randomness* introduced here might cause
    # the tests to fail in a *non-deterministic* manner *if* there is a
    # subtle bug in what is being tested. However, this approach allows
    # us to ultimately cover the *entire set* of generated combinations
    # of arguments (increasing the likelihood of detecting a regression)
    # without fully traversing that set each time... This seems like a
    # fair trade-off.
    return _random_gen.sample(arg_mappings, k=n)


#
# Actual test class


@pytest.mark.slow  # (Single cases aren't so slow, but there are plenty!)
@pytest.mark.filterwarnings("ignore:line buffering .* in binary mode")
class TestArgumentCombinations:

    # * Class-local fixtures:

    @pytest.fixture(params=[None])
    def missing_arg_name(self, request) -> str | None:
        return request.param

    @pytest.fixture
    def arguments(
        self, dest_path, arg_mapping, missing_arg_name,
    ) -> Mapping[str, ArgValue]:
        arguments = dict(file=dest_path, **arg_mapping)
        if missing_arg_name:
            del arguments[missing_arg_name]
        return arguments

    @pytest.fixture
    def mode(self, arguments) -> AtomicWriterMode:
        # Note: this one overrides the global `mode` fixture.
        return cast(AtomicWriterMode, arguments['mode'])

    @pytest.fixture
    def expected_content(self, arguments, content) -> bytes:
        if isinstance(content, bytes):
            expected_content = content
        else:
            encoding = arguments.get('encoding') or 'utf-8'
            errors = arguments.get('errors') or 'strict'
            assert isinstance(encoding, str), "tests' internal contract"
            assert isinstance(errors, str), "tests' internal contract"
            assert isinstance(content, str), "tests' internal contract"
            try:
                expected_content = content.encode(encoding, errors)
            except UnicodeEncodeError:
                expected_content = (
                    b'not important, as UnicodeEncodeError is expected'
                )
            if newline := arguments.get('newline'):
                repl = as_bytes(newline)
                expected_content = expected_content.replace(b'\n', repl)
        return expected_content

    @pytest.fixture(params=[True, False])
    def only_as_kwargs(self, request) -> bool:
        return request.param

    @pytest.fixture(params=[True, False])
    def pass_stale_tmp_mtime_age(self, request) -> bool:
        return request.param

    @pytest.fixture(params=[
        dict(),
        dict(do_fsync=True),
        dict(do_fsync=False),
        dict(do_fsync='auto'),
    ])
    def fsync_kw(self, request) -> Mapping[str, bool | Literal['auto']]:
        return request.param

    @pytest.fixture
    def args_and_kwargs(
        self, arguments, only_as_kwargs, pass_stale_tmp_mtime_age, fsync_kw,
    ) -> tuple[
        Sequence[ArgValue],
        Mapping[str, ArgValue],
    ]:
        args = []
        kwargs = dict(arguments)
        if not only_as_kwargs:
            unspecified = object()
            for name in ALL_SUPPORTED_OPEN_FUNC_SPECIFIC_ARG_NAMES:
                val = kwargs.pop(name, unspecified)
                if val is unspecified:
                    break
                args.append(val)
        if pass_stale_tmp_mtime_age:
            kwargs['stale_tmp_mtime_age'] = 123.456
        if fsync_kw:
            kwargs.update(fsync_kw)
        return args, kwargs

    @pytest.fixture
    def args(self, args_and_kwargs) -> Sequence[ArgValue]:
        return args_and_kwargs[0]

    @pytest.fixture
    def kwargs(self, args_and_kwargs) -> Mapping[str, ArgValue]:
        return args_and_kwargs[1]

    @pytest.fixture(params=[
        dict(closefd=True),
        dict(opener=None),
        dict(foo=42, bar='spam'),
    ])
    def example_unsupported_kwargs(self, request) -> Mapping[str, ArgValue]:
        return request.param

    # * Actual tests:

    @pytest.mark.parametrize('arg_mapping', [
        *generate_arg_mappings(valid, n=100),
    ])
    def test_valid_arguments(
        self, args, kwargs, dest_path, content, expected_content,
    ):
        with AtomicWriterProvider(*args, **kwargs) as f:
            f.write(content)
        assert dest_path.read_bytes() == expected_content

    @pytest.mark.xfail(
        # TODO: remove the `xfail` stuff when no longer needed...
        sys.version_info < (3, 10, 6),
        reason='minor bug in std lib, fixed in Python 3.10.6',
        raises=OSError,
    )
    @pytest.mark.parametrize('arg_mapping', [
        *generate_arg_mappings(causing_value_error_on_init, n=100),
    ])
    def test_arguments_causing_value_error_on_init(self, args, kwargs):
        with pytest.raises(ValueError):
            AtomicWriterProvider(*args, **kwargs)

    @pytest.mark.parametrize('arg_mapping', [
        *generate_arg_mappings(causing_encode_error_on_write, n=20),
    ])
    def test_arguments_causing_encode_error_on_write(
        self, args, kwargs, content,
    ):
        with AtomicWriterProvider(*args, **kwargs) as f:
            with pytest.raises(UnicodeEncodeError):
                f.write(content)

    @pytest.mark.parametrize('missing_arg_name', ['file'])
    @pytest.mark.parametrize('dest_path', ['irrelevant'])
    @pytest.mark.parametrize('only_as_kwargs', [True])
    @pytest.mark.parametrize('arg_mapping', [
        *generate_arg_mappings(valid, n=20),
    ])
    def test_missing_file_arg(self, args, kwargs):
        with pytest.raises(TypeError):
            AtomicWriterProvider(*args, **kwargs)

    @pytest.mark.parametrize('missing_arg_name', ['mode'])
    @pytest.mark.parametrize('dest_already_exists', ['irrelevant'])
    @pytest.mark.parametrize('arg_mapping', [
        *generate_arg_mappings(valid, n=20),
    ])
    def test_missing_mode_arg(self, args, kwargs):
        with pytest.raises(TypeError):
            AtomicWriterProvider(*args, **kwargs)

    @pytest.mark.parametrize('dest_already_exists', ['irrelevant'])
    @pytest.mark.parametrize('arg_mapping', [
        *generate_arg_mappings(
            only_including_all_supported_open_func_specific_arguments,
            n=20,
        ),
    ])
    def test_excessive_positional_arg(self, args, kwargs):
        with pytest.raises(TypeError):
            AtomicWriterProvider(*args, True, **kwargs)  # noqa

    @pytest.mark.parametrize('dest_already_exists', ['irrelevant'])
    @pytest.mark.parametrize('arg_mapping', [
        *generate_arg_mappings(valid, n=20),
    ])
    def test_unsupported_kwargs(
        self, args, kwargs, example_unsupported_kwargs,
    ):
        with pytest.raises(TypeError):
            AtomicWriterProvider(*args, **kwargs, **example_unsupported_kwargs)
