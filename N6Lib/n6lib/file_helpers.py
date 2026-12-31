# Copyright (c) 2024-2026 NASK. All rights reserved.

# mypy: disable_error_code = "no-untyped-call, no-untyped-def, overload-overlap, unused-ignore"

from __future__ import annotations

import contextlib
import copy
import dataclasses
import datetime as dt
import errno
import fcntl
import functools
import hashlib
import io
import math
import os
import random
import re
import secrets
import shutil
import sys
import tempfile
import threading
import time
import types
import weakref
from collections.abc import (
    Callable,
    Collection,
    Generator,
    Iterable,
    Iterator,
    Mapping,
    MutableMapping,
    Sequence,
)
from pathlib import (
    Path,
    PosixPath,
    PurePath,
)
from typing import (
    TYPE_CHECKING,
    BinaryIO,
    Any,
    ContextManager,
    Final,
    IO,
    Literal,
    NamedTuple,
    NoReturn,
    Union,
    cast,
    final,
    overload,
)

from typing_extensions import (
    Buffer,
    Self,
    TypeGuard,
)

from n6lib.class_helpers import attr_repr
from n6lib.common_helpers import (
    AtomicallySavedFile,
    RsyncFileContextManager,
    as_bytes,
    ascii_str,
    make_exc_ascii_str,
    open_file,
    read_file,
)
from n6lib.log_helpers import get_logger
from n6lib.typing_helpers import (
    EitherStrOrBytesT,
    HashObj,
    KwargsDict,
)


__all__ = [
    'AnyPath',
    'PureReaderMode',
    'AtomicWriterTextMode',
    'AtomicWriterBinaryMode',
    'AtomicWriterMode',

    'AtomicWriterProvider',

    'FileAccessor',
    'StampedFileAccessor',
    'SignedStampedFileAccessor',

    'HardenedBinaryWriter',
    'FilesystemExclusiveFlag',
    'FilesystemPathMapping',
    'as_path',
    'as_path_str',
    'flush_and_fsync_file',
    'fsync_dir',
    'read_chunks',
    'write_chunks',
    'write_byte_views',
    'as_byte_view',

    # TODO later: remove this deprecated tool.
    'AtomicallySavedFile',

    # Maybe TODO: deprecate and later remove?...
    'RsyncFileContextManager',

    # TODO: move the definitions of the following functions
    #       from `n6lib.common_helpers` into this module.
    'open_file',
    'read_file',
]


LOGGER = get_logger(__name__)


#
# Static typing helpers
#


# * Public:

AnyPath = Union[str, bytes, os.PathLike[str], os.PathLike[bytes]]

PureReaderMode = Literal['r', 'rt', 'tr', 'rb', 'br']

AtomicWriterTextMode = Literal['w', 'wt', 'tw']
AtomicWriterBinaryMode = Literal['wb', 'bw']
AtomicWriterMode = Literal[AtomicWriterTextMode, AtomicWriterBinaryMode]


# * Non-public, `FilesystemPathMapping`-related:

_Subtree = Union[
    Mapping[AnyPath, '_SubtreeOrFileContent'],
    Iterable[tuple[AnyPath, '_SubtreeOrFileContent']],
]
_SubtreeOrFileContent = Union[
    _Subtree,
    str,
    bytes,
    bytearray,
    memoryview,
]


#
# Constants
#


PURE_READER_MODES: Final[Collection[PureReaderMode]] = (
    'r', 'rt', 'tr', 'rb', 'br',
)
ATOMIC_WRITER_MODES: Final[Collection[AtomicWriterMode]] = (
    'w', 'wt', 'tw', 'wb', 'bw',
)
assert set(PURE_READER_MODES) == set(PureReaderMode.__args__)       # type: ignore[attr-defined]
assert set(ATOMIC_WRITER_MODES) == set(AtomicWriterMode.__args__)   # type: ignore[attr-defined]

SYSTEM_IOV_MAX: int
try:
    SYSTEM_IOV_MAX = os.sysconf('SC_IOV_MAX')
    if SYSTEM_IOV_MAX == -1:
        raise ValueError
except (ValueError, OSError):
    SYSTEM_IOV_MAX = 1024


#
# Atomic file operations
#


@final
class AtomicWriterProvider(contextlib.AbstractContextManager[
    IO[EitherStrOrBytesT]
]):

    """
    A tool for writing file content *atomically*, i.e., in an "all
    or nothing" manner (so that a file either gains a complete new
    content or is left intact).

    For example:

        with AtomicWriterProvider('/my/data', 'w') as f:
            f.write('123')
            f.write('abc')
            # At this point, the `/my/data` file still remains unchanged
            # (if it existed at all; if not, it is still non-existent).
            # And it will remain that way if an exception is raised here.
        # Now the `/my/data` file got, finally, a new content: `123abc`.

    What happens under the hood during the `with` block execution is the
    following... After the block is entered, any changes are written to
    a temporary file (auto-created in the directory the destination file
    resides in). And only when the block executes without an error, the
    final version of the file content becomes -- in an *atomic* manner --
    available under the destination path. *Note*: the atomicity guarantee
    relies on the operating system being *POSIX-compliant* regarding the
    `rename` operation being *atomic* within the same *local* filesystem.
    *Warning*: depending on various factors, the guarantee may *not* hold
    for a *network* or *FUSE* filesystem.

    If, initially, the destination path points to an *existing file*, the
    temporary file gains its *metadata* (permissions/etc.; also, the user
    and group ownership information is copied if only possible...) -- to
    make the new version of the destination file have the same metadata.

    ***

    The constructor accepts arguments similar to what built-in `open()`
    can take -- with the following differences:

    * `file` (1st argument) *cannot* be an *integer file descriptor* or
      a *file-like object* (i.e., it *must* be a `str`, `bytes` or other
      *path-like* object, e.g., a `pathlib.Path`; if not, `TypeError` is
      raised); the given path is automatically normalized to an absolute
      path, resolving any symlinks and eliminating any `..` segments (by
      using the `pathlib.Path.resolve()` method with `strict=False`);

    * `mode` (2nd argument) is obligatory (it has no default value), and
      must only be: `"w"` (alias `"wt"`/`"tw"`) or `"wb"` (alias `"bw"`);
      any other values cause `ValueError`;

    * if `mode` specifies the *text mode* (i.e., is `"w"`/`"wt"`/`"tw"`),
      `encoding` defaults to `"utf-8"`;

    * the `closefd` and `opener` arguments are *not* supported (passing
      them causes `TypeError`).

    Apart from the `open()`-specific arguments, two additional arguments
    are accepted, both optional and *keyword-only*: `stale_tmp_mtime_age`
    and `do_fsync`.

    The `stale_tmp_mtime_age` one is a `datetime.timedelta` object or a
    `float`/`int` number (representing a number of seconds), specifying
    the minimum age of temporary files (in terms of their modification
    times) that makes them subject to *auto-removal*. The mechanism is
    intended to prevent keeping stale temporary files (normally, they
    should always be automatically removed once become unneeded, but
    this *may not happen* if an abrupt event, such as SIGKILL, occurs
    in the meantime).

    This *auto-removal* mechanism is applied -- on every constructor call
    -- *only* to temporary files created during those earlier uses of the
    tool which concerned the same destination path (given as `file`). The
    default value of `stale_tmp_mtime_age` represents the interval of 48
    hours. If you want to disable the entire mechanism, set this argument
    to `None`.

    The `do_fsync` argument should be a `bool` flag or the literal string
    `"auto"` (which is the default). The argument determines whether to
    perform `fsync` operations on the destination file and on its parent
    directory. Calling `fsync` is *not* necessary for instant visibility
    of filesystem-level changes, but it increases the likelihood that the
    changes will be permanent in the event of a near system crash, sudden
    reboot, etc. Therefore, generally, performing those operations by this
    class's machinery is a good thing (even if it incurs some performance
    cost), except that they seem completely unnecessary if the destination
    is itself a *temporary* file.

    This is why the default value of the `do_fsync` argument is `"auto"`:
    it specifies that `fsync` shall be performed *unless* the destination
    file is placed anywhere within the system's *directory for temporary
    files*. To be more precise: for `do_fsync="auto"`, the said `fsync`
    operations will be *skipped* if the destination path (adjusted with
    `pathlib.Path.resove()`) turns out to be a -- direct or indirect --
    subpath of the directory path obtained with `tempfile.gettempdir()`
    (adjusted with `pathlib.Path.resove(strict=True)`) *and* the latter
    path includes -- at any level -- an ancestor directory whose name is
    `tmp` (thanks to this heuristic, the `fsync` operations, by default,
    are *skipped* only if it is quite obvious that the destination file
    is a *temporary* one; in all other cases they are performed).

    ***

    As a *context manager*, every instance of `AtomicWriterProvider` is:

    * *not* reentrant, that is, after `__enter__()`, another `__enter__()`
      on the same instance is *disallowed* until `__exit__()` is executed
      (a violation of this constraint will cause `RuntimeError`);

    * reusable, that is, after `__exit__()`, another `__enter__()` is *OK*
      (then a *new* temporary file will be created, completely independent
      of the previous one).

    The check whether the context is not already entered (performed near
    the beginning of the `__enter__()` method execution) is thread-safe,
    so that *concurrent* attempts to enter the context are guaranteed to
    cause `RuntimeError` -- without the risk of putting the instance into
    an incorrect state or interfering with its current operations.
    """

    if TYPE_CHECKING:

        #
        # Public constructor interface

        @overload
        def __new__(
            cls,
            file: AnyPath,
            mode: AtomicWriterTextMode,
            buffering: int = -1,
            encoding: str | None = 'utf-8',
            errors: str | None = None,
            newline: Literal['', '\n', '\r', '\r\n'] | None = None,
            *,
            stale_tmp_mtime_age: dt.timedelta | float | int | None = (
                dt.timedelta(hours=48)
            ),
            do_fsync: bool | Literal['auto'] = 'auto',
        ) -> AtomicWriterProvider[str]: ...

        @overload
        def __new__(
            cls,
            file: AnyPath,
            mode: AtomicWriterBinaryMode,
            buffering: int = -1,
            encoding: None = None,
            errors: None = None,
            newline: None = None,
            *,
            stale_tmp_mtime_age: dt.timedelta | float | int | None = (
                dt.timedelta(hours=48)
            ),
            do_fsync: bool | Literal['auto'] = 'auto',
        ) -> AtomicWriterProvider[bytes]: ...

        # *Note*: some type checking tools (namely: PyCharm) are unhappy
        # without the following overload, yet for `mypy` it is redundant
        # (and `mypy` seems to be *right* about this...). Anyway, that's
        # why the `disable_error_code "overload-overlap"` mypy directive
        # is placed in a comment near the beginning of this file. ¯\_(ツ)_/¯
        @overload
        def __new__(
            cls,
            file: AnyPath,
            mode: AtomicWriterMode,
            buffering: int = -1,
            encoding: None = None,
            errors: str | None = None,
            newline: Literal['', '\n', '\r', '\r\n'] | None = None,
            *,
            stale_tmp_mtime_age: dt.timedelta | float | int | None = (
                dt.timedelta(hours=48)
            ),
            do_fsync: bool | Literal['auto'] = 'auto',
        ) -> AtomicWriterProvider[EitherStrOrBytesT]: ...


        #
        # Non-public initialization details

        def __new__(cls, *args, **kwargs): ...

    else:

        __DEFAULT_ENCODING = object()

        def __init__(
            self,
            file: AnyPath,
            mode: AtomicWriterMode,
            buffering: int = -1,
            encoding: str | None | object = __DEFAULT_ENCODING,
            errors: str | None = None,
            newline: str | None = None,
            *,
            stale_tmp_mtime_age: dt.timedelta | float | int | None = (
                dt.timedelta(hours=48)
            ),
            do_fsync: bool | Literal['auto'] = 'auto',
        ):
            if not isinstance(file, (str, bytes, os.PathLike)):
                raise TypeError(
                    f'{file=!a} is not a str/bytes/os.PathLike'
                    f'-compliant object ({type(file)=!a})',
                )

            dest_file_path = as_path(file).resolve(strict=False)
            tmp_prefix = self._get_tmp_prefix(dest_file_path)
            if do_fsync == 'auto':
                do_fsync = not (
                    self._is_most_likely_temporary_path(dest_file_path)
                )

            if mode not in ATOMIC_WRITER_MODES:
                raise ValueError(
                    f'{mode=!a} is not supported (should be one of: '
                    f'{", ".join(map(ascii, ATOMIC_WRITER_MODES))})',
                )
            if encoding is self.__DEFAULT_ENCODING:
                encoding = None if 'b' in mode else 'utf-8'
            else:
                encoding = cast(Union[str, None], encoding)

            self._dest_file_path = dest_file_path
            self._tmp_prefix = tmp_prefix
            self._do_fsync = do_fsync
            self._mode = mode
            self._buffering = buffering
            self._encoding = encoding
            self._errors = errors
            self._newline = newline
            self._reenter_check_lock = threading.Lock()
            self._exit_stack = None
            self._tmp_file_obj = None
            self._tmp_file_path = None

            # If something with the arguments is wrong, let the error occur
            # immediately, rather than only when `__enter__()` is executed.
            with self._make_tmp_file_obj(delete=True) as tmp_file_obj:
                if dest_file_path.exists():
                    self._verify_is_regular_file(dest_file_path)
                    shutil.copystat(
                        src=dest_file_path,
                        dst=tmp_file_obj.name,
                    )

            if stale_tmp_mtime_age is not None:
                self._clean_up_stale_tmp_files(stale_tmp_mtime_age)

    _dest_file_path: Path
    _tmp_prefix: str
    _do_fsync: bool
    _mode: AtomicWriterMode
    _buffering: int
    _encoding: str | None
    _errors: str | None
    _newline: str | None
    _reenter_check_lock: threading.Lock
    _exit_stack: contextlib.ExitStack | None
    _tmp_file_obj: IO[EitherStrOrBytesT] | None
    _tmp_file_path: Path | None


    #
    # Public instance-level interface

    @property
    def dest_path(self) -> Path:
        """
        The destination file path (already normalized to an absolute path
        -- with any symlinks resolved, and without any `..` segments).
        """
        return self._dest_file_path

    def __enter__(self) -> IO[EitherStrOrBytesT]:
        dest_file_path = self._dest_file_path
        do_fsync = self._do_fsync
        acquire = self._reenter_check_lock.acquire
        release = self._reenter_check_lock.release

        exit_stack = contextlib.ExitStack()
        push_callback = exit_stack.callback

        try:
            if acquire(blocking=False):
                push_callback(release)
            else:
                raise RuntimeError(
                    f'{self!a} is already entered (and it '
                    f'is not a reentrant context manager!)',
                )

            # * Store (temporarily) the exit stack itself:
            push_callback(setattr, self, '_exit_stack', None)
            self._exit_stack = exit_stack

            # * Create a new temporary file and store (temporarily)
            #   a file-like object representing it; and ensure that
            #   -- finally -- the file will always be closed (unless
            #   a SIGKILL-like abrupt event occurs):
            push_callback(setattr, self, '_tmp_file_obj', None)
            self._tmp_file_obj = tmp_file_obj = self._make_tmp_file_obj(delete=False)
            ensure_tmp_closed = weakref.finalize(
                self, tmp_file_obj.file.close,  # type: ignore[attr-defined]
            )
            push_callback(ensure_tmp_closed)

            # * Store (temporarily) the temporary file's path and
            #   ensure that -- finally -- the file will always be
            #   removed (unless a SIGKILL-like abrupt event occurs):
            push_callback(setattr, self, '_tmp_file_path', None)
            self._tmp_file_path = tmp_file_path = as_path(tmp_file_obj.name)
            ensure_tmp_removed = weakref.finalize(
                self, tmp_file_path.unlink, missing_ok=True,
            )
            push_callback(ensure_tmp_removed)
            assert tmp_file_path.parent == dest_file_path.parent

            # * If a file pointed to by the destination path exists,
            #   check if it is a regular file + attach its metadata
            #   (permissions/flags/atime/mtime/user/group) to the
            #   temporary file (!):
            if dest_file_path.exists():
                self._verify_is_regular_file(dest_file_path)
                self._copy_existing_dest_metadata_to(tmp_file_path)

            # * Ensure relevant information for the `actually_written()`
            #   method will -- finally -- be stored:
            @push_callback
            def store_write_status():
                write_status: bool = (
                    dest_file_path.exists()
                    and not tmp_file_path.exists()
                )
                tmp_file_obj.__write_status = write_status  # type: ignore[attr-defined]

            # * Ensure the *atomic replacement* of the destination file
            #   content with the ultimate content of the temporary file
            #   will finally be made -- *if* no error occurs:
            @exit_stack.push
            def tmp_to_dst_unless_exc_is_propagated(exc_type, exc, _tb):
                if exc_type is None:
                    tmp_file_path.rename(dest_file_path)
                    if do_fsync:
                        fsync_dir(dest_file_path.parent)
                else:
                    LOGGER.warning(
                        'An exception foiled the job of an '
                        'atomic writer provided by %a (note '
                        'that the destination path was *not* '
                        'touched) - %s',
                        self,
                        make_exc_ascii_str((exc_type, exc)),
                    )

            # * Call `__enter__()` on the file-like object that
            #   represents the temporary file + also ensure its
            #   `__exit__()` will be called (closing the file)
            #   *before* the aforementioned *atomic replacement*:
            exit_stack.enter_context(tmp_file_obj)

            if do_fsync:
                # * Ensure that the temporary file will be `fsync`-ed
                #   (+ also flushed first) before it is closed (and then
                #   used, potentially, to replace the destination file):
                push_callback(
                    flush_and_fsync_file,
                    tmp_file_obj.file,  # type: ignore[attr-defined]
                )

            # * Expose the file-like object that represents the
            #   temporary file as the `as` target of the `with`
            #   statement:
            return tmp_file_obj

        except BaseException as e:
            # (Emergency rollback)
            exit_stack.__exit__(type(e), e, e.__traceback__)
            raise

    def __exit__(self, exc_type, exc, tb) -> None:
        if not self._reenter_check_lock.locked():
            raise RuntimeError(f'{self!a} is not entered')
        assert self._exit_stack is not None
        self._exit_stack.__exit__(exc_type, exc, tb)

    def __repr__(self):
        dest = self._dest_file_path
        tmp = self._tmp_file_path
        description = f'{self.__class__.__qualname__} targeting {str(dest)!a}'
        if tmp is not None:
            description += f' (via {str(tmp)!a})'
        return f'<{description}>'


    #
    # Public class-or-instance-level interface

    @classmethod
    def actually_written(cls, file_obj: IO[str] | IO[bytes]) -> bool:
        """
        Tell whether a particular use of `AtomicWriterProvider` was effective.

        When using `AtomicWriterProvider`, you can always be sure that
        a file was saved successfully if no exception occurred. And, if
        an exception occurs, it is often sufficient to assume a failure
        without further investigation.

        Sometimes, however, certainty is needed in any case -- including
        if an exception occurs: did the exception prevent the desired
        *atomic write* operation from being performed, or was it raised
        only after the operation had completed? (during further internal
        cleanup steps...)

        That’s where this method comes in handy. Given a file object that
        has been produced by the interface of an `AtomicWriterProvider`
        instance, it determines whether the *atomic write* operation:

        * has been confirmed as *done* (then you can be sure that the
          file has *new* content), in which case the method returns
          `True`;

        * has been confirmed as *not done* (then you can be sure that
          the file content has *not* been changed), in which case the
          method returns `False`.

        The method is a `classmethod`, so it can be called either via
        an instance or class. The implementation is thread-safe.

        Example use:

            path = pathlib.Path('/my/data')
            path.write_bytes('INITIAL')
            try:
                with AtomicWriterProvider(path, 'w') as file_obj:
                    file_obj.write('NEW')
            except Exception:
                if AtomicWriterProvider.actually_written(file_obj):
                    assert path.read_text() == 'NEW'
                else
                    assert path.read_text() == 'INITIAL'
                raise
            else:
                assert AtomicWriterProvider.actually_written(file_obj)
                assert path.read_text() == 'NEW'

        When calling this method, it is **important** to ensure that:

        * the argument is a file object obtained as the `as` target of
          a `with <AtomicWriterProvider instance>...` statement, that
          is, the object returned by the `__enter__()` method;

        * the `with...` block has already been exited, whether normally
          or due to an exception; more precisely: the `__exit__()` method
          has finished executing (perhaps with an exception bubbling up
          of it).

        If either of these conditions is not met, the method may raise a
        `RuntimeError` (and typically will).

        (Side note: such an exception may also be raised in a rare case
        where an abrupt event, such as a SIGINT-caused `KeyboardInterrupt`
        in the main thread, has occurred at an unfortunate moment and
        happened to break the normal `finally`/`with` guarantees within
        certain internals of the `__exit__()` implementation. In such
        cases all bets are off... Note that this is a consequence of an
        [imperfection](https://peps.python.org/pep-0419/) of Python,
        not something specific to this class.)
        """
        try:
            return file_obj.__write_status  # type: ignore[attr-defined,no-any-return,union-attr]
        except AttributeError as exc:
            raise RuntimeError(
                f'unknown write status for {file_obj=!a}'
            ) from exc


    #
    # Non-public helpers

    @classmethod
    def _get_tmp_prefix(cls, dest_file_path: Path) -> str:
        dest_id = cls._get_dest_id(dest_file_path)
        return f'{dest_file_path.name}-{cls.__qualname__}-{dest_id}-'

    @staticmethod
    def _get_dest_id(dest_file_path: Path) -> str:
        return hashlib.sha256(ascii(dest_file_path).encode()).hexdigest()[:32]

    @staticmethod
    def _is_most_likely_temporary_path(path: Path) -> bool:
        try:
            temp_dir = as_path(tempfile.gettempdir()).resolve(strict=True)
        except (OSError, RuntimeError):
            return False
        return (
            'tmp' in temp_dir.parts
            and path.is_relative_to(temp_dir)
        )

    @staticmethod
    def _verify_is_regular_file(path: Path) -> None:
        if path.is_file() and not path.is_symlink():
            return
        err_msg = f'{str(path)!a} is not a regular file'
        if path.is_dir():
            # Note: passing `errno.EISDIR` as the first
            # argument makes the `OSError` constructor
            # return an `IsADirectoryError` instance.
            raise OSError(errno.EISDIR, err_msg)
        raise OSError(err_msg)

    def _clean_up_stale_tmp_files(
        self, stale_tmp_mtime_age: dt.timedelta | float | int,
    ) -> None:
        if isinstance(stale_tmp_mtime_age, dt.timedelta):
            stale_tmp_mtime_age = stale_tmp_mtime_age.total_seconds()
        cutoff_time = time.time() - stale_tmp_mtime_age
        dest_dir = self._dest_file_path.parent
        for path in dest_dir.glob(f'{self._tmp_prefix}*'):
            mtime = self._try_get_mtime(path)
            if mtime and mtime < cutoff_time:
                self._try_clean_up(path)

    def _try_get_mtime(self, path: Path) -> float | None:
        try:
            return path.stat().st_mtime
        except FileNotFoundError:
            pass
        except OSError as exc:
            LOGGER.warning(
                f'Could not inspect temporary file %a '
                f'(%s) - it may be a stale one (if so, '
                f'you may need to remove it manually!)',
                str(path), ascii_str(exc),
            )
        return None

    def _try_clean_up(self, path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            LOGGER.warning(
                f'Could not remove stale temporary file %a '
                f'(%s) - you may need to remove it manually!',
                str(path), ascii_str(exc),
            )
        else:
            # Note: still a warning, as in normal circumstances
            # *no stale temporary files* should have been left.
            LOGGER.warning(
                f'Found and removed stale temporary file %a',
                str(path),
            )

    def _copy_existing_dest_metadata_to(self, tmp_file_path: Path) -> None:
        dest_file_path = self._dest_file_path

        # * First, copy all relevant non-ownership metadata:
        shutil.copystat(src=dest_file_path, dst=tmp_file_path)

        # * Then, *try* to copy the ownership metadata (user and group):
        st = dest_file_path.stat()
        try:
            os.chown(tmp_file_path, st.st_uid, -1)
        except OSError as exc:
            LOGGER.warning(
                '%a, while doing its job, could not copy '
                'user ownership (uid=%a) from file %a to '
                'file %a (%s). Must keep this intact...',
                self, st.st_uid, str(dest_file_path),
                str(tmp_file_path), ascii_str(exc),
            )
        try:
            os.chown(tmp_file_path, -1, st.st_gid)
        except OSError as exc:
            LOGGER.warning(
                '%a, while doing its job, could not copy '
                'group ownership (gid=%a) from file %a to '
                'file %a (%s). Must keep this intact...',
                self, st.st_gid, str(dest_file_path),
                str(tmp_file_path), ascii_str(exc),
            )

    def _make_tmp_file_obj(self, *, delete: bool) -> IO[EitherStrOrBytesT]:
        dest_dir = self._dest_file_path.parent
        return tempfile.NamedTemporaryFile(
            dir=dest_dir,
            prefix=self._tmp_prefix,
            mode=self._mode,
            buffering=self._buffering,
            encoding=self._encoding,
            errors=self._errors,
            newline=self._newline,
            delete=delete,
        )


#
# The *file accessor* family of tools
#


class FileAccessor:

    r"""
    Every instance of this class has a target file path assigned to the
    `path` attribute (already normalized to a `pathlib.Path` object) --
    to be the source path for any *read* operations, and the destination
    path for any *write* operations.

    The instance interface includes also the following factory methods:

    * `text_reader()`,
    * `text_atomic_writer()`,
    * `binary_reader()`,
    * `binary_atomic_writer()`.

    Each of them returns a context manager which produces a [file-like
    object](https://docs.python.org/3/glossary.html#term-file-object) of
    the corresponding kind. The `*_atomic_writer()` ones employ, under
    the hood, our `AtomicWriterProvider` tool which ensures that the
    file the target path points to is *either* successfully saved *or*
    left untouched (or non-existent if it did not exist before).

    Each of these four factories accepts a set of optional keyword-only
    arguments. Generally, they are analogous to the keyword arguments
    you can pass to `open()` (more precisely: all those accepted by our
    `open_file()` helper when it comes to reading, and the subset of
    them accepted by `AtomicWriterProvider()` when it comes to writing)
    -- *excluding* the `mode` argument, which is determined automatically
    (respectively, as: `"rt"`, `"wt"`, `"rb"`, `"wb"`). Subclasses may
    define other sets of accepted keyword-only arguments (possibly --
    yet not necessarily -- being supersets or subsets of those standard
    ones).

    This class itself is not very interesting. Its subclasses are worth
    more attention.

    ***

    Anyway, let's show the basics.

    We need to prepare auxiliary stuff for our examples...

    >>> import pathlib, tempfile
    >>> our_dir_obj = tempfile.TemporaryDirectory(prefix='n6-test-n6lib.file_helpers-')
    >>> our_dir = as_path(our_dir_obj.name)  # `as_path()` is another helper defined in this module
    >>> our_path = our_dir / 'test-file'

    Now, let's create our first instance.

    >>> accessor = FileAccessor(our_path)

    The specified target path is accessible as the `path` attribute:

    >>> isinstance(accessor.path, pathlib.Path) and accessor.path == pathlib.Path(our_path)
    True

    ...and visible in the instance's *repr* string:

    >>> repr(accessor) == f'<FileAccessor path={our_path!r}>'
    True

    OK, let's prepare some data for further examples...

    >>> example_text = 'uważny\nturysta\n...'
    >>> len(example_text)
    18
    >>> example_bytes = example_text.encode('utf-8')
    >>> example_bytes
    b'uwa\xc5\xbcny\nturysta\n...'
    >>> len(example_bytes)
    19

    Now, let's start with confirming that all writes are atomic:

    >>> with accessor.text_atomic_writer() as file:
    ...     file.write(example_text)
    ...     file.flush()
    ...     1 / 0                           # doctest: +IGNORE_EXCEPTION_DETAIL
    ...
    Traceback (most recent call last):
      ...
    ZeroDivisionError: ...
    >>> cm = accessor.text_reader()
    >>> with cm: pass                       # doctest: +IGNORE_EXCEPTION_DETAIL
    Traceback (most recent call last):
      ...
    FileNotFoundError: ...

    >>> with accessor.binary_atomic_writer() as file:
    ...     file.write(example_bytes)
    ...     file.flush()
    ...     1 / 0                           # doctest: +IGNORE_EXCEPTION_DETAIL
    ...
    Traceback (most recent call last):
      ...
    ZeroDivisionError: ...
    >>> cm = accessor.binary_reader()
    >>> with cm: pass                       # doctest: +IGNORE_EXCEPTION_DETAIL
    Traceback (most recent call last):
      ...
    FileNotFoundError: ...

    Now, let's really store and retrieve some stuff:

    >>> with accessor.text_atomic_writer() as file:  # Here `encoding` defaults to `utf-8` (see:
    ...     file.write(example_text)                 # `open_file()` which has the same feature...)
    ...
    18
    >>> with accessor.text_reader() as file:  # Here `encoding` defaults to `utf-8` (see:
    ...     got = file.read()                 # `open_file()` which has the same feature...)
    ...
    >>> got == example_text
    True

    >>> with accessor.binary_atomic_writer(
    ...     stale_tmp_mtime_age=42, do_fsync=False,  # See: `AtomicWriterProvider`'s signature...
    ... ) as file:
    ...     file.write(example_bytes)
    ...
    19
    >>> with accessor.binary_reader() as file:
    ...     got = file.read()
    ...
    >>> got
    b'uwa\xc5\xbcny\nturysta\n...'
    >>> got == example_bytes
    True

    And, also, let's make use of some legal keyword arguments:

    >>> with accessor.text_atomic_writer(encoding='latin2', newline='\r\n') as file:
    ...     file.write(example_text)
    ...
    18
    >>> with accessor.binary_reader(buffering=0) as file:
    ...     got = file.read()
    ...
    >>> got
    b'uwa\xbfny\r\nturysta\r\n...'
    >>> got == example_bytes
    False
    >>> got == example_text.replace('\n', '\r\n').encode('latin2')
    True

    >>> with accessor.binary_atomic_writer(
    ...     buffering=2,
    ...     stale_tmp_mtime_age=42, do_fsync=False,  # See: `AtomicWriterProvider`'s signature...
    ... ) as file:
    ...     file.write(got)
    ...
    20
    >>> with accessor.text_reader(errors='surrogateescape') as file:
    ...     list(file)
    ...
    ['uwa\udcbfny\n', 'turysta\n', '...']
    >>> with accessor.text_reader(encoding='ascii', errors='ignore', newline='\r') as file:
    ...     list(file)
    ...
    ['uwany\r', '\nturysta\r', '\n...']
    >>> import os
    >>> with accessor.binary_reader(opener=os.open, closefd=True) as file:
    ...     list(file)
    ...
    [b'uwa\xbfny\r\n', b'turysta\r\n', b'...']

    Naturally, `TypeError` is raised if unsupported arguments are given
    -- although the check is deferred until the returned context manager
    is entered:

    >>> cm = accessor.binary_reader(tralala=42, hu_ha='Pełni optymistycznego ducha.', Ż='aba')
    >>> with cm: pass
    Traceback (most recent call last):
      ...
    TypeError: got unexpected/unsupported keyword argument(s): 'hu_ha', 'tralala', '\u017b'
    >>> cm = accessor.text_reader(flags=0x80, bum_bum='abc')
    >>> with cm: pass
    Traceback (most recent call last):
      ...
    TypeError: got unexpected/unsupported keyword argument(s): 'bum_bum', 'flags'
    >>> cm = accessor.binary_atomic_writer(opener=os.open)  # (`opener` -- not for atomic writer)
    >>> with cm: pass
    Traceback (most recent call last):
      ...
    TypeError: got unexpected/unsupported keyword argument(s): 'opener'
    >>> cm = accessor.text_atomic_writer(closefd=True)  # (`closefd` -- not for atomic writer)
    >>> with cm: pass
    Traceback (most recent call last):
      ...
    TypeError: got unexpected/unsupported keyword argument(s): 'closefd'

    As said earlier, the target path (passed to the constructor as the
    `path` argument) is always coerced to an instance of `pathlib.Path`
    (under the hood, our `as_path()` helper is used to do that):

    >>> path = FileAccessor('/foo/bar').path
    >>> isinstance(path, pathlib.Path) and path == pathlib.Path('/foo/bar')
    True
    >>> path = FileAccessor(path=b'/foo/bar').path   # (passing the path as a kwarg is also OK)
    >>> isinstance(path, pathlib.Path) and path == pathlib.Path('/foo/bar')
    True
    >>> path = FileAccessor(pathlib.PurePath('/foo/bar/')).path
    >>> isinstance(path, pathlib.Path) and path == pathlib.Path('/foo/bar')
    True
    >>> class MyPathLike: __fspath__ = lambda self: b'/foo/bar'
    >>> path = FileAccessor(MyPathLike()).path
    >>> isinstance(path, pathlib.Path) and path == pathlib.Path('/foo/bar')
    True
    """

    #
    # Public interface

    path: Path

    def __init__(self, path: AnyPath, **kwargs):
        super().__init__(**kwargs)
        self.path = as_path(path)

    def text_reader(self, **kwargs) -> ContextManager[IO[str]]:
        return self._obtain_context_manager(mode='rt', **kwargs)

    def text_atomic_writer(self, **kwargs) -> ContextManager[IO[str]]:
        return self._obtain_context_manager(mode='wt', **kwargs)

    def binary_reader(self, **kwargs) -> ContextManager[IO[bytes]]:
        return self._obtain_context_manager(mode='rb', **kwargs)

    def binary_atomic_writer(self, **kwargs) -> ContextManager[IO[bytes]]:
        return self._obtain_context_manager(mode='wb', **kwargs)

    __repr__ = attr_repr('path')


    #
    # Non-public stuff (using/extending it in subclasses is OK)

    def _obtain_context_manager(self,
                                *,
                                mode: str,
                                **given_kwargs) -> ContextManager[IO]:
        (open_kwargs,
         rest_kwargs) = self._adjust_and_split_kwargs(mode=mode, **given_kwargs)
        self._validate_open_kwargs(**open_kwargs)
        file_cm = self._get_file_cm(self.path, mode, open_kwargs, **rest_kwargs)
        if file_cm is None:
            raise NotImplementedError(ascii_str(
                f'{self.__class__.__qualname__}: no file context manager '
                f'implementation for {mode=!a} and {given_kwargs=!a}'))
        enclosing_cm = self._enclosing_cm(file_cm, **rest_kwargs)
        return enclosing_cm

    def _adjust_and_split_kwargs(self,
                                 *,
                                 mode: str,
                                 **given_kwargs) -> tuple[KwargsDict, KwargsDict]:
        names_of_supported_open_kwargs = self._get_names_of_supported_open_kwargs(mode)
        open_kwargs = {
            name: given_kwargs.pop(name)
            for name in sorted(names_of_supported_open_kwargs)
            if name in given_kwargs}
        if 'encoding' in names_of_supported_open_kwargs:
            # (behavior similar to that of our `open_file()` helper)
            open_kwargs.setdefault('encoding', 'utf-8')
        rest_kwargs = given_kwargs
        rest_kwargs.setdefault('_set_on_success', {})
        return open_kwargs, rest_kwargs

    def _get_names_of_supported_open_kwargs(self, mode: str) -> set[str]:
        # (see: https://docs.python.org/3/library/functions.html#open)
        names = {'buffering'}
        if self._is_text_mode(mode):
            names.update({'encoding', 'errors', 'newline'})
        if not self._is_atomic_writer_mode(mode):
            # (not supported by `AtomicWriterProvider`)
            names.update({'closefd', 'opener'})
        return names

    def _validate_open_kwargs(self, **open_kwargs) -> None:
        pass  # (can be overridden/extended in subclasses)

    def _get_file_cm(self,
                     path: Path,
                     mode: str,
                     open_kwargs: KwargsDict,
                     **rest_kwargs) -> ContextManager[IO] | None:
        if self._is_pure_reader_mode(mode):
            return self._pure_reader_cm(path, mode, open_kwargs, **rest_kwargs)
        if self._is_atomic_writer_mode(mode):
            return self._atomic_writer_cm(path, mode, open_kwargs, **rest_kwargs)
        return None

    def _is_text_mode(self, mode: str) -> bool:
        return not self._is_binary_mode(mode)

    def _is_binary_mode(self, mode: str) -> bool:
        return 'b' in mode

    def _is_pure_reader_mode(self, mode: str) -> TypeGuard[PureReaderMode]:
        return mode in PURE_READER_MODES

    def _is_atomic_writer_mode(self, mode: str) -> TypeGuard[AtomicWriterMode]:
        return mode in ATOMIC_WRITER_MODES

    @contextlib.contextmanager
    def _pure_reader_cm(self,
                        path: Path,
                        mode: PureReaderMode,
                        open_kwargs: KwargsDict,
                        *,
                        _set_on_success: dict,
                        **unexpected_kwargs) -> Generator[IO]:
        if unexpected_kwargs:
            raise self._get_unexpected_kwargs_error(**unexpected_kwargs)
        with self._get_pure_reader_underlying_cm(path, mode, open_kwargs) as file:
            yield file

    def _get_pure_reader_underlying_cm(self,
                                       path: Path,
                                       mode: PureReaderMode,
                                       open_kwargs: KwargsDict) -> ContextManager[IO]:
        return open_file(path, mode, **open_kwargs)

    @contextlib.contextmanager
    def _atomic_writer_cm(self,
                          path: Path,
                          mode: AtomicWriterMode,
                          open_kwargs: KwargsDict,
                          *,
                          stale_tmp_mtime_age: dt.timedelta | float | int | None = (
                              dt.timedelta(hours=48)
                          ),
                          do_fsync: bool | Literal['auto'] = 'auto',
                          _set_on_success: dict,
                          **unexpected_kwargs) -> Generator[IO]:
        if unexpected_kwargs:
            raise self._get_unexpected_kwargs_error(**unexpected_kwargs)
        with self._get_atomic_writer_underlying_cm(
            path, mode, open_kwargs, stale_tmp_mtime_age, do_fsync,
        ) as file:
            yield file

    def _get_atomic_writer_underlying_cm(self,
                                         path: Path,
                                         mode: AtomicWriterMode,
                                         open_kwargs: KwargsDict,
                                         stale_tmp_mtime_age: dt.timedelta | float | int | None,
                                         do_fsync: bool | Literal['auto'],
                                         /) -> ContextManager[IO]:
        return AtomicWriterProvider(
            path, mode, **open_kwargs,
            stale_tmp_mtime_age=stale_tmp_mtime_age,
            do_fsync=do_fsync,
        )

    def _get_unexpected_kwargs_error(self, **unexpected_kwargs) -> TypeError:
        listing = ', '.join(map(ascii, sorted(unexpected_kwargs)))
        return TypeError(f'got unexpected/unsupported keyword argument(s): {listing}')

    @contextlib.contextmanager
    def _enclosing_cm(self,
                      file_cm: ContextManager[IO],
                      *,
                      _set_on_success: dict,
                      **_) -> Generator[IO]:
        with file_cm as file:
            yield file
        for attr_name, obj in _set_on_success.items():
            setattr(self, attr_name, obj)


class StampedFileAccessor(FileAccessor):

    r"""
    A subclass of `FileAccessor` which provides read and write access to
    *stamped* files, i.e., such ones that include an ASCII-only header
    (in a format specific to this class) -- prepended to their contents.
    The header contains the following metadata:

    * a *stamper id* -- an identifier consisting of 40 hexadecimal
      digits;

    * a Unix timestamp of the last write (stored in a decimal format,
      with the fractional part always consisting of 6 digits, i.e.,
      offering the microseconds precision).

    Subclasses may add other fields...

    *Note:* although the intent is that, for client code, the presence
    of that header should be transparent/invisible, invoking `seek()`
    or `tell()` (on a file-like object provided by the file accessor
    interface) may lead you to read or even overwrite that header; note,
    however, that -- when it comes to write operations that change the
    header -- such cases are always detected and cause an error which,
    effectively, prevents those changes from being actually written.

    ***

    OK, let's start with the basics.

    We need to prepare auxiliary stuff for our examples...

    >>> import pathlib, string, tempfile, time
    >>> HEX_DIGITS_LOWERCASE = set(string.hexdigits.lower().encode('ascii'))
    >>> our_dir_obj = tempfile.TemporaryDirectory(prefix='n6-test-n6lib.file_helpers-')
    >>> our_dir = as_path(our_dir_obj.name)
    >>> our_path = our_dir / 'test-file'

    First, let's examine the instance attributes that belong to the public
    interface (note: generally, they should be considered read-only, even
    though that's not technically enforced...):

    >>> acc = StampedFileAccessor(our_path)
    >>> repr(acc) == f'<StampedFileAccessor path={our_path!r}>'
    True
    >>> isinstance(acc.path, pathlib.Path) and acc.path == our_path
    True
    >>> acc.time_func is time.time   # <- This is the default, you can customize it (see below...).
    True
    >>> own_stamper_id = acc.own_stamper_id   # <- We did not specify it (but see below...), so a
    >>> isinstance(own_stamper_id, bytes)     #    securely random id has been generated for us.
    True
    >>> len(own_stamper_id) == 40
    True
    >>> HEX_DIGITS_LOWERCASE.issuperset(own_stamper_id)
    True
    >>> # The other attributes are initially set to `None`:
    >>> acc.last_read_stamper_id is None
    True
    >>> acc.last_read_timestamp is None
    True
    >>> acc.last_written_timestamp is None
    True
    >>> acc.last_read_or_written_timestamp is None
    True

    Let's make another `StampedFileAccessor` instance -- customizing
    what we can:

    >>> our_custom_stamper_id = b'0123456789abcdef0123456789abcdef01234567'
    >>> t = -42.59999901
    >>> def fake_time(): return t
    ...
    >>> acc = StampedFileAccessor(our_path,
    ...                           time_func=fake_time,
    ...                           own_stamper_id=our_custom_stamper_id)
    ...
    >>> acc.time_func is fake_time
    True
    >>> acc.own_stamper_id == our_custom_stamper_id
    True

    *Note:* `time_func` needs to be a callable that always returns a
    `float` or `int` number between (circa) `-(10 ** 12)` and `10 ** 13`;
    otherwise errors will be raised, e.g.:

    >>> StampedFileAccessor('/foo/bar', time_func=lambda: '123456789')   # Error: wrong type.
    Traceback (most recent call last):
      ...
    TypeError: timestamp must be a `float` or `int` (wrong `time_func`)
    >>> StampedFileAccessor('/foo/bar', time_func=lambda: float('nan'))  # Error: non-finite/NaN.
    Traceback (most recent call last):
      ...
    ValueError: timestamp must be a finite number (wrong `time_func`)
    >>> StampedFileAccessor('/foo/bar', time_func=lambda: 10.0**13)      # Error: too big.
    Traceback (most recent call last):
      ...
    ValueError: timestamp=10000000000000.0 is out of range (wrong `time_func`)
    >>> StampedFileAccessor('/foo/bar', time_func=lambda: -(10**12))     # Error: too small.
    Traceback (most recent call last):
      ...
    ValueError: timestamp=-1000000000000.0 is out of range (wrong `time_func`)
    >>> StampedFileAccessor('/foo/bar', time_func=lambda: 123456789)         # (OK)
    <StampedFileAccessor path=PosixPath('/foo/bar')>
    >>> StampedFileAccessor('/foo/bar', time_func=lambda: 0)                 # (OK)
    <StampedFileAccessor path=PosixPath('/foo/bar')>
    >>> StampedFileAccessor('/foo/bar', time_func=lambda: 42.123456789)      # (OK)
    <StampedFileAccessor path=PosixPath('/foo/bar')>
    >>> StampedFileAccessor('/foo/bar', time_func=lambda: 10**13 - 0.1)      # (OK)
    <StampedFileAccessor path=PosixPath('/foo/bar')>
    >>> StampedFileAccessor('/foo/bar', time_func=lambda: -(10**12) + 0.1)   # (OK)
    <StampedFileAccessor path=PosixPath('/foo/bar')>

    OK, now let's prepare some data for further examples...

    >>> example_text = 'uważny\nturysta\n...'
    >>> len(example_text)
    18
    >>> example_bytes = example_text.encode('utf-8')
    >>> example_bytes
    b'uwa\xc5\xbcny\nturysta\n...'
    >>> len(example_bytes)
    19

    Now, let's confirm that, as in the case of `FileAccessor`, all
    writes are atomic:

    >>> with acc.text_atomic_writer() as file:
    ...     file.write(example_text)
    ...     file.flush()
    ...     1 / 0                           # doctest: +IGNORE_EXCEPTION_DETAIL
    ...
    Traceback (most recent call last):
      ...
    ZeroDivisionError: ...
    >>> cm = acc.text_reader()
    >>> with cm: pass                       # doctest: +IGNORE_EXCEPTION_DETAIL
    Traceback (most recent call last):
      ...
    FileNotFoundError: ...

    >>> with acc.binary_atomic_writer() as file:
    ...     file.write(example_bytes)
    ...     file.flush()
    ...     1 / 0                           # doctest: +IGNORE_EXCEPTION_DETAIL
    ...
    Traceback (most recent call last):
      ...
    ZeroDivisionError: ...
    >>> cm = acc.binary_reader()
    >>> with cm: pass                       # doctest: +IGNORE_EXCEPTION_DETAIL
    Traceback (most recent call last):
      ...
    FileNotFoundError: ...

    Nothing has been read or written yet:

    >>> acc.last_read_stamper_id is None
    True
    >>> acc.last_read_timestamp is None
    True
    >>> acc.last_written_timestamp is None
    True
    >>> acc.last_read_or_written_timestamp is None
    True

    Now, let's really write and read some stuff -- and see that the
    aforementioned header, conveying the `StampedFileAccessor`-specific
    metadata, is also stored...

    >>> with acc.text_atomic_writer() as file:  # Here `encoding` defaults to `utf-8` (see:
    ...     file.write(example_text)            # `open_file()` which has the same feature...)
    ...
    18
    >>> acc.last_read_stamper_id is None
    True
    >>> acc.last_read_timestamp is None
    True
    >>> acc.last_written_timestamp == -42.6  # (Timestamps are "floor-rounded" to 6 decimal places)
    True
    >>> acc.last_read_or_written_timestamp == -42.6 < -42.59999901 == t < -42.599999
    True

    >>> with acc.text_atomic_writer(
    ...     stale_tmp_mtime_age=42, do_fsync=False,  # See: `AtomicWriterProvider`'s signature...
    ... ) as file:
    ...     file.write('Coś ZUPEŁNIE innego...')   # (Again: thanks to atomicity,
    ...     file.flush()                           # error will "rollback" this)
    ...     1 / 0                           # doctest: +IGNORE_EXCEPTION_DETAIL
    ...
    Traceback (most recent call last):
      ...
    ZeroDivisionError: ...
    >>> acc.last_read_stamper_id is None
    True
    >>> acc.last_read_timestamp is None
    True
    >>> acc.last_written_timestamp == -42.6
    True
    >>> acc.last_read_or_written_timestamp == -42.6
    True

    >>> t = -42.599999
    >>> with acc.binary_atomic_writer() as file:
    ...     file.write(b'Completely DIFFERENT!' * 42)   # (Again: thanks to atomicity,
    ...     file.flush()                                # error will "rollback" this)
    ...     1 / 0                           # doctest: +IGNORE_EXCEPTION_DETAIL
    ...
    Traceback (most recent call last):
      ...
    ZeroDivisionError: ...
    >>> acc.last_read_stamper_id is None
    True
    >>> acc.last_read_timestamp is None
    True
    >>> acc.last_written_timestamp == -42.6
    True
    >>> acc.last_read_or_written_timestamp == -42.6
    True

    >>> with acc.text_reader() as file:   # Here `encoding` defaults to `utf-8` (see:
    ...     got = file.read()             # `open_file()` which has the same feature...)
    ...
    >>> got == example_text
    True
    >>> acc.last_read_stamper_id == our_custom_stamper_id
    True
    >>> acc.last_read_timestamp == -42.6 < t          # [sic!]
    True
    >>> acc.last_written_timestamp == -42.6
    True
    >>> acc.last_read_or_written_timestamp == -42.6   # [sic!]
    True

    >>> with acc.binary_atomic_writer(
    ...     stale_tmp_mtime_age=42, do_fsync=False,  # See: `AtomicWriterProvider`'s signature...
    ... ) as file:
    ...     file.write(example_bytes)
    ...
    19
    >>> acc.last_read_stamper_id == our_custom_stamper_id
    True
    >>> acc.last_read_timestamp == -42.6
    True
    >>> acc.last_written_timestamp == -42.599999 == t > -42.59999901 > -42.6
    True
    >>> acc.last_read_or_written_timestamp == -42.599999
    True

    >>> acc2 = StampedFileAccessor(our_path,  # (same path and other args...)
    ...                            time_func=fake_time,
    ...                            own_stamper_id=our_custom_stamper_id)
    ...
    >>> with acc2.binary_reader() as file:
    ...     got = file.read()
    ...
    >>> got
    b'uwa\xc5\xbcny\nturysta\n...'
    >>> got == example_bytes
    True
    >>> acc2.last_read_stamper_id == our_custom_stamper_id
    True
    >>> acc2.last_read_timestamp == -42.599999
    True
    >>> acc2.last_written_timestamp is None
    True
    >>> acc2.last_read_or_written_timestamp == -42.599999
    True

    ***

    One *limitation* is that *for text I/O*, **only** encodings being
    supersets of ASCII (such as `utf-8`, `windows-1252`, `iso-8859-...`)
    are supported correctly. If an *ASCII-incompatible* encoding is
    detected, `ValueError` is raised:

    >>> with acc.text_reader(encoding='cp500'):
    ...    pass
    ...
    Traceback (most recent call last):
      ...
    ValueError: encoding='cp500' is unsupported as it is not ASCII-compatible

    >>> with acc.text_atomic_writer(encoding='cp500'):
    ...    pass
    ...
    Traceback (most recent call last):
      ...
    ValueError: encoding='cp500' is unsupported as it is not ASCII-compatible

    Obviously, this limitation does *not* apply to *binary I/O*.

    ***

    When reading, you can request to check that the file's timestamp is
    not older (not smaller) than the specified value -- then, if it is,
    the exception `StampedFileAccessor.OutdatedError` is raised:

    >>> with acc.text_reader(minimum_timestamp=-42.3) as file:
    ...     pass    # Nothing can be read when the timestamp is too old.
    ...                                     # doctest: +IGNORE_EXCEPTION_DETAIL
    Traceback (most recent call last):
      ...
    n6lib.file_helpers.StampedFileAccessor.OutdatedError: ...
    >>> acc.last_read_stamper_id == our_custom_stamper_id
    True
    >>> acc.last_read_timestamp == -42.6    # (<- not updated because of error)
    True
    >>> acc.last_written_timestamp == -42.599999
    True
    >>> acc.last_read_or_written_timestamp == -42.599999
    True
    >>> with acc.text_reader(minimum_timestamp=-42.7) as file:        # Now OK.
    ...     got = file.read()
    ...
    >>> got == example_text
    True
    >>> acc.last_read_stamper_id == our_custom_stamper_id
    True
    >>> acc.last_read_timestamp == -42.599999
    True
    >>> acc.last_written_timestamp == -42.599999
    True
    >>> acc.last_read_or_written_timestamp == -42.599999
    True

    >>> with acc.binary_reader(minimum_timestamp=-42.3) as file:
    ...     pass    # Nothing can be read when the timestamp is too old.
    ...                                     # doctest: +IGNORE_EXCEPTION_DETAIL
    Traceback (most recent call last):
      ...
    n6lib.file_helpers.StampedFileAccessor.OutdatedError: ...
    >>> with acc.binary_reader(minimum_timestamp=-42.7) as file:      # Now OK.
    ...     got = file.read()
    ...
    >>> got == example_bytes
    True

    ***

    The `StampedFileAccessor`-specific header is "seen" by the file
    methods `seek()` and `tell()`, e.g.:

    >>> with acc.text_reader() as file:
    ...     told = file.tell()
    ...     seen = file.seek(0)
    ...     told2 = file.tell()
    ...     got = file.read(21)
    ...
    >>> told == 62 and seen == told2 == 0
    True
    >>> got == '-000000000042.599999\n'  # (timestamp + separator)
    True

    But note that any attempt to change that header will be detected --
    causing an error and making all changes being "rolled back".

    >>> with acc.text_atomic_writer() as file:
    ...     _ = file.seek(0)                     # Trying to *change* header...
    ...     _ = file.write('ala ma kota')  # (<- *invalid* as part of timestamp)
    ...
    Traceback (most recent call last):
      ...
    RuntimeError: not allowed to change header by overwriting it
    >>> with acc.binary_reader() as file:
    ...     got = file.read()
    ...
    >>> got == b'uwa\xc5\xbcny\nturysta\n...'           # *No* changes written.
    True

    >>> with acc.binary_atomic_writer() as file:
    ...     _ = file.seek(0)                     # Trying to *change* header...
    ...     _ = file.write(b'0000009876543.210000')  # (<- *valid* as timestamp)
    ...
    Traceback (most recent call last):
      ...
    RuntimeError: not allowed to change header by overwriting it
    >>> with acc.text_reader() as file:
    ...     got = file.read()
    ...
    >>> got == 'uważny\nturysta\n...'                   # *No* changes written.
    True

    >>> with acc.text_atomic_writer() as file:
    ...     _ = file.seek(61)                    # Trying to *change* header...
    ...     _ = file.write('ala ma kota')
    ...
    Traceback (most recent call last):
      ...
    RuntimeError: not allowed to change header by overwriting it
    >>> with acc.binary_reader() as file:
    ...     got = file.read()
    ...
    >>> got == b'uwa\xc5\xbcny\nturysta\n...'           # *No* changes written.
    True

    >>> with acc.text_atomic_writer() as file:
    ...     _ = file.seek(62)    # OK, the header will *not* be touched at all.
    ...     _ = file.write('ala ma kota')
    ...
    >>> with acc.binary_reader() as file:
    ...     got = file.read()
    ...
    >>> got == b'ala ma kota'      # The content has been written successfully.
    True

    >>> with acc.text_atomic_writer() as file:
    ...     _ = file.seek(61)    # OK, the header will be touched, but *not* effectively changed.
    ...     _ = file.write('\nala ma kota')
    ...
    >>> with acc.binary_reader() as file:
    ...     got = file.read()
    ...
    >>> got == b'ala ma kota'      # The content has been written successfully.
    True

    ***

    Of course, you can always corrupt your files manually... :-)

    >>> with open(our_path, 'r+b') as f:
    ...     _ = f.seek(30)                # Obviously, this *will* change the header!
    ...     _ = f.write(b'ala ma kota')
    ...
    >>> with acc.binary_reader() as file:
    ...     file.read()                        # doctest: +NORMALIZE_WHITESPACE
    ...
    Traceback (most recent call last):
      ...
    ValueError: not a valid stamper id
                (b'012345678ala ma kota456789abcdef01234567'
                does not match the expected pattern)

    >>> with open(our_path, 'wt') as f:   # Obviously, this *will* change the header!
    ...     _ = f.write('ala ma kota')
    ...
    >>> with acc.text_reader() as file:
    ...     file.read()
    ...
    Traceback (most recent call last):
      ...
    ValueError: not a valid timestamp (b'ala ma kota' does not match the expected pattern)

    ***

    In the following example we inspect some internal details (note that
    they *may change when the implementation changes*).

    >>> with acc2.binary_atomic_writer() as file:
    ...     file.write(example_bytes)
    ...
    19
    >>> with open(our_path, 'rb') as f:
    ...     h_timestamp = f.read(20)
    ...     h_sep1 = f.read(1)
    ...     h_stamper_id = f.read(40)
    ...     h_sep2 = f.read(1)
    ...     body = f.read()
    ...
    >>> h_sep1 == h_sep2 == b'\n'
    True
    >>> h_timestamp == b'-000000000042.599999' and float(h_timestamp) == -42.599999
    True
    >>> h_stamper_id == our_custom_stamper_id
    True
    >>> body == example_bytes
    True

    """

    #
    # Public interface extensions

    class OutdatedError(ValueError):
        """Raised when the file's timestamp is older than requested."""

    time_func: Callable[[], float | int]

    own_stamper_id: bytes
    last_read_stamper_id: bytes | None

    last_read_timestamp: float | None
    last_written_timestamp: float | None
    last_read_or_written_timestamp: float | None

    def __init__(self,
                 path: AnyPath,
                 *,
                 time_func: Callable[[], float | int] = time.time,
                 own_stamper_id: bytes | None = None,
                 **kwargs):

        super().__init__(path, **kwargs)

        self._meta_field_properties = self._get_meta_field_properties()

        self.time_func = time_func
        self._current_timestamp_raw()  # (=> early error if `time_func` is inherently wrong...)

        if own_stamper_id is None:
            own_stamper_id = self._generate_new_stamper_id()
        self._verify_meta_field_validity('stamper id', own_stamper_id)
        self.own_stamper_id = own_stamper_id
        self.last_read_stamper_id = None

        self.last_read_timestamp = None
        self.last_written_timestamp = None
        self.last_read_or_written_timestamp = None


    #
    # Non-public stuff extensions

    _FIELD_SEPARATOR: Final[bytes] = b'\n'

    _TIMESTAMP_INT_DIGITS: Final[int] = 13
    _TIMESTAMP_FRACT_DIGITS: Final[int] = 6
    _TIMESTAMP_RAW_FORMAT: Final[bytes] = as_bytes(
        f'%0{_TIMESTAMP_INT_DIGITS + 1 + _TIMESTAMP_FRACT_DIGITS}'
        f'.'
        f'{_TIMESTAMP_FRACT_DIGITS}f')


    @dataclasses.dataclass(frozen=True)
    class _FieldProps:
        """Properties of a metadata field."""
        regex: re.Pattern[bytes]
        length: int


    _meta_field_properties: dict[str, _FieldProps]

    def _get_meta_field_properties(self) -> dict[str, _FieldProps]:
        _stamper_id_length = 40
        meta_field_properties = {
            'separator': self._FieldProps(
                regex=re.compile(rb'\A%b\Z' % (
                    re.escape(self._FIELD_SEPARATOR),
                )),
                length=len(self._FIELD_SEPARATOR),
            ),
            'timestamp': self._FieldProps(
                regex=re.compile(rb'\A[-0-9][0-9]{%d}\.[0-9]{%d}\Z' % (
                    self._TIMESTAMP_INT_DIGITS - 1,
                    self._TIMESTAMP_FRACT_DIGITS,
                )),
                length=(self._TIMESTAMP_INT_DIGITS + 1 + self._TIMESTAMP_FRACT_DIGITS),
            ),
            'stamper id': self._FieldProps(
                regex=re.compile(rb'\A[0-9a-f]{%d}\Z' % _stamper_id_length),
                length=_stamper_id_length,
            ),
        }
        if __debug__:
            _example_timestamp_raw = self._TIMESTAMP_RAW_FORMAT % 123.456
            _example_stamper_id = _stamper_id_length * b'a'
            assert meta_field_properties['separator'].regex.search(self._FIELD_SEPARATOR)
            assert meta_field_properties['separator'].length == len(self._FIELD_SEPARATOR)
            assert meta_field_properties['timestamp'].regex.search(_example_timestamp_raw)
            assert meta_field_properties['timestamp'].length == len(_example_timestamp_raw)
            assert meta_field_properties['stamper id'].regex.search(_example_stamper_id)
            assert meta_field_properties['stamper id'].length == len(_example_stamper_id)
        return meta_field_properties

    def _current_timestamp_raw(self) -> bytes:
        obtained_timestamp = self.time_func()
        if not isinstance(obtained_timestamp, (float, int)):
            raise TypeError('timestamp must be a `float` or `int` (wrong `time_func`)')
        if not math.isfinite(obtained_timestamp):
            raise ValueError('timestamp must be a finite number (wrong `time_func`)')
        factor = 10 ** self._TIMESTAMP_FRACT_DIGITS
        timestamp = (
            # We "floor-round" the number to `_TIMESTAMP_FRACT_DIGITS` decimal
            # places (note: for positive numbers this is similar to truncation).
            math.floor(factor * obtained_timestamp) / factor)
        timestamp_raw = self._TIMESTAMP_RAW_FORMAT % timestamp
        max_length = self._meta_field_properties['timestamp'].length
        if len(timestamp_raw) > max_length:
            raise ValueError(f'{timestamp=!a} is out of range (wrong `time_func`)')
        assert len(timestamp_raw) == max_length
        # The following validation may be redundant, but let's be on a safe side.
        self._verify_meta_field_validity('timestamp', timestamp_raw)
        return timestamp_raw

    def _generate_new_stamper_id(self) -> bytes:
        hex_digits_count = self._meta_field_properties['stamper id'].length
        stamper_id_str = secrets.token_hex(nbytes=hex_digits_count // 2)
        return stamper_id_str.encode('ascii')

    def _validate_open_kwargs(self, **open_kwargs) -> None:
        super()._validate_open_kwargs(**open_kwargs)
        if 'encoding' in open_kwargs:
            self._verify_encoding_seems_ascii_compatible(open_kwargs['encoding'])

    def _verify_encoding_seems_ascii_compatible(self, encoding: str) -> None:
        ascii_s = self._sample_ascii_str
        ascii_b = ascii_s.encode('ascii', 'strict')
        try:
            encoded = ascii_s.encode(encoding, 'strict')
            if encoded != ascii_b:
                raise ValueError(f'{encoded=!a} not equal to expected {ascii_b!a}')
            decoded = ascii_b.decode(encoding, 'strict')
            if decoded != ascii_s:
                raise ValueError(f'{decoded=!a} not equal to expected {ascii_s!a}')
        except ValueError as exc:
            raise ValueError(
                f'{encoding=!a} is unsupported as it is not ASCII-compatible'
            ) from exc

    @functools.cached_property
    def _sample_ascii_str(self) -> str:
        ascii_count = 128
        ascii_range = range(ascii_count)
        code_seq: list[int] = []
        code_seq.extend(ascii_range)
        code_seq.extend(reversed(ascii_range))
        code_seq.extend(random.sample(ascii_range, k=ascii_count))
        code_seq.extend(random.choices(ascii_range, k=ascii_count))
        return ''.join(map(chr, code_seq))

    @contextlib.contextmanager
    def _pure_reader_cm(self,
                        path: Path,
                        mode: PureReaderMode,
                        open_kwargs: KwargsDict,
                        *,
                        _set_on_success: dict,
                        minimum_timestamp: int | float | None = None,
                        **kwargs) -> Generator[IO]:

        with super()._pure_reader_cm(path, mode, open_kwargs,
                                     _set_on_success=_set_on_success,
                                     **kwargs) as file:
            (timestamp,
             stamper_id) = self._parse_header(file)

            if minimum_timestamp is not None and timestamp < minimum_timestamp:
                raise self.OutdatedError(f"file's timestamp is older than requested "
                                         f"({timestamp=!a}, {minimum_timestamp=!a})")

            yield file

        _set_on_success.update(
            last_read_or_written_timestamp=timestamp,
            last_read_timestamp=timestamp,
            last_read_stamper_id=stamper_id,
        )

    def _parse_header(self, file: IO) -> tuple[float, bytes]:
        timestamp_raw = self._consume_meta_field('timestamp', file)
        timestamp = float(timestamp_raw)
        self._consume_meta_field('separator', file)
        stamper_id = self._consume_meta_field('stamper id', file)
        self._consume_meta_field('separator', file)
        return timestamp, stamper_id

    def _consume_meta_field(self, field_name: str, file: IO) -> bytes:
        max_length = self._meta_field_properties[field_name].length
        value = as_bytes(file.read(max_length))
        self._verify_meta_field_validity(field_name, value)
        assert value.isascii()
        return value

    def _verify_meta_field_validity(self, field_name: str, value: bytes) -> None:
        if not isinstance(value, bytes):
            raise TypeError(
                f'not a valid {field_name} ({value!a} '
                f'is not a `bytes` object)')
        if not value.isascii():
            raise ValueError(
                f'not a valid {field_name} ({value!a} '
                f'contains some non-ASCII bytes)')
        regex = self._meta_field_properties[field_name].regex
        if regex.search(value) is None:
            raise ValueError(
                f'not a valid {field_name} ({value!a} '
                f'does not match the expected pattern)')

    @contextlib.contextmanager
    def _atomic_writer_cm(self,
                          path: Path,
                          mode: AtomicWriterMode,
                          open_kwargs: KwargsDict,
                          *,
                          _set_on_success: dict,
                          **kwargs) -> Generator[IO]:

        timestamp_raw = self._current_timestamp_raw()

        with super()._atomic_writer_cm(path, mode, open_kwargs,
                                       _set_on_success=_set_on_success,
                                       **kwargs) as file:
            header = self._prepare_new_header(mode, timestamp_raw)
            file.write(header)

            yield file

            file.flush()
            if self._any_header_difference(header, path=as_path(file.name)):
                raise RuntimeError('not allowed to change header by overwriting it')

        timestamp = float(timestamp_raw)
        _set_on_success.update(
            last_read_or_written_timestamp=timestamp,
            last_written_timestamp=timestamp,
        )

    def _prepare_new_header(self, mode: str, timestamp_raw: bytes) -> str | bytes:
        separator = self._FIELD_SEPARATOR
        header: str | bytes
        header = b'%b%b%b%b' % (timestamp_raw, separator, self.own_stamper_id, separator)
        assert header.isascii()
        if self._is_text_mode(mode):
            header = cast(bytes, header).decode('ascii')
        return header

    def _any_header_difference(self, header: str | bytes, path: Path) -> bool:
        assert header.isascii()
        orig = as_bytes(header)
        with open(path, 'rb') as reader:
            found = reader.read(len(orig))
            return found != orig


class SignedStampedFileAccessor(StampedFileAccessor):

    r"""
    A subclass of `StampedFileAccessor` which provides cryptographic
    verification of file content integrity.

    ***

    Usage of `SignedStampedFileAccessor` is like `StampedFileAccessor`'s,
    except that one additional argument to the constructor is required:
    `secret_key`, being an instance of `bytes`. It should be a reasonably
    long, unpredictable (preferably, generated using a cryptographically
    strong random number generator) secret.

    The cryptographic (roughly speaking, HMAC-like) *signature* is always
    *automatically added* when the file is written, and *automatically
    verified* when the file is read. It is placed at the beginning of the
    file -- that is, *before* the `StampedFileAccessor`-specific header;
    what is worth emphasizing, the content being signed includes *also*
    that header.

    When reading, no content is exposed to the client code until the
    `SignedStampedFileAccessor`'s internal machinery verifies that the
    signature matches the whole file's content. In other words, you can
    safely consider as already verified *all data you read* from the
    file-like object provided by the `text_reader()`/`binary_reader()`
    method.

    When writing, there is no need to worry about damaging the signature
    (at least, as long as you just use the public interface with good
    will `:-)`) -- even if you (ab)use the method `seek()` of file-like
    objects provided by `text_atomic_writer()`/`binary_atomic_writer()`
    (as the `seek()` and `tell()` methods of those objects do not "see"
    the *signature* part of the file content; even though they "see" the
    *header* related to the features provided by `StampedFileAccessor`,
    just like in the case of that class; see its docs...).

    ***

    OK, again, let's start with the basics.

    We need to prepare auxiliary stuff for our examples...

    >>> import pathlib, string, tempfile, time
    >>> HEX_DIGITS_LOWERCASE = set(string.hexdigits.lower().encode('ascii'))
    >>> our_dir_obj = tempfile.TemporaryDirectory(prefix='n6-test-n6lib.file_helpers-')
    >>> our_dir = as_path(our_dir_obj.name)
    >>> our_path = our_dir / 'test-file'

    First, let's examine the instance attributes that belong to the public
    interface (note: like for the superclasses, those attributes should
    be considered read-only, even though that's not technically enforced):

    >>> acc = SignedStampedFileAccessor(our_path, secret_key=b'my secret')
    >>> repr(acc) == f'<SignedStampedFileAccessor path={our_path!r}>'
    True
    >>> isinstance(acc.path, pathlib.Path) and acc.path == our_path
    True
    >>> acc.time_func is time.time   # <- This is the default, you can customize it (see below...).
    True
    >>> own_stamper_id = acc.own_stamper_id   # <- We did not specify it (but see below...), so a
    >>> isinstance(own_stamper_id, bytes)     #    securely random id has been generated for us.
    True
    >>> len(own_stamper_id) == 40
    True
    >>> HEX_DIGITS_LOWERCASE.issuperset(own_stamper_id)
    True
    >>> # The other attributes are initially set to `None`:
    >>> acc.last_read_stamper_id is None
    True
    >>> acc.last_read_timestamp is None
    True
    >>> acc.last_written_timestamp is None
    True
    >>> acc.last_read_or_written_timestamp is None
    True

    Let's make another `SignedStampedFileAccessor` instance -- customizing
    what we can:

    >>> our_secret_key = b'our beautiful secret key!'
    >>> our_custom_stamper_id = b'0123456789abcdef0123456789abcdef01234567'
    >>> t = 321.0123999999
    >>> def fake_time(): return t
    ...
    >>> acc = SignedStampedFileAccessor(our_path,
    ...                                 secret_key=our_secret_key,
    ...                                 time_func=fake_time,
    ...                                 own_stamper_id=our_custom_stamper_id)
    ...
    >>> acc.time_func is fake_time
    True
    >>> acc.own_stamper_id == our_custom_stamper_id
    True

    Also, let's prepare some data for further examples...

    >>> example_text = 'uważny\nturysta\n...'
    >>> len(example_text)
    18
    >>> example_bytes = example_text.encode('utf-8')
    >>> example_bytes
    b'uwa\xc5\xbcny\nturysta\n...'
    >>> len(example_bytes)
    19

    Now, let's confirm that, as in the case of the base classes, all
    writes are atomic:

    >>> with acc.text_atomic_writer() as file:
    ...     file.write(example_text)
    ...     file.flush()
    ...     1 / 0                           # doctest: +IGNORE_EXCEPTION_DETAIL
    ...
    Traceback (most recent call last):
      ...
    ZeroDivisionError: ...
    >>> cm = acc.text_reader()
    >>> with cm: pass                       # doctest: +IGNORE_EXCEPTION_DETAIL
    Traceback (most recent call last):
      ...
    FileNotFoundError: ...

    >>> with acc.binary_atomic_writer() as file:
    ...     file.write(example_bytes)
    ...     file.flush()
    ...     1 / 0                           # doctest: +IGNORE_EXCEPTION_DETAIL
    ...
    Traceback (most recent call last):
      ...
    ZeroDivisionError: ...
    >>> cm = acc.binary_reader()
    >>> with cm: pass                       # doctest: +IGNORE_EXCEPTION_DETAIL
    Traceback (most recent call last):
      ...
    FileNotFoundError: ...

    Nothing has been read or written yet:

    >>> acc.last_read_stamper_id is None
    True
    >>> acc.last_read_timestamp is None
    True
    >>> acc.last_written_timestamp is None
    True
    >>> acc.last_read_or_written_timestamp is None
    True

    Now, let's really write and read some stuff -- and see that the
    `StampedFileAccessor`-superclass-specific header (conveying the
    metadata specific to that superclass) is also stored...

    >>> with acc.text_atomic_writer() as file:  # Here `encoding` defaults to `utf-8` (see:
    ...     file.write(example_text)            # `open_file()` which has the same feature...)
    ...
    18
    >>> acc.last_read_stamper_id is None
    True
    >>> acc.last_read_timestamp is None
    True
    >>> acc.last_written_timestamp == 321.012399   # (Timestamps "floor-rounded" to 6 dec. places)
    True
    >>> acc.last_read_or_written_timestamp == 321.012399 < 321.0123999 < 321.0123999999 == t
    True

    >>> with acc.text_atomic_writer(
    ...     stale_tmp_mtime_age=42, do_fsync=False,  # See: `AtomicWriterProvider`'s signature...
    ... ) as file:
    ...     file.write('Coś ZUPEŁNIE innego...')   # (Again: thanks to atomicity,
    ...     file.flush()                           # error will "rollback" this)
    ...     1 / 0                           # doctest: +IGNORE_EXCEPTION_DETAIL
    ...
    Traceback (most recent call last):
      ...
    ZeroDivisionError: ...
    >>> acc.last_read_stamper_id is None
    True
    >>> acc.last_read_timestamp is None
    True
    >>> acc.last_written_timestamp == 321.012399
    True
    >>> acc.last_read_or_written_timestamp == 321.012399
    True

    >>> with acc.binary_atomic_writer() as file:
    ...     file.write(b'Completely DIFFERENT!' * 42)   # (Again: thanks to atomicity,
    ...     file.flush()                                # error will "rollback" this)
    ...     1 / 0                           # doctest: +IGNORE_EXCEPTION_DETAIL
    ...
    Traceback (most recent call last):
      ...
    ZeroDivisionError: ...
    >>> acc.last_read_stamper_id is None
    True
    >>> acc.last_read_timestamp is None
    True
    >>> acc.last_written_timestamp == 321.012399
    True
    >>> acc.last_read_or_written_timestamp == 321.012399
    True

    >>> t = 2048
    >>> with acc.binary_reader() as file:
    ...     got = file.read()
    ...
    >>> got
    b'uwa\xc5\xbcny\nturysta\n...'
    >>> got == example_bytes
    True
    >>> acc.last_read_stamper_id == our_custom_stamper_id
    True
    >>> acc.last_read_timestamp == 321.012399              # [sic!]
    True
    >>> acc.last_written_timestamp == 321.012399
    True
    >>> acc.last_read_or_written_timestamp == 321.012399   # [sic!]
    True

    >>> with acc.binary_atomic_writer(
    ...     stale_tmp_mtime_age=42, do_fsync=False,  # See: `AtomicWriterProvider`'s signature...
    ... ) as file:
    ...     file.write(example_bytes)
    ...
    19
    >>> acc.last_read_stamper_id == our_custom_stamper_id
    True
    >>> acc.last_read_timestamp == 321.012399
    True
    >>> acc.last_written_timestamp == 2048
    True
    >>> acc.last_read_or_written_timestamp == 2048
    True

    >>> t = 12345.678
    >>> different_custom_stamper_id = b'ffff456789abcdef0123456789abcdef01234567'
    >>> acc2 = SignedStampedFileAccessor(our_path,  # (same path and secret key)
    ...                                  secret_key=our_secret_key,
    ...                                  time_func=fake_time,
    ...                                  own_stamper_id=different_custom_stamper_id)
    ...
    >>> with acc2.binary_reader() as file:
    ...     got = file.read()
    ...
    >>> got == example_bytes
    True
    >>> acc2.last_read_stamper_id == our_custom_stamper_id
    True
    >>> acc2.last_read_timestamp == 2048
    True
    >>> acc2.last_written_timestamp is None
    True
    >>> acc2.last_read_or_written_timestamp == 2048
    True

    >>> with acc.text_reader() as file:   # Here `encoding` defaults to `utf-8` (see:
    ...     got = file.read()             # `open_file()` which has the same feature...)
    ...
    >>> got == example_text
    True
    >>> acc.last_read_stamper_id == our_custom_stamper_id
    True
    >>> acc.last_read_timestamp == 2048
    True
    >>> acc.last_written_timestamp == 2048
    True
    >>> acc.last_read_or_written_timestamp == 2048
    True

    >>> acc3 = SignedStampedFileAccessor(our_path,
    ...                                  # And now: **different** secret key!
    ...                                  secret_key=our_secret_key + b'?',
    ...                                  time_func=fake_time,
    ...                                  own_stamper_id=different_custom_stamper_id)
    ...

    As said earlier, nothing can be read if the signature does not match
    the content; then the exception `StampedFileAccessor.SignatureError`
    is raised:

    >>> with acc3.binary_reader() as file:  # doctest: +IGNORE_EXCEPTION_DETAIL
    ...     pass  # Nothing can be read when the signature verification is negative.
    ...
    Traceback (most recent call last):
      ...
    n6lib.file_helpers.SignedStampedFileAccessor.SignatureError: ...
    >>> acc3.last_read_stamper_id is None
    True
    >>> acc3.last_read_timestamp is None
    True
    >>> acc3.last_written_timestamp is None
    True
    >>> acc3.last_read_or_written_timestamp is None
    True

    >>> with acc3.binary_atomic_writer() as file:
    ...     file.write(example_bytes)
    ...
    19
    >>> acc3.last_read_stamper_id is None
    True
    >>> acc3.last_read_timestamp is None
    True
    >>> acc3.last_written_timestamp == 12345.678
    True
    >>> acc3.last_read_or_written_timestamp == 12345.678
    True

    >>> with acc.binary_reader() as file:   # doctest: +IGNORE_EXCEPTION_DETAIL
    ...     pass  # Nothing can be read when the signature verification is negative.
    ...
    Traceback (most recent call last):
      ...
    n6lib.file_helpers.SignedStampedFileAccessor.SignatureError: ...

    >>> acc4 = SignedStampedFileAccessor(our_path,
    ...                                  secret_key=our_secret_key + b'?')
    ...
    >>> with acc4.binary_reader() as file:
    ...     got = file.read()
    ...
    >>> got == example_bytes
    True
    >>> acc4.last_read_stamper_id == different_custom_stamper_id
    True
    >>> acc4.last_read_timestamp == 12345.678
    True
    >>> acc4.last_written_timestamp is None
    True
    >>> acc4.last_read_or_written_timestamp == 12345.678
    True

    >>> with acc3.binary_reader() as file:
    ...     got = file.read()
    ...
    >>> got == example_bytes
    True
    >>> acc3.last_read_stamper_id == different_custom_stamper_id
    True
    >>> acc3.last_read_timestamp == 12345.678
    True
    >>> acc3.last_written_timestamp == 12345.678
    True
    >>> acc3.last_read_or_written_timestamp == 12345.678
    True

    >>> with acc2.text_reader() as file:    # doctest: +IGNORE_EXCEPTION_DETAIL
    ...     pass  # Nothing can be read when the signature verification is negative.
    ...
    Traceback (most recent call last):
      ...
    n6lib.file_helpers.SignedStampedFileAccessor.SignatureError: ...
    >>> acc2.last_read_stamper_id == our_custom_stamper_id
    True
    >>> acc2.last_read_timestamp == 2048
    True
    >>> acc2.last_written_timestamp is None
    True
    >>> acc2.last_read_or_written_timestamp == 2048
    True

    >>> with acc2.binary_atomic_writer() as file:
    ...     file.write(example_bytes)
    ...
    19
    >>> acc2.last_read_stamper_id == our_custom_stamper_id
    True
    >>> acc2.last_read_timestamp == 2048
    True
    >>> acc2.last_written_timestamp == 12345.678
    True
    >>> acc2.last_read_or_written_timestamp == 12345.678
    True

    >>> with acc.binary_reader() as file:
    ...     got = file.read()
    ...
    >>> got == example_bytes
    True
    >>> acc.last_read_stamper_id == different_custom_stamper_id
    True
    >>> acc.last_read_timestamp == 12345.678
    True
    >>> acc.last_written_timestamp == 2048
    True
    >>> acc.last_read_or_written_timestamp == 12345.678
    True

    >>> with acc2.text_reader() as file:
    ...     got = file.read()
    ...
    >>> got == example_text
    True
    >>> acc2.last_read_stamper_id == different_custom_stamper_id
    True
    >>> acc2.last_read_timestamp == 12345.678
    True
    >>> acc2.last_written_timestamp == 12345.678
    True
    >>> acc2.last_read_or_written_timestamp == 12345.678
    True

    >>> t = 8192.42
    >>> with acc.text_atomic_writer() as file:
    ...     file.write(example_text)
    ...
    18
    >>> acc.last_read_stamper_id == different_custom_stamper_id
    True
    >>> acc.last_read_timestamp == 12345.678
    True
    >>> acc.last_written_timestamp == 8192.42
    True
    >>> acc.last_read_or_written_timestamp == 8192.42
    True

    ***

    A `StampedFileAccessor`-specific *limitation* applies also here:
    *for text I/O*, **only** encodings being supersets of ASCII (such
    as `utf-8`, `windows-1252`, `iso-8859-...`) are supported correctly.
    If an *ASCII-incompatible* encoding is detected, `ValueError` is
    raised:

    >>> with acc.text_reader(encoding='cp500'):
    ...    pass
    ...
    Traceback (most recent call last):
      ...
    ValueError: encoding='cp500' is unsupported as it is not ASCII-compatible

    >>> with acc.text_atomic_writer(encoding='cp500'):
    ...    pass
    ...
    Traceback (most recent call last):
      ...
    ValueError: encoding='cp500' is unsupported as it is not ASCII-compatible

    Obviously, this limitation does *not* apply to *binary I/O*.

    ***

    Note that when reading, as in the case of the `StampedFileAccessor`
    superclass, you can request to check that the file's timestamp is
    not older (not smaller) than the specified value -- then, if it is,
    the exception `StampedFileAccessor.OutdatedError` is raised:

    >>> with acc.binary_reader(minimum_timestamp=8193) as file:
    ...     pass    # Nothing can be read when the timestamp is too old.
    ...                                     # doctest: +IGNORE_EXCEPTION_DETAIL
    Traceback (most recent call last):
      ...
    n6lib.file_helpers.StampedFileAccessor.OutdatedError: ...
    >>> acc.last_read_stamper_id == different_custom_stamper_id
    True
    >>> acc.last_read_timestamp == 12345.678   # (<- ^ not updated because of error)
    True
    >>> acc.last_written_timestamp == 8192.42
    True
    >>> acc.last_read_or_written_timestamp == 8192.42
    True
    >>> with acc.binary_reader(minimum_timestamp=8192) as file:       # Now OK.
    ...     got = file.read()
    ...
    >>> got == example_bytes
    True
    >>> acc.last_read_stamper_id == our_custom_stamper_id
    True
    >>> acc.last_read_timestamp == 8192.42
    True
    >>> acc.last_written_timestamp == 8192.42
    True
    >>> acc.last_read_or_written_timestamp == 8192.42
    True

    >>> with acc.text_reader(minimum_timestamp=8193) as file:
    ...     pass    # Nothing can be read when the timestamp is too old.
    ...                                     # doctest: +IGNORE_EXCEPTION_DETAIL
    Traceback (most recent call last):
      ...
    n6lib.file_helpers.StampedFileAccessor.OutdatedError: ...
    >>> with acc.text_reader(minimum_timestamp=8192) as file:         # Now OK.
    ...     got = file.read()
    ...
    >>> got == example_text
    True

    ***

    Also, the `StampedFileAccessor`-superclass-specific header is "seen"
    by the file methods `seek()` and `tell()`, e.g.:

    >>> with acc.binary_reader() as file:
    ...     told = file.tell()
    ...     seen = file.seek(0)
    ...     told2 = file.tell()
    ...     got = file.read(21)
    ...
    >>> told == 62 and seen == told2 == 0
    True
    >>> got == b'0000000008192.420000\n'  # (timestamp + separator)
    True
    >>> acc.last_read_stamper_id == our_custom_stamper_id
    True
    >>> acc.last_read_timestamp == 8192.42
    True
    >>> acc.last_written_timestamp == 8192.42
    True
    >>> acc.last_read_or_written_timestamp == 8192.42
    True

    Note, however, that the signature (specific to this class) is *not*
    "seen" by `seek()` and `tell()` at all!

    Also, note that any attempt to change any part of the aforementioned
    header (`StampedFileAccessor`-superclass-specific) will be detected
    -- causing an error and making all changes being "rolled back".

    >>> t = 424242
    >>> with acc.binary_atomic_writer() as file:
    ...     _ = file.write(b'Blah-blah-blah')
    ...     _ = file.seek(0)                     # Trying to *change* header...
    ...     _ = file.write(b'ala ma kota')  # (<- *invalid* as part of timestamp)
    ...
    Traceback (most recent call last):
      ...
    RuntimeError: not allowed to change header by overwriting it
    >>> acc.last_read_stamper_id == our_custom_stamper_id
    True
    >>> acc.last_read_timestamp == 8192.42
    True
    >>> acc.last_written_timestamp == 8192.42
    True
    >>> acc.last_read_or_written_timestamp == 8192.42
    True
    >>> with acc.text_reader() as file:
    ...     got = file.read()
    ...
    >>> got == 'uważny\nturysta\n...'                   # *No* changes written.
    True
    >>> acc.last_read_stamper_id == our_custom_stamper_id
    True
    >>> acc.last_read_timestamp == 8192.42
    True
    >>> acc.last_written_timestamp == 8192.42
    True
    >>> acc.last_read_or_written_timestamp == 8192.42
    True

    >>> with acc.text_atomic_writer() as file:
    ...     _ = file.seek(0)                     # Trying to *change* header...
    ...     _ = file.write('0000009876543.210000')  # (<- *valid* as timestamp)
    ...
    Traceback (most recent call last):
      ...
    RuntimeError: not allowed to change header by overwriting it
    >>> with acc.binary_reader() as file:
    ...     got = file.read()
    ...
    >>> got == b'uwa\xc5\xbcny\nturysta\n...'           # *No* changes written.
    True

    >>> with acc.binary_atomic_writer() as file:
    ...     _ = file.seek(61)                    # Trying to *change* header...
    ...     _ = file.write(b'ala ma kota')
    ...
    Traceback (most recent call last):
      ...
    RuntimeError: not allowed to change header by overwriting it
    >>> with acc.text_reader() as file:
    ...     got = file.read()
    ...
    >>> got == 'uważny\nturysta\n...'                   # *No* changes written.
    True
    >>> acc.last_read_stamper_id == our_custom_stamper_id
    True
    >>> acc.last_read_timestamp == 8192.42
    True
    >>> acc.last_written_timestamp == 8192.42
    True
    >>> acc.last_read_or_written_timestamp == 8192.42
    True

    >>> with acc.binary_atomic_writer() as file:
    ...     _ = file.seek(62)    # OK, the header will *not* be touched at all.
    ...     _ = file.write(b'ala ma kota???')
    ...
    >>> acc.last_read_stamper_id == our_custom_stamper_id
    True
    >>> acc.last_read_timestamp == 8192.42
    True
    >>> acc.last_written_timestamp == 424242
    True
    >>> acc.last_read_or_written_timestamp == 424242
    True
    >>> with acc.text_reader() as file:
    ...     got = file.read()
    ...
    >>> got == 'ala ma kota???'    # The content has been written successfully.
    True
    >>> acc.last_read_stamper_id == our_custom_stamper_id
    True
    >>> acc.last_read_timestamp == 424242
    True
    >>> acc.last_written_timestamp == 424242
    True
    >>> acc.last_read_or_written_timestamp == 424242
    True

    >>> with acc.binary_atomic_writer() as file:
    ...     _ = file.seek(61)    # OK, the header will be touched, yet *not* effectively changed.
    ...     _ = file.write(b'\nala ma kota')
    ...
    >>> with acc.text_reader() as file:
    ...     got = file.read()
    ...
    >>> got == 'ala ma kota'       # The content has been written successfully.
    True
    >>> acc.last_read_stamper_id == our_custom_stamper_id
    True
    >>> acc.last_read_timestamp == 424242
    True
    >>> acc.last_written_timestamp == 424242
    True
    >>> acc.last_read_or_written_timestamp == 424242
    True

    ***

    Of course, you can always corrupt your files by tampering with their
    contents manually... :-) And, obviously, it can also be done by some
    other actor/process. *Note*, however, that -- unless they know the
    secret key -- by doing that they will always make your instances of
    `SignedStampedFileAccessor` detect the problem and raise an error
    (`SignedStampedFileAccessor.SignatureError`). This will prevent you
    from even beginning to read any forged data.

    >>> with open(our_path, 'r+b') as f:      # Here we will change some content
    ...     content_before = f.read()         # (without adjusting the signature).
    ...     f.seek(len(content_before) - 2)
    ...     f.write(b'T')        # <- Manually "damaging" the file content...
    ...     f.seek(0)
    ...     content_damaged = f.read()
    ...
    200
    1
    0
    >>> content_before.endswith(b'ala ma kota')
    True
    >>> content_before[-2:]
    b'ta'
    >>> content_damaged[-2:]
    b'Ta'

    >>> with acc2.binary_reader() as file:  # doctest: +IGNORE_EXCEPTION_DETAIL
    ...     pass  # Nothing can be read when the signature verification is negative.
    ...
    Traceback (most recent call last):
      ...
    n6lib.file_helpers.SignedStampedFileAccessor.SignatureError: ...
    >>> acc2.last_read_stamper_id == different_custom_stamper_id
    True
    >>> acc2.last_read_timestamp == 12345.678
    True
    >>> acc2.last_written_timestamp == 12345.678
    True
    >>> acc2.last_read_or_written_timestamp == 12345.678
    True

    >>> with open(our_path, 'r+b') as f:
    ...     content_before = f.read()
    ...     f.seek(len(content_before) - 2)
    ...     f.write(b't')        # <- Manually "repairing" the file content...
    ...     f.seek(0)
    ...     content_repaired = f.read()
    ...
    200
    1
    0
    >>> content_before[-2:]
    b'Ta'
    >>> content_repaired[-2:]
    b'ta'
    >>> content_repaired.endswith(b'ala ma kota')
    True

    >>> with acc2.binary_reader() as file:
    ...     got = file.read()
    ...
    >>> got == b'ala ma kota'
    True
    >>> acc2.last_read_stamper_id == our_custom_stamper_id
    True
    >>> acc2.last_read_timestamp == 424242
    True
    >>> acc2.last_written_timestamp == 12345.678
    True
    >>> acc2.last_read_or_written_timestamp == 424242
    True

    >>> with open(our_path, 'a') as f:      # Here we will append some content
    ...     _ = f.write('ala ma kota')      # (without adjusting the signature).
    ...
    >>> with acc.text_reader() as file:     # doctest: +IGNORE_EXCEPTION_DETAIL
    ...     pass  # Nothing can be read when the signature verification is negative.
    ...
    Traceback (most recent call last):
      ...
    n6lib.file_helpers.SignedStampedFileAccessor.SignatureError: ...

    >>> with acc2.text_atomic_writer() as file:    # (Let's renovate the file...)
    ...     _ = file.write(example_text)
    ...
    >>> acc2.last_read_stamper_id == our_custom_stamper_id
    True
    >>> acc2.last_read_timestamp == 424242
    True
    >>> acc2.last_written_timestamp == 424242
    True
    >>> acc2.last_read_or_written_timestamp == 424242
    True
    >>> with acc2.binary_reader() as file:
    ...     got = file.read()
    ...
    >>> got == example_bytes                       # (OK, the file's valid again)
    True
    >>> acc2.last_read_stamper_id == different_custom_stamper_id
    True
    >>> acc2.last_read_timestamp == 424242
    True
    >>> acc2.last_written_timestamp == 424242
    True
    >>> acc2.last_read_or_written_timestamp == 424242
    True
    >>> with open(our_path, 'r+b') as f:    # Here we will change some part of
    ...     _ = f.seek(140)                 # the superclass-specific header
    ...     _ = f.write(b'ala ma kota')     # (without adjusting the signature).
    ...
    >>> with acc.binary_reader() as file:   # doctest: +IGNORE_EXCEPTION_DETAIL
    ...     pass  # Nothing can be read when the signature verification is negative.
    ...
    Traceback (most recent call last):
      ...
    n6lib.file_helpers.SignedStampedFileAccessor.SignatureError: ...

    >>> with acc2.binary_atomic_writer() as file:  # (Let's renovate the file...)
    ...     _ = file.write(example_bytes)
    ...
    >>> with acc2.binary_reader() as file:
    ...     got = file.read()
    ...
    >>> got == example_bytes                       # (OK, the file's valid again)
    True
    >>> with open(our_path, 'r+b') as f:
    ...     _ = f.seek(30)                  # This will damage the signature.
    ...     _ = f.write(b'0124fab3')
    ...
    >>> with acc.text_reader() as file:     # doctest: +IGNORE_EXCEPTION_DETAIL
    ...     pass  # Nothing can be read when the signature verification is negative.
    ...
    Traceback (most recent call last):
      ...
    n6lib.file_helpers.SignedStampedFileAccessor.SignatureError: ...

    >>> with acc2.binary_atomic_writer() as file:  # (Let's renovate the file...)
    ...     _ = file.write(example_bytes)
    ...
    >>> with acc2.text_reader() as file:
    ...     got = file.read()
    ...
    >>> got == example_text                        # (OK, the file's valid again)
    True
    >>> with open(our_path, 'r+b') as f:
    ...     _ = f.seek(30)                  # This also will damage the signature.
    ...     _ = f.write(b'ala ma kota')
    ...
    >>> with acc.binary_reader() as file:   # doctest: +ELLIPSIS
    ...     pass  # Nothing can be read when the signature verification is negative.
    ...
    Traceback (most recent call last):
      ...
    ValueError: not a valid sig-hexdigest (b'f14a4b4aba6440bb1fa2b02bfb2d07ala ma kota...

    >>> t = 5555.9999999999
    >>> with acc2.text_atomic_writer() as file:    # (Let's renovate the file...)
    ...     _ = file.write(example_text)
    ...
    >>> acc2.last_read_stamper_id == different_custom_stamper_id
    True
    >>> acc2.last_read_timestamp == 424242
    True
    >>> acc2.last_written_timestamp == 5555.999999
    True
    >>> acc2.last_read_or_written_timestamp == 5555.999999
    True
    >>> with acc2.text_reader() as file:
    ...     got = file.read()
    ...
    >>> got == example_text                        # (OK, the file's valid again)
    True
    >>> acc2.last_read_stamper_id == different_custom_stamper_id
    True
    >>> acc2.last_read_timestamp == 5555.999999
    True
    >>> acc2.last_written_timestamp == 5555.999999
    True
    >>> acc2.last_read_or_written_timestamp == 5555.999999
    True
    >>> with open(our_path, 'wt') as f:   # Obviously, this also will damage the signature.
    ...     _ = f.write('ala ma kota')
    ...
    >>> with acc.binary_reader() as file:
    ...     pass  # Nothing can be read when the signature verification is negative.
    ...
    Traceback (most recent call last):
      ...
    ValueError: not a valid sig-hexdigest (b'ala ma kota' does not match the expected pattern)
    >>> acc.last_read_stamper_id == our_custom_stamper_id
    True
    >>> acc.last_read_timestamp == 424242
    True
    >>> acc.last_written_timestamp == 424242
    True
    >>> acc.last_read_or_written_timestamp == 424242
    True

    ***

    In the following example we inspect some internal details (note that
    they *may change when the implementation changes*).

    >>> with acc2.text_atomic_writer() as file:
    ...     file.write(example_text)
    ...
    18
    >>> with open(our_path, 'rb') as f:
    ...     sig_hexdigest = f.read(128)
    ...     sig_sep = f.read(1)
    ...     h_timestamp = f.read(20)
    ...     h_sep1 = f.read(1)
    ...     h_stamper_id = f.read(40)
    ...     h_sep2 = f.read(1)
    ...     body = f.read()
    ...
    >>> sig_hexdigest == hashlib.blake2b(
    ...     h_timestamp + h_sep1 + h_stamper_id + h_sep2 + body,
    ...     key=our_secret_key,
    ... ).hexdigest().encode('ascii')
    True
    >>> sig_sep == h_sep1 == h_sep2 == b'\n'
    True
    >>> h_timestamp == b'0000000005555.999999' and float(h_timestamp) == 5555.999999
    True
    >>> h_stamper_id == different_custom_stamper_id
    True
    >>> body == example_bytes
    True

    """

    #
    # Public interface extensions

    class SignatureError(ValueError):
        """Raised when the file's signature verification fails."""

    def __init__(self,
                 path: AnyPath,
                 *,
                 secret_key: bytes,
                 **kwargs):
        super().__init__(path, **kwargs)
        self._secret_key = secret_key


    #
    # Non-public stuff extensions

    class _HashUpdatingWriter:

        def __init__(self, file: IO[bytes], hash_obj: HashObj):
            self._file = file
            self._hash_obj = hash_obj

        def write(self, data: bytes) -> int:
            self._hash_obj.update(data)
            return self._file.write(data)

    @staticmethod
    def _make_hash_obj(secret_key) -> HashObj:
        # Note: the BLAKE2 algorithm supports *keyed mode* -- "a faster
        # and simpler replacement for HMAC" (see the docs of `hashlib`).
        BLAKE2_KEY_MAX_LENGTH = 64  # noqa
        blake2_key = secret_key[:BLAKE2_KEY_MAX_LENGTH]
        secret_rest = secret_key[BLAKE2_KEY_MAX_LENGTH:]
        hash_obj = hashlib.blake2b(secret_rest, key=blake2_key)
        assert isinstance(hash_obj, HashObj)
        return hash_obj

    def _get_meta_field_properties(self) -> dict[str, StampedFileAccessor._FieldProps]:
        example_hash_obj = self._make_hash_obj(secret_key=b'example')
        hexdigest_length = 2 * example_hash_obj.digest_size
        meta_field_properties = super()._get_meta_field_properties() | {
            'sig-hexdigest': self._FieldProps(
                regex=re.compile(rb'\A[0-9a-f]{%d}\Z' % hexdigest_length),
                length=hexdigest_length,
            ),
        }
        if __debug__:
            example_hexdigest = example_hash_obj.hexdigest().encode('ascii')
            assert meta_field_properties['sig-hexdigest'].regex.search(example_hexdigest)
            assert meta_field_properties['sig-hexdigest'].length == len(example_hexdigest)
        return meta_field_properties

    def _get_names_of_supported_open_kwargs(self, mode: str) -> set[str]:
        if self._is_atomic_writer_mode(mode):
            # (let's be explicit; only these arguments are supported
            # by `tempfile.NamedTemporaryFile()` -- see: the method
            # `_get_atomic_writer_underlying_cm()` defined below...)
            names = {'buffering'}
            if self._is_text_mode(mode):
                names.update({'encoding', 'errors', 'newline'})
            return names
        return super()._get_names_of_supported_open_kwargs(mode)

    @contextlib.contextmanager
    def _pure_reader_cm(self,
                        path: Path,
                        mode: PureReaderMode,
                        open_kwargs: KwargsDict,
                        **kwargs) -> Generator[IO]:

        with tempfile.NamedTemporaryFile('wb', prefix=__name__) as temp_writer:
            hash_obj = self._make_hash_obj(self._secret_key)
            hash_upd_writer = self._HashUpdatingWriter(temp_writer, hash_obj)

            with open(path, 'rb') as target_reader:
                sig_hexdigest = self._consume_signature(target_reader)
                shutil.copyfileobj(target_reader, hash_upd_writer)

            self._verify_sig_hexdigest(hash_obj, sig_hexdigest)

            temp_writer.flush()
            temp_path = Path(temp_writer.name)
            with super()._pure_reader_cm(temp_path, mode, open_kwargs, **kwargs) as file:

                yield file

    def _consume_signature(self, file: IO) -> bytes:
        hexdigest = self._consume_meta_field('sig-hexdigest', file)
        self._consume_meta_field('separator', file)
        return hexdigest

    def _verify_sig_hexdigest(self, hash_obj: HashObj, sig_hexdigest: bytes) -> None:
        computed_hexdigest = hash_obj.hexdigest().encode('ascii')
        if not secrets.compare_digest(sig_hexdigest, computed_hexdigest):
            raise self.SignatureError('signature does not match rest of file content')

    @contextlib.contextmanager
    def _atomic_writer_cm(self,
                          path: Path,
                          mode: AtomicWriterMode,
                          open_kwargs: KwargsDict,
                          *,
                          stale_tmp_mtime_age: dt.timedelta | float | int | None = (
                              dt.timedelta(hours=48)
                          ),
                          do_fsync: bool | Literal['auto'] = 'auto',
                          **kwargs) -> Generator[IO]:

        with AtomicWriterProvider(
            path, 'wb',
            stale_tmp_mtime_age=stale_tmp_mtime_age,
            do_fsync=do_fsync,
        ) as target_writer:

            with super()._atomic_writer_cm(
                path, mode, open_kwargs,
                stale_tmp_mtime_age=stale_tmp_mtime_age,
                do_fsync=do_fsync,
                **kwargs,
            ) as file:
                # (`file` is supposed to be from a `NamedTemporaryFile()` without
                # a custom `dir` -- see the `_get_atomic_writer_underlying_cm()`
                # method defined below...)
                assert getattr(file, 'name', '').startswith(tempfile.gettempdir())

                yield file

                dummy_signature = self._prepare_new_signature(hash_obj=None)
                assert target_writer.tell() == 0
                target_writer.write(dummy_signature)
                target_writer.flush()
                after_sig_pos = target_writer.tell()

                hash_obj = self._make_hash_obj(self._secret_key)
                hash_upd_writer = self._HashUpdatingWriter(target_writer, hash_obj)

                file.flush()
                with open(file.name, 'rb') as temp_reader:
                    shutil.copyfileobj(temp_reader, hash_upd_writer)

            real_signature = self._prepare_new_signature(hash_obj)
            assert len(real_signature) == len(dummy_signature)
            target_writer.flush()
            target_writer.seek(0)
            target_writer.write(real_signature)
            target_writer.flush()
            assert after_sig_pos == target_writer.tell()

    def _get_atomic_writer_underlying_cm(self,
                                         path: Path,
                                         mode: AtomicWriterMode,
                                         open_kwargs: KwargsDict,
                                         /,
                                         *_rest_args) -> ContextManager[IO]:
        # Note: here `path` and `*_rest_args` are ignored.
        return tempfile.NamedTemporaryFile(mode, prefix=__name__, **open_kwargs)

    def _prepare_new_signature(self, hash_obj: HashObj | None) -> bytes:
        sig_hexdigest = (
            hash_obj.hexdigest().encode('ascii') if hash_obj is not None
            else self._meta_field_properties['sig-hexdigest'].length * b'0')
        return b'%b%b' % (sig_hexdigest, self._FIELD_SEPARATOR)


#
# Other helpers
#


class HardenedBinaryWriter(BinaryIO):

    """
    TODO: doc, tests...

    The writer retains a `<data-file-name>.lock` coordination file.
    All writers and discard operations for a data file must use the same
    paths and locking protocol; the coordination file must not be removed
    while any of them may be running.
    """

    def __init__(
        self,
        file_path: AnyPath,
        /, *,
        buffer_size: int | None = None,
        exist_ok: bool = True,
        missing_ok: bool = False,
        creation_permission_mode: int = 0o600,
    ):
        path, integrity_flag_path, lock_path = self._get_paths(file_path)
        buffer_size = self._validate_buffer_size(buffer_size)
        open_flags = self._get_open_flags(exist_ok, missing_ok)
        creation_permission_mode = self._validate_creation_permission_mode(
            creation_permission_mode,
        )

        self._name = str(path)
        self._mode = 'r+b' if exist_ok else 'x+b'
        self._buffer_size_soft_limit = buffer_size
        self._buffer_items = []

        with contextlib.ExitStack() as temp_close_stack, \
             contextlib.ExitStack() as writer_close_stack:

            lock_fd = self._acquire_coordination_lock(lock_path)
            temp_close_stack.callback(os.close, lock_fd)

            fd = self._existing_file_fd_or_none(
                path,
                open_flags,
                temp_close_stack,
            )

            self._integrity_ok = self._prepare_integrity_ok_flag(
                fd,
                integrity_flag_path,
                temp_close_stack,
            )
            self._integrity_problem_details = set()

            if fd is not None:
                self._raise_if_integrity_problem()
            else:
                fd = self._new_file_fd(
                    path,
                    open_flags,
                    creation_permission_mode,
                    temp_close_stack,
                )
            self._fd = fd
            writer_close_stack.callback(setattr, self, '_fd', -1)

            abnormal_finalizer = None  # (later set to the actual finalizer)
            fd_fsync = functools.partial(os.fsync, fd)
            fd_close = functools.partial(os.close, fd)
            lock_fd_close = functools.partial(os.close, lock_fd)
            integrity_ok = self._integrity_ok

            def on_close():
                # Note: we avoid using a `contextlib.ExitStack` here,
                # because of the problem mentioned in the comment in
                # the `__exit__()` definition.
                try:
                    try:
                        try:
                            try:
                                try:
                                    if abnormal_finalizer is not None:
                                        abnormal_finalizer.detach()
                                finally:
                                    self._fsync_data_and_persist_problem()
                            finally:
                                fd_close()
                        finally:
                            integrity_ok.close()
                    finally:
                        if integrity_ok.operation_failed:
                            self._integrity_problem_details.add(
                                'integrity flag operation failed'
                            )
                finally:
                    lock_fd_close()

            self._register_on_close_callback(
                on_close,
                temp_close_stack,
                writer_close_stack,
            )

            self_repr = self._get_self_repr_safely()
            problem_details = self._integrity_problem_details

            def on_abnormal_gc():
                # Note: we avoid using a `contextlib.ExitStack` here,
                # because of the problem mentioned in the comment in
                # the `__exit__()` definition.
                try:
                    try:
                        try:
                            try:
                                try:
                                    warn_msg = (
                                        f'{self_repr} has not been '
                                        f'properly flushed and closed!'
                                    )
                                    if problem_details:
                                        problem_msg = '; '.join(
                                            sorted(problem_details)
                                        )
                                        warn_msg += (
                                            f' Also, other problems '
                                            f'with it have been noted: '
                                            f'{problem_msg}.'
                                        )
                                    print(warn_msg, file=sys.stderr)
                                finally:
                                    integrity_ok.unset(sync=True)
                            finally:
                                fd_fsync()
                        finally:
                            fd_close()
                    finally:
                        integrity_ok.close()
                finally:
                    lock_fd_close()

            abnormal_finalizer = weakref.finalize(self, on_abnormal_gc)

            self._io_pos = self._flushed_upper_bound = self._cur_file_size()
            self._fsync_on_next_flush = False

            writer_close_stack.callback(self._persist_recorded_integrity_problem)
            writer_close_stack.callback(self._raise_if_integrity_problem)
            writer_close_stack.callback(self._deal_with_any_remaining_buffer_items)
            writer_close_stack.callback(self._do_flush, fsync=True, exiting=True)

            self._close_stack = writer_close_stack.pop_all()

    _name: Final[str]
    _mode: Final[str]
    _buffer_size_soft_limit: Final[int]
    _integrity_ok: Final[FilesystemExclusiveFlag]
    _integrity_problem_details: Final[set[str]]
    _close_stack: Final[contextlib.ExitStack]

    _buffer_items: list[_BufferItem]
    _fd: int
    _io_pos: int
    _flushed_upper_bound: int
    _fsync_on_next_flush: bool

    #
    # Public class-level interface

    DEFAULT_BUFFER_SIZE: Final = max(128 * 1024, io.DEFAULT_BUFFER_SIZE)

    class IntegrityError(RuntimeError):
        """Raised if data integrity is uncertain or cannot be maintained."""

    @classmethod
    def discard_everything(cls, file_path: AnyPath, /) -> None:
        """
        Discard the data file and its integrity flag, if present.

        A persistent coordination lock file is retained to prevent races
        with other writers and discard operations using the same path.
        The parent directory must exist. If the lock is already held,
        `RuntimeError` is raised. Other filesystem errors propagate;
        deletion may be incomplete, so the caller must not assume success
        on error.

        All participants must use this locking protocol and the same
        paths; removing the coordination lock file while it may be in
        use is unsafe.
        """
        path, flag_path, lock_path = cls._get_paths(file_path)
        lock_fd = cls._acquire_coordination_lock(lock_path)
        try:
            try:
                flag_fd = os.open(flag_path, os.O_RDWR | os.O_CLOEXEC)
            except FileNotFoundError:
                flag_fd = None
            try:
                if flag_fd is not None:
                    cls._flock_fd_non_blocking(flag_fd, flag_path)
                path.unlink(missing_ok=True)
                fsync_dir(path.parent)
                flag_path.unlink(missing_ok=True)
                fsync_dir(path.parent)
            finally:
                if flag_fd is not None:
                    os.close(flag_fd)
        finally:
            os.close(lock_fd)

    #
    # Public instance-level interface

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def name(self) -> str:
        return self._name

    @property
    def flushed_upper_bound(self) -> int:
        return self._flushed_upper_bound

    @property
    def closed(self) -> bool:
        return self._fd == -1

    @property
    def integrity_problem(self) -> bool:
        return bool(self.integrity_problem_info)

    @property
    def integrity_problem_info(self) -> str:
        problem_found = False

        try:
            flag = self._integrity_ok
            if flag.operation_failed:
                self._integrity_problem_details.add(
                    'integrity flag operation failed'
                )
            if self._integrity_problem_details or not (
                flag if not flag.closed
                else flag.get_close_info().state_when_closing
            ):
                problem_found = True
        except BaseException as exc:
            self._integrity_problem_details.add(
                f'failed to fully examine the integrity status '
                f'({make_exc_ascii_str(exc)})'
            )
            if not isinstance(exc, Exception):
                raise
            problem_found = True

        if problem_found:
            return (
                '; '.join(sorted(self._integrity_problem_details))
                or 'unknown integrity problem'
            )
        else:
            return ''

    def declare_integrity_problem(self, info: str) -> None:
        self._verify_not_closed()
        self._mark_integrity_problem(
            f'external declaration of integrity problem: {info}'
        )

    def fileno(self) -> int:
        fd = self._fd
        if fd == -1:
            raise ValueError(f'{self!a} has already been closed')
        return fd

    def close(self) -> None:
        self.__exit__(None, None, None)

    def __enter__(self) -> Self:
        self._verify_not_closed()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        # Here we have a bit of dark magic to get around this problem:
        # https://github.com/python/cpython/issues/102201 (the purpose
        # is to ensure proper exception chaining...).
        try:
            if exc_type is None:
                exc = self.__NormalExit(f'Gracefully closing {self!a}...')
                raise exc
            elif exc is not sys.exc_info()[1]:
                raise exc.with_traceback(tb)
        except BaseException as e:
            if e is not exc is not None is e.__context__:
                e.__context__ = exc
            self._close_stack.__exit__(type(e), e, e.__traceback__)
            if e is not exc:
                raise
        else:
            self._close_stack.__exit__(exc_type, exc, tb)

    # `write()` and `write_chunks()` accept independent sequences of
    # flush and rollback callbacks; either may be empty, and there is no
    # one-to-one pairing. Flush callbacks run in write order during a
    # flush, before it is committed. Rollback callbacks run in write order
    # for the whole rolled-back batch, even when some or all flush callbacks
    # did not run; they must be idempotent and collectively restore the
    # pre-batch state. Callbacks must not re-enter or mutate the writer
    # instance.

    def write(
        self,
        data: Buffer,
        /, *,
        flush: bool | Literal['auto'] = 'auto',
        fsync_on_flush: bool = False,
        use_uncopied_mutable: bool = False,
        flush_callbacks: Sequence[Callable[[], object]] = (),
        rollback_callbacks: Sequence[Callable[[], object]] = (),
    ) -> int:
        data_size = self._do_write(
            data,
            flush,
            fsync_on_flush,
            use_uncopied_mutable,
            flush_callbacks,
            rollback_callbacks,
        )
        return data_size

    def write_chunks(
        self,
        data_chunks: Iterable[Buffer],
        /, *,
        flush: bool | Literal['auto'] = 'auto',
        fsync_on_flush: bool = False,
        use_uncopied_mutable: bool = False,
        flush_callbacks: Sequence[Callable[[], object]] = (),
        rollback_callbacks: Sequence[Callable[[], object]] = (),
    ) -> int:
        data_size = self._do_write(
            data_chunks,
            flush,
            fsync_on_flush,
            use_uncopied_mutable,
            flush_callbacks,
            rollback_callbacks,
            multi=True,
        )
        return data_size

    def writelines(self, lines: Iterable[Buffer], /) -> None:
        self._verify_not_closed()  # (<- before touching the iterable)
        for line in lines:
            self.write(line)

    def write_raw(
        self,
        data: Buffer,
        /, *,
        fsync: bool = False,
        use_uncopied_mutable: bool = False,
    ) -> int:
        self._verify_not_closed()

        if self._buffer_items:
            raise ValueError(
                f'{self!a}: write_raw() is not allowed '
                f'because some unflushed data is pending'
            )

        if self._flushed_upper_bound > self._io_pos:
            self._flushed_upper_bound = self._io_pos

        written_size = write_chunks(
            self._fd, self._io_pos, [data],
            use_uncopied_mutable=use_uncopied_mutable,
        )
        if written_size > 0:
            self._io_pos += written_size
            self._flushed_upper_bound = self._io_pos

        if fsync:
            self._fsync_data_and_persist_problem()
            self._sync_integrity_flag()

        return written_size

    def seek(
        self,
        offset: int,
        whence: int = 0,
        /, *,
        fsync: bool = False,
    ) -> int:
        self._verify_not_closed()
        self._do_flush(fsync)
        if whence == 0:
            abs_pos = offset
        elif whence == 1:
            abs_pos = self._io_pos + offset
        elif whence == 2:
            abs_pos = self._cur_file_size() + offset
        else:
            raise ValueError(
                f'{whence=!a} is not supported'
            )
        abs_pos = int(abs_pos)
        if abs_pos < 0:
            raise ValueError(
                f'{offset=!a} with {whence=!a} results '
                f'in a negative position ({abs_pos})'
            )
        self._io_pos = abs_pos
        return abs_pos

    def seek_at_end(self, *, fsync: bool = False) -> int:
        self._verify_not_closed()
        self._do_flush(fsync)
        self._io_pos = abs_pos = self._cur_file_size()
        return abs_pos

    def tell(self) -> int:
        self._verify_not_closed()
        return self._io_pos + self._cur_buffer_size()

    def truncate(
        self,
        size: int | None = None,
        /, *,
        seek_at_end: bool = False,
        fsync: bool = False,
    ) -> int:
        self._verify_not_closed()
        size = self.tell() if size is None else int(size)
        if size < 0:
            raise ValueError(
                f'{size=!a} (negative) is not allowed'
            )
        self._do_flush(fsync)
        if self._flushed_upper_bound > size:
            self._flushed_upper_bound = size
        os.truncate(self._fd, size)
        if seek_at_end:
            self._io_pos = size
        if fsync:
            self._fsync_data_and_persist_problem()
            self._sync_integrity_flag()
        return size

    def flush(self, *, fsync: bool = False) -> None:
        self._verify_not_closed()
        self._do_flush(fsync)

    def flush_if_needed_for_reading(
        self,
        read_upper_bound: int,
        *,
        fsync: bool = False,
    ) -> bool:
        self._verify_not_closed()
        if read_upper_bound > self._flushed_upper_bound:
            self._do_flush(fsync)
            return True
        return False

    def writable(self) -> bool:
        self._verify_not_closed()
        return True

    def seekable(self) -> bool:
        self._verify_not_closed()
        return True

    def readable(self) -> bool:
        self._verify_not_closed()
        return False

    def isatty(self) -> bool:
        self._verify_not_closed()
        return False

    __repr__ = attr_repr('name')

    #
    # Unsupported operations

    def __iter__(self) -> Iterator[bytes]:
        return self

    def __next__(self) -> bytes:
        self._raise_unsupported_reading_exc()

    def read(self, n: int = -1, /) -> bytes:
        self._raise_unsupported_reading_exc()

    def readline(self, limit: int = -1, /) -> bytes:
        self._raise_unsupported_reading_exc()

    def readlines(self, hint: int = -1, /) -> list[bytes]:
        self._raise_unsupported_reading_exc()

    #
    # Non-public helpers

    class __NormalExit(Exception):
        """Internal exception used by the implementation of `__exit__()`."""

    class _BufferItem(NamedTuple):
        data_views: Sequence[memoryview]
        accumulated_size: int
        flush_callbacks: Sequence[Callable[[], Any]]
        rollback_callbacks: Sequence[Callable[[], Any]]

    class _RollbackMemo(NamedTuple):
        trunc_at: int | None
        chunks: Sequence[bytes]
        size: int
        callbacks: Sequence[Callable[[], Any]]

    _verify_not_closed = fileno

    @staticmethod
    def _get_paths(path: AnyPath) -> tuple[Path, Path, Path]:
        file_path = as_path(path)
        integrity_flag_path = file_path.with_name(
            file_path.name + '.integrity-flag',
        )
        lock_path = file_path.with_name(
            file_path.name + '.lock',
        )
        return file_path, integrity_flag_path, lock_path

    @classmethod
    def _acquire_coordination_lock(cls, lock_path: Path) -> int:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
        try:
            cls._flock_fd_non_blocking(fd, lock_path)
        except:
            os.close(fd)
            raise
        return fd

    @staticmethod
    def _flock_fd_non_blocking(fd: int, path: Path) -> None:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(f'{str(path)!a}: file already `flock`-ed') from exc

    def _validate_buffer_size(self, buffer_size: int | None) -> int:
        buffer_size = (
            int(buffer_size) if buffer_size is not None
            else self.DEFAULT_BUFFER_SIZE
        )
        if buffer_size < 0:
            raise ValueError(
                f'{buffer_size=!a} (negative) is not allowed'
            )
        return buffer_size

    def _get_open_flags(self, exist_ok: bool, missing_ok: bool) -> int:
        flags = os.O_RDWR | os.O_CLOEXEC
        if missing_ok:
            flags |= os.O_CREAT
            if not exist_ok:
                flags |= os.O_EXCL
        elif not exist_ok:
            raise ValueError(
                f'disallowed combination of arguments: '
                f'{exist_ok=!a} and {missing_ok=!a}'
            )
        return flags

    def _validate_creation_permission_mode(self, creation_permission_mode: int) -> int:
        creation_permission_mode = int(creation_permission_mode)
        if 0 <= creation_permission_mode <= 0o7777:
            return creation_permission_mode
        raise ValueError(
            f'{creation_permission_mode=!a} (outside '
            f'the range 0..0o7777) is not allowed'
        )

    def _existing_file_fd_or_none(
        self,
        path: Path,
        open_flags: int,
        temp_close_stack: contextlib.ExitStack
    ) -> int | None:
        fd = self._maybe_open_existing(
            path,
            open_flags,
        )
        if fd is not None:
            temp_close_stack.callback(os.close, fd)
        return fd

    def _prepare_integrity_ok_flag(
        self,
        fd: int | None,
        integrity_flag_path: Path,
        temp_close_stack: contextlib.ExitStack
    ) -> FilesystemExclusiveFlag:
        try:
            integrity_ok = FilesystemExclusiveFlag(
                integrity_flag_path,
                sync_every_change=False,
                initial_presync_callback=(
                    functools.partial(os.fsync, fd) if fd is not None
                    else None
                ),
                state_on_creation=False,
                fallback_state=False,
            )
        except FilesystemExclusiveFlag.InvalidContentError as exc:
            raise self.IntegrityError(
                f'integrity flag file corruption detected'
                f'({make_exc_ascii_str(exc)})'
            ) from exc
        temp_close_stack.callback(integrity_ok.close)
        return integrity_ok

    def _new_file_fd(
        self,
        path: Path,
        open_flags: int,
        creation_permission_mode: int,
        temp_close_stack: contextlib.ExitStack
    ) -> int:
        fd = self._open_new(
            path,
            open_flags,
            creation_permission_mode,
        )
        temp_close_stack.callback(os.close, fd)

        os.fsync(fd)
        fsync_dir(path.parent)

        try:
            self._integrity_ok.set(sync=True)
        except:
            self._mark_integrity_problem(
                'failed to set or sync integrity flag'
            )
            raise
        return fd

    def _register_on_close_callback(
        self,
        on_close: Callable[[], None],
        temp_close_stack: contextlib.ExitStack,
        writer_close_stack: contextlib.ExitStack
    ):
        # Safely transfer the responsibility to `writer_close_stack`...
        handoff_stack = temp_close_stack.pop_all()
        try:
            writer_close_stack.callback(on_close)
        except:
            handoff_stack.close()
            raise

    def _maybe_open_existing(
        self,
        path: Path,
        flags: int,
    ) -> int | None:
        if flags & os.O_EXCL:
            return None
        try:
            return os.open(path, flags & ~os.O_CREAT)
        except FileNotFoundError:
            if flags & os.O_CREAT:
                return None
            raise

    def _open_new(
        self,
        path: Path,
        flags: int,
        creation_permission_mode: int,
    ) -> int:
        if flags & os.O_EXCL:
            try:
                os.lstat(path)
            except FileNotFoundError:
                pass
            else:
                raise FileExistsError(
                    errno.EEXIST, os.strerror(errno.EEXIST), str(path),
                )
        # A stale flag must not certify a newly created or racing target.
        self._integrity_ok.unset(sync=True)
        return os.open(path, flags | os.O_EXCL, creation_permission_mode)

    def _cur_file_size(self) -> int:
        return os.stat(self._fd).st_size

    def _cur_buffer_size(self) -> int:
        if buffer_items := self._buffer_items:
            return buffer_items[-1].accumulated_size
        return 0

    @overload
    def _do_write(
        self,
        data: Buffer,
        /,
        flush: bool | Literal['auto'],
        fsync_on_flush: bool,
        use_uncopied_mutable: bool,
        flush_callbacks: Sequence[Callable[[], object]],
        rollback_callbacks: Sequence[Callable[[], object]],
        *,
        multi: Literal[False] = False,
    ) -> int: ...

    @overload
    def _do_write(
        self,
        data_chunks: Iterable[Buffer],
        /,
        flush: bool | Literal['auto'],
        fsync_on_flush: bool,
        use_uncopied_mutable: bool,
        flush_callbacks: Sequence[Callable[[], object]],
        rollback_callbacks: Sequence[Callable[[], object]],
        *,
        multi: Literal[True],
    ) -> int: ...

    def _do_write(
        self,
        data: Buffer | Iterable[Buffer],
        /,
        flush: bool | Literal['auto'],
        fsync_on_flush: bool,
        use_uncopied_mutable: bool,
        flush_callbacks: Sequence[Callable[[], object]],
        rollback_callbacks: Sequence[Callable[[], object]],
        *,
        multi: bool = False,
    ) -> int:
        if not (flush is True or flush is False or flush == 'auto'):
            raise TypeError(f"{flush=!a} (should be True, False or 'auto')")

        self._verify_not_closed()

        data_chunks = cast(Iterable[Buffer], (
            data if multi else (data,)
        ))
        data_views = []
        data_size = 0
        try:
            for chunk in data_chunks:
                view = as_byte_view(
                    chunk, use_uncopied_mutable=use_uncopied_mutable,
                )
                data_views.append(view)
                data_size += view.nbytes

            # In the event (unlikely, but not impossible) that iterating
            # over `data_chunks` has resulted in the writer being closed
            # (given that `data_chunks` may also be a generator...).
            self._verify_not_closed()

            new_buffer_size = self._cur_buffer_size() + data_size

            if self._flushed_upper_bound > self._io_pos:
                self._flushed_upper_bound = self._io_pos
            if fsync_on_flush:
                self._fsync_on_next_flush = True

            buffer_item = self._BufferItem(
                data_views,
                new_buffer_size,
                flush_callbacks,
                rollback_callbacks,
            )
        except:
            for view in data_views:
                try:
                    view.release()
                except Exception:  # noqa
                    pass
            raise

        self._buffer_items.append(buffer_item)

        if flush == 'auto':
            flush = (new_buffer_size > self._buffer_size_soft_limit)
        if flush:
            # Note: there is no need to pass `fsync=fsync_on_flush`, as
            # `fsync_on_flush` has already been handled (see above...).
            self._do_flush()

        return data_size

    def _do_flush(
        self,
        fsync: bool = False,
        *,
        exiting: bool = False,
    ) -> None:
        if exiting and self.integrity_problem:
            # `self._raise_if_integrity_problem` will be
            # called anyway -- as `self._close_stack`'s callback.
            return

        self._raise_if_integrity_problem()

        if self._fsync_on_next_flush:
            fsync = True

        buffer_items = self._buffer_items
        if not buffer_items:
            if fsync:
                self._fsync_data_and_persist_problem()
                self._sync_integrity_flag()
                self._fsync_on_next_flush = False
            return

        buffer_size = buffer_items[-1].accumulated_size
        io_pos = self._io_pos
        if self._flushed_upper_bound > io_pos:
            self._flushed_upper_bound = io_pos

        rollback_memo = self._prepare_rollback(buffer_size)
        before_io_flushing = True
        try:
            try:
                self._integrity_ok.unset(sync=fsync)

                before_io_flushing = False
                self._do_io_flushing(buffer_size)
                self._io_pos += buffer_size
                self._buffer_items = []

                for item in buffer_items:
                    for callback in item.flush_callbacks:
                        callback()

                if fsync:
                    self._fsync_data()
                self._integrity_ok.set(sync=fsync)
            except:
                if not self._integrity_ok:
                    self._buffer_items = []
                    self._io_pos = io_pos

                    if fsync:
                        try:
                            self._sync_integrity_flag()
                        except:
                            self._integrity_problem_details.add(
                                'failed to sync integrity flag '
                                '(already unset)'
                            )
                            raise

                    if not before_io_flushing:
                        self._rollback_io_flushing(rollback_memo)
                    for callback in rollback_memo.callbacks:
                        callback()

                    if fsync:
                        self._fsync_data()
                    if not (self._integrity_problem_details
                            or self._integrity_ok.operation_failed):
                        self._integrity_ok.set(sync=fsync)
                    self._fsync_on_next_flush = False
                raise
            else:
                if buffer_size > 0:
                    self._flushed_upper_bound = self._io_pos
                self._fsync_on_next_flush = False
            finally:
                if self._buffer_items is not buffer_items:
                    self._release_buffer_views(buffer_items)
        except BaseException as exc:
            if not self._integrity_ok:
                self._integrity_problem_details.add(
                    f'{type(exc).__qualname__} in a '
                    f'critical part of flush/rollback'
                )
            raise

    def _prepare_rollback(self, buffer_size: int) -> _RollbackMemo:
        if buffer_size > 0:
            io_pos = self._io_pos
            file_size = self._cur_file_size()
            trunc_at = file_size if file_size < io_pos + buffer_size else None
            chunks, size = read_chunks(self._fd, io_pos, buffer_size)
        else:
            trunc_at = None
            chunks = []
            size = 0
        return self._RollbackMemo(
            trunc_at, chunks, size,
            callbacks=[
                callback
                for item in self._buffer_items
                for callback in item.rollback_callbacks
            ],
        )

    def _do_io_flushing(self, buffer_size: int) -> None:
        if buffer_size > 0:
            data_views = [
                view
                for item in self._buffer_items
                for view in item.data_views
            ]
            written_size = write_byte_views(self._fd, self._io_pos, data_views)
            assert written_size == buffer_size

    def _rollback_io_flushing(self, rollback_memo: _RollbackMemo) -> None:
        if (trunc_at := rollback_memo.trunc_at) is not None:
            os.truncate(self._fd, trunc_at)
        if (size := rollback_memo.size) > 0:
            written_size = write_chunks(
                self._fd,
                self._io_pos,
                rollback_memo.chunks,
            )
            assert written_size == size

    def _release_buffer_views(
        self,
        buffer_items: Sequence[_BufferItem],
    ) -> None:
        errors = 0
        last_error = None
        try:
            for item in buffer_items:
                for view in item.data_views:
                    try:
                        view.release()
                    except Exception as exc:
                        errors += 1
                        last_error = exc
            if last_error is not None:
                raise RuntimeError(
                    f'failed to release {errors} buffer views'
                ) from last_error
        finally:
            # Break the traceback's reference cycle, if any.
            del last_error

    def _deal_with_any_remaining_buffer_items(self) -> None:
        try:
            if buffer_items := self._buffer_items:
                try:
                    self._release_buffer_views(buffer_items)
                finally:
                    self._mark_integrity_problem(
                        'left unflushed data and/or '
                        'unused rollback callbacks'
                    )
        finally:
            self._buffer_items = []

    def _mark_integrity_problem(self, info: str) -> None:
        try:
            self._integrity_problem_details.add(info)
        finally:
            try:
                self._integrity_ok.unset(sync=True)
            except:
                self._integrity_problem_details.add(
                    'failed to unset or sync integrity flag'
                )
                raise

    def _sync_integrity_flag(self) -> None:
        try:
            flag = self._integrity_ok
            if flag:
                flag.set(sync=True)
            else:
                flag.unset(sync=True)
        except OSError:
            self._integrity_problem_details.add('integrity flag operation failed')
            self._persist_recorded_integrity_problem()
            raise

    def _fsync_data_and_persist_problem(self) -> None:
        try:
            self._fsync_data()
        except OSError:
            self._persist_recorded_integrity_problem()
            raise

    def _fsync_data(self) -> None:
        try:
            os.fsync(self._fd)
        except OSError:
            self._integrity_problem_details.add('failed to sync the file')
            raise

    def _persist_recorded_integrity_problem(self) -> None:
        if self._integrity_problem_details or self._integrity_ok.operation_failed:
            try:
                self._integrity_ok.unset(sync=True)
            except:
                self._integrity_problem_details.add(
                    'failed to unset or sync integrity flag'
                )
                raise

    def _raise_if_integrity_problem(self) -> None:
        if info := self.integrity_problem_info:
            raise self.IntegrityError(
                f'{self._get_self_repr_safely()}: a file integrity '
                f'problem has been detected (data/state corruption '
                f'is likely) [extra details: {info}]'
            )

    def _raise_unsupported_reading_exc(self) -> NoReturn:
        raise io.UnsupportedOperation(
            f'{self.__class__.__qualname__} does '
            f'not support any reading operations'
        )

    def _get_self_repr_safely(self) -> str:
        try:
            return ascii(self)
        except AttributeError:  # noqa
            return f'<{self.__class__.__qualname__} instance...>'


class FilesystemExclusiveFlag:

    """
    A filesystem-backed boolean flag protected by an exclusive file lock.

    Constructor arguments:
        `flag_file_path` (obligatory):
            The path of the flag file to open or create.
        `creation_permission_mode` (default: `0o600`):
            The permission bits to request when creating the file, subject
            to the process umask. Used only if the file does not exist.
        `sync_every_change` (keyword-only; default: `True`):
            Whether to sync each state change immediately (by applying
            `os.fdatasync()` to the flag's file descriptor).
        `initial_presync_callback` (keyword-only; default: `None`):
            An optional argumentless callable, called during construction
            after the flag is initialized or validated, while the lock is
            held, and before the initial file and directory syncs.
        `state_on_creation` (keyword-only; default: `False`):
            The initial boolean state for a newly created flag file.
            It does not change an existing file.
        `fallback_state` (keyword-only; default: `None`):
            A conservative state to write and sync on an `OSError` (from
            a flag write or sync, a read for `set()` or `unset()`, or the
            initial pre-sync callback or directory sync, or a close-time
            read needed to rewrite a state not confirmed as synced). If
            `None`, no fallback is attempted. The attempt is best effort,
            and the original error still propagates (except that a
            fallback or cleanup error replaces the earlier error, which
            remains available as its exception context).

    Construction opens/creates the flag file and acquires a non-blocking
    exclusive lock on it ([`flock`]-based); a `RuntimeError` is raised
    if the file is already locked (e.g., by another process). A newly
    created file is initialized to `state_on_creation`. An existing file
    containing an invalid or missing flag byte is rejected (by raising a
    `FilesystemExclusiveFlag.InvalidContentError`). After calling the
    optional callback, construction syncs the file (with `os.fsync()`)
    and its parent directory. Callback and sync errors propagate; the
    lock is released if construction fails. An error during cleanup can
    replace an earlier error, which is retained as its exception context.

    Use `set()` and `unset()` to request a state. Their keyword-only `sync`
    argument defaults to `None` (then `sync_every_change` is used); `True`
    always syncs, even if the state is unchanged, and `False` skips the
    normal sync (even if `sync_every_change` was set to `True` on the
    constructor call). A failure may still trigger a fallback sync.
    When `sync` is `None` and `sync_every_change` is `True`, the
    state is synced if it is changed, but also if it is unchanged yet
    `state_unconfirmed` is true (see below...). Whenever a state is synced
    while `state_unconfirmed` is true, the requested state is first
    rewritten.

    `bool(flag)` reads the file, except that after a failed update or sync
    it reports `fallback_state`, if configured, until a state is
    successfully written and synced. A read error from `bool(flag)` itself
    propagates without attempting the fallback.

    `last_requested` is the last state explicitly requested by `set()` or
    `unset()`, or the initial state if neither has been called; fallback
    does not change it.

    `state_unconfirmed` indicates that the effective state has not been
    confirmed by a successful sync, for example after an unsynced change
    or an operation whose fallback did not succeed. A successful fallback
    clears it.

    `operation_failed` records whether an update, sync or close-time read
    for rewriting failed during this instance's lifetime; it remains true
    after successful recovery.

    These properties do not persist across reopening.

    A successful fallback does not make the original operation successful;
    in particular, the fallback state may differ from the state the caller
    requested.

    `name` is the flag-file path as a string; `fileno()` returns its open
    descriptor, which remains owned by this object.

    `close()` rewrites the effective state if `state_unconfirmed` is true
    and then syncs the flag file. If a fallback is active, it is the state
    rewritten; otherwise, the state read from the file is rewritten. If
    that read fails, close attempts the fallback; without a fallback, it
    syncs without rewriting and leaves `state_unconfirmed` true. It then
    attempts to read the state and close the descriptor (releasing the
    lock), even if an earlier step fails. Errors propagate (a later
    error replaces an earlier one, retained as its exception context).
    Subsequent calls do not retry the cleanup.

    `closed` means the object is no longer usable (`set()`, `unset()`,
    `bool(flag)` and `fileno()` raise `RuntimeError`); `closed_cleanly`
    additionally indicates that the sync, state read and descriptor
    close all succeeded, and no earlier failed operation was recorded.

    This class supports the [context manager protocol]; `__enter__()`
    returns the instance; `__exit__()` (called when leaving a `with`
    block) calls `close()`.

    `get_close_info()` returns a `FilesystemExclusiveFlag.CloseInfo`
    record (a copy you can safely mutate if necessary), containing:
    `closing_initiated` (bool), `state_when_closing` (bool, or `None`
    if the state has not been read successfully), `fd_synced` (bool,
    indicating whether the close-time `fsync()` succeeded) and
    `fd_closed` (bool).

    All status properties, `name` and `get_close_info()` remain accessible
    after close.

    [`flock`]: https://man7.org/linux/man-pages/man2/flock.2.html
    [context manager protocol]: https://docs.python.org/3/glossary.html#term-context-management-protocol
    """

    class InvalidContentError(RuntimeError):
        """Raised when invalid content of a flag file is read."""

    @dataclasses.dataclass
    class CloseInfo:
        closing_initiated: bool = False
        state_when_closing: bool | None = None
        fd_synced: bool = False
        fd_closed: bool = False

    def __init__(
        self,
        flag_file_path: AnyPath,
        creation_permission_mode: int = 0o600,
        *,
        sync_every_change: bool = True,
        initial_presync_callback: Callable[[], Any] | None = None,
        state_on_creation: bool = False,
        fallback_state: bool | None = None,
    ):
        if not isinstance(state_on_creation, bool):
            raise TypeError('state_on_creation must be True or False')
        if fallback_state is not None and not isinstance(fallback_state, bool):
            raise TypeError('fallback_state must be True, False or None')

        path = as_path(flag_file_path)
        fd = fd_finalizer = None
        try:
            fd, just_created = self._create_or_open_existing_file(
                path, creation_permission_mode,
            )

            self._name = str(path)
            self._sync_every_change = sync_every_change
            self._fallback_state = fallback_state
            self._fd = fd
            self._status = self._Status()
            self._close_info = self.CloseInfo()

            self._flock_non_blocking()  # (will be auto-unlocked on close)

            if just_created:
                initial_byte = b'1' if state_on_creation else b'0'
            else:
                initial_byte = self._read_byte(fd)
                if initial_byte not in (b'0', b'1'):
                    raise self.InvalidContentError(
                        f'{self!a}: invalid flag-file content '
                        f'({initial_byte=!a})'
                    )
            try:
                if just_created:
                    self._write_byte(fd, initial_byte)
                self._last_requested = (initial_byte == b'1')
                if initial_presync_callback is not None:
                    initial_presync_callback()
                os.fsync(fd)
                fsync_dir(path.parent)
            except OSError:
                self._handle_operation_failure(
                    fd, self._status, fallback_state, self._write_byte,
                )
                raise

            fd_sync_and_close = self._make_fd_syncing_and_closing_func()
            fd_finalizer = weakref.finalize(self, fd_sync_and_close)
            self._fd_finalizer = fd_finalizer
        except:
            if fd_finalizer is not None:
                fd_finalizer()
            elif fd is not None:
                os.close(fd)
            raise

    #
    # Public instance-level interface

    @property
    def name(self) -> str:
        return self._name

    @property
    def last_requested(self) -> bool:
        return self._last_requested

    @property
    def state_unconfirmed(self) -> bool:
        return self._status.state_unconfirmed

    @property
    def operation_failed(self) -> bool:
        return self._status.operation_failed

    @property
    def closed(self) -> bool:
        return self._fd == -1

    @property
    def closed_cleanly(self) -> bool:
        close_info = self._close_info
        return (
            close_info.closing_initiated
            and self._fd == -1
            and close_info.state_when_closing is not None
            and close_info.fd_synced
            and close_info.fd_closed
            and not self.operation_failed
        )

    def get_close_info(self) -> CloseInfo:
        return copy.copy(self._close_info)

    def close(self) -> None:
        self._close_info.closing_initiated = True
        self._fd = -1
        self._fd_finalizer()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def fileno(self) -> int:
        fd = self._fd
        if fd == -1:
            raise RuntimeError(f'{self!a} already closed')
        return fd

    def __bool__(self) -> bool:
        self._verify_not_closed()
        if self._status.fallback_active:
            fallback_state = self._fallback_state
            assert fallback_state is not None
            return fallback_state
        return self._read_byte(self._fd) == b'1'

    def set(self, *, sync: bool | None = None) -> None:
        self._update_state(True, sync)

    def unset(self, *, sync: bool | None = None) -> None:
        self._update_state(False, sync)

    __repr__ = attr_repr('name')

    #
    # Non-public helpers

    @dataclasses.dataclass
    class _Status:
        state_unconfirmed: bool = False
        operation_failed: bool = False
        fallback_active: bool = False

    _verify_not_closed = fileno

    @staticmethod
    def _create_or_open_existing_file(
        path: Path,
        creation_permission_mode: int,
    ) -> tuple[int, bool]:
        while True:
            try:
                # Atomically create the file; success means it was absent.
                fd = os.open(
                    path,
                    os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_CLOEXEC,
                    creation_permission_mode,
                )
                return fd, True
            except FileExistsError:
                try:
                    # Open the existing file without creating its target.
                    fd = os.open(path, os.O_RDWR | os.O_CLOEXEC)
                    return fd, False
                except FileNotFoundError as exc:
                    try:
                        os.lstat(path)
                    except FileNotFoundError:
                        # The path disappeared between the two `open()`
                        # calls => let's try to create the file again...
                        continue
                    raise RuntimeError(
                        f'{str(path)!a}: path points to a dangling symlink'
                    ) from exc

    def _flock_non_blocking(self) -> None:
        try:
            fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(
                f'{self!a}: file already `flock`-ed'
            ) from exc

    def _make_fd_syncing_and_closing_func(self) -> Callable[[], None]:
        fd = self._fd
        close_info = self._close_info
        status = self._status
        fallback_state = self._fallback_state

        read_byte = self._read_byte
        write_byte = self._write_byte
        handle_failure = self._handle_operation_failure
        os_fsync = os.fsync
        os_close = os.close

        if (type(read_byte) is not types.FunctionType
              or type(write_byte) is not types.FunctionType
              or type(handle_failure) is not types.FunctionType):
            raise TypeError(
                'flag I/O helpers need to be implemented as staticmethods'
            )

        def _fd_sync_and_close() -> None:
            try:
                try:
                    byte = None
                    if status.state_unconfirmed:
                        if status.fallback_active:
                            byte = b'1' if fallback_state else b'0'
                        else:
                            try:
                                byte = read_byte(fd)
                            except OSError:
                                status.operation_failed = True
                                if fallback_state is not None:
                                    handle_failure(fd, status, fallback_state, write_byte)
                                else:
                                    try:
                                        os_fsync(fd)
                                    except OSError:
                                        handle_failure(fd, status, fallback_state, write_byte)
                                        raise
                                    close_info.fd_synced = True
                                raise
                    try:
                        if status.state_unconfirmed:
                            assert byte is not None
                            write_byte(fd, byte)
                        os_fsync(fd)
                    except OSError:
                        handle_failure(fd, status, fallback_state, write_byte)
                        raise
                    status.state_unconfirmed = False
                    status.fallback_active = False
                    close_info.fd_synced = True
                finally:
                    close_info.state_when_closing = (read_byte(fd) == b'1')
            finally:
                os_close(fd)
                close_info.fd_closed = True

        return _fd_sync_and_close

    def _update_state(self, state: bool, sync: bool | None) -> None:
        if sync is not None and not isinstance(sync, bool):
            raise TypeError('sync must be True, False or None')
        self._verify_not_closed()

        self._last_requested = state
        byte = b'1' if state else b'0'
        try:
            current_byte = self._read_byte(self._fd)
            changed = current_byte != byte
            do_sync = sync if sync is not None else (
                self._sync_every_change and (changed or self._status.state_unconfirmed)
            )
            if changed or (do_sync and self._status.state_unconfirmed):
                self._status.state_unconfirmed = True
                self._write_byte(self._fd, byte)
            if do_sync:
                os.fdatasync(self._fd)
                self._status.state_unconfirmed = False
                self._status.fallback_active = False
        except OSError:
            self._handle_operation_failure(
                self._fd, self._status, self._fallback_state, self._write_byte,
            )
            raise

    @staticmethod
    def _handle_operation_failure(
        fd: int,
        status: _Status,
        fallback_state: bool | None,
        write_byte: Callable[[int, bytes], None],
    ) -> None:
        status.operation_failed = True
        status.state_unconfirmed = True
        if fallback_state is not None:
            status.fallback_active = True
            write_byte(fd, b'1' if fallback_state else b'0')
            os.fdatasync(fd)
            status.state_unconfirmed = False
            status.fallback_active = False

    @staticmethod
    def _read_byte(fd) -> bytes:
        # (Single-byte `pread` is atomic on Linux.)
        return os.pread(fd, 1, 0)

    @staticmethod
    def _write_byte(fd, byte: bytes) -> None:
        written_size = os.pwrite(fd, byte, 0)
        if written_size != 1:
            raise OSError(
                errno.EIO, f'os.pwrite returned {written_size!a} unexpectedly'
            )


@final
class FilesystemPathMapping(
    PosixPath,
    Mapping[AnyPath, Union[PosixPath, 'FilesystemPathMapping']],
):

    """
    TODO: doc, tests...
    """

    class FilesystemPathKeyError(KeyError, FileNotFoundError):

        """
        A `KeyError` subclass, being also a `FileNotFoundError` subclass,
        raised by `FilesystemPathMapping`'s `__getitem__()`, `__delitem__()`
        and `pop()` to indicate that the file or directory referred to by
        the specified key is missing.
        """

        def __str__(self):
            if len(self.args) == 1 and isinstance(self.args[0], PurePath):
                return repr(str(self.args[0]))
            return super().__str__()

    # * Public constructor:

    def __new__(
        cls,
        path: AnyPath | Literal['temp'] = 'temp',
        *,
        create: bool | Literal['auto'] = 'auto',
        create_mode: int = 0o700,
        populate_with: _Subtree = (),
    ) -> FilesystemPathMapping:
        inst = (
            cls.__new_with_temp_path() if path == 'temp'
            else cls.__new_with_specified_path(path, create, create_mode))
        inst.update(populate_with)
        assert inst.is_dir() and inst.is_absolute()
        return inst

    def as_posix_path(self) -> PosixPath:
        return PosixPath(str(self))

    # * Context manager interface
    #   (just to clean temporary dir if `path` was "temp"):

    def __enter__(self) -> FilesystemPathMapping:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.__tmp_finalizer is not None:
            self.__tmp_finalizer()

    # * `MutableMapping`-like interface
    #   (note that some `Mapping`'s mixin methods are inherited):

    def __len__(self) -> int:
        return sum(1 for _ in self)

    def __iter__(self) -> Iterator[PosixPath]:
        return self.__as_posix_path(self).iterdir()

    def __getitem__(self, subpath: AnyPath, /) -> PosixPath | FilesystemPathMapping:
        subpath = self.__normalize_subpath(subpath)
        if subpath.is_dir():
            return self.__class__(path=subpath, create=False)
        if subpath.exists():
            return subpath
        raise self.FilesystemPathKeyError(subpath)

    def __setitem__(
        self,
        subpath: AnyPath,
        value: _SubtreeOrFileContent,
        /,
    ) -> None:
        subpath = self.__normalize_subpath(subpath)
        subpath.parent.mkdir(parents=True, exist_ok=True)
        # Note: we do *not* allow to remove or overwrite *anything* just
        # by performing the `__setitem__()` operation (or `update()`, or
        # a similar one...). That could be too risky. First, make use of
        # `__delitem__()` (or `clear()`, or `pop()`, or `popitem()`), as
        # necessary.
        if isinstance(value, str):
            with subpath.open(mode='xt', encoding='utf-8') as f:
                f.write(value)
        elif isinstance(value, (bytes, bytearray, memoryview)):
            with subpath.open(mode='xb') as f:
                f.write(memoryview(value))
        else:
            self.__class__(path=subpath, create=True, populate_with=value)

    def __delitem__(self, subpath: AnyPath, /) -> None:
        subpath = self.__normalize_subpath(subpath)
        # Note: we do *not* allow to remove an *entire subtree* by
        # performing any mapping (`dict`-like) operation. That would
        # be definitely too risky.
        if subpath.is_dir() and not subpath.is_symlink():
            # (Note: a directory can be removed only if it is empty!)
            subpath.rmdir()
        else:
            try:
                subpath.unlink()
            except FileNotFoundError as exc:
                raise self.FilesystemPathKeyError(subpath) from exc

    def setdefault(
        self,
        subpath: AnyPath,
        default: _SubtreeOrFileContent,
        /,
    ) -> PosixPath | FilesystemPathMapping:
        try:
            return self[subpath]
        except KeyError:
            self[subpath] = default
        # Note the difference between `__setitem__()`'s input value type
        # and `__getitem__()`'s output value type (see their definitions
        # above...).
        return self[subpath]

    def update(
        self,
        populate_with: _Subtree = (),
        /,
        **kwargs: _SubtreeOrFileContent,
    ) -> None:
        MutableMapping.update(self, populate_with, **kwargs)  # type: ignore[arg-type]

    pop = MutableMapping.pop
    popitem = MutableMapping.popitem
    clear = MutableMapping.clear

    # * Pickle support
    #   (note: during unpickling, no files or directories are created,
    #   and at least the instance's own directory must already exist!)

    def __reduce__(self) -> tuple:
        return (
            self.__new_from_segments_of_existing_path,
            *super().__reduce__()[1:],
        )

    # * Private helpers:

    __tmp_dir: tempfile.TemporaryDirectory | None
    __tmp_finalizer: Callable[[], Any] | None

    @classmethod
    def __new_from_segments_of_existing_path(
        cls,
        *path_segments: str | os.PathLike[str],
    ) -> FilesystemPathMapping:
        return cls.__new_with_specified_path(
            PosixPath(*path_segments),
            create=False,
        )

    @classmethod
    def __new_with_specified_path(
        cls,
        path: AnyPath,
        create: bool | Literal['auto'],
        create_mode: int = 0o700,
    ) -> FilesystemPathMapping:
        path = cls.__as_posix_path(path)
        if not path.is_absolute():
            raise ValueError(f'path {str(path)!a} is not absolute')
        if create:
            path.mkdir(mode=create_mode, parents=True, exist_ok=(create == 'auto'))
        if not path.exists():
            raise FileNotFoundError(f'directory {str(path)!a} does not exist')
        if not path.is_dir():
            raise NotADirectoryError(f'{str(path)!a} is not a directory')
        inst = super().__new__(cls, str(path))
        inst.__tmp_dir = None
        inst.__tmp_finalizer = None
        return inst

    @classmethod
    def __new_with_temp_path(cls) -> FilesystemPathMapping:
        tmp_dir = tempfile.TemporaryDirectory(prefix=f'n6-{cls.__name__}-')
        try:
            inst = super().__new__(cls, tmp_dir.name)
            inst.__tmp_dir = tmp_dir
            inst.__tmp_finalizer = weakref.finalize(inst, tmp_dir.cleanup)
        except:  # noqa
            tmp_dir.cleanup()
            raise
        return inst

    def __normalize_subpath(self, subpath: AnyPath) -> PosixPath:
        subpath = self.__as_posix_path(subpath)
        if subpath.is_absolute():
            subpath = subpath.relative_to(self.__as_posix_path(self))
        return self.__as_posix_path(self) / subpath

    @staticmethod
    def __as_posix_path(path: AnyPath) -> PosixPath:
        # Note: in a way, this method definition is redundant, as it is
        # equivalent (on Linux, at runtime) to the `as_path()` function
        # defined below. But, just for type consistency, let us use --
        # throughout the definition of this class -- this method (rather
        # than that function).
        return PosixPath(os.fsdecode(path))

MutableMapping.register(FilesystemPathMapping)


def as_path(path: AnyPath) -> Path:
    """
    Convert an object representing a filesystem path to an instance of
    `pathlib.Path`.

    Args:
        `path`:
            An object representing a filesystem path: a `str` or `bytes`
            object, or any *path-like* object (e.g., a `pathlib.Path`).
            By *path-like* object we mean an object whose class provides
            an implementation of `__fspath__()` (which should return a
            `str` or `bytes` object; see the docs of `os.PathLike`...).

    Returns:
        A `pathlib.Path` instance derived from the given `path`.

    >>> p1 = as_path('/some/thing')
    >>> p2 = as_path(b'/some/thing/')
    >>> import pathlib
    >>> p3 = as_path(pathlib.PurePath('/some/thing/'))
    >>> p4 = as_path(pathlib.Path('/some/thing'))
    >>> class MyPathLike:
    ...     def __init__(self, fspath):
    ...         self._fspath = fspath
    ...     def __fspath__(self):
    ...         return self._fspath
    ...
    >>> p5 = as_path(MyPathLike('/some/thing///'))
    >>> p6 = as_path(MyPathLike(b'///some/thing'))
    >>> isinstance(p1, pathlib.Path) and p1 == pathlib.Path('/some/thing')
    True
    >>> isinstance(p2, pathlib.Path) and p2 == pathlib.Path('/some/thing')
    True
    >>> isinstance(p3, pathlib.Path) and p3 == pathlib.Path('/some/thing')
    True
    >>> isinstance(p4, pathlib.Path) and p4 == pathlib.Path('/some/thing')
    True
    >>> isinstance(p5, pathlib.Path) and p5 == pathlib.Path('/some/thing')
    True
    >>> isinstance(p6, pathlib.Path) and p6 == pathlib.Path('/some/thing')
    True
    """
    return Path(os.fsdecode(path))


def as_path_str(path: AnyPath) -> str:
    """
    Convert an object representing a filesystem path to a string. During
    the conversion, the `pathlib.Path`'s default normalization is applied
    (in particular: redundant slashes are removed; a leading `./` segment
    is removed; if the given path is empty, `.` replaces it).

    Args:
        `path`:
            An object representing a filesystem path: a `str` or `bytes`
            object, or any *path-like* object (e.g., a `pathlib.Path`).
            By *path-like* object we mean an object whose class provides
            an implementation of `__fspath__()` (which should return a
            `str` or `bytes` object; see the docs of `os.PathLike`...).

    Returns:
        A `str` instance derived from the given `path`.

    >>> s1 = as_path_str('/some/thing')
    >>> s2 = as_path_str(b'/some/thing/')
    >>> import pathlib
    >>> s3 = as_path_str(pathlib.PurePath('/some/thing/'))
    >>> s4 = as_path_str(pathlib.Path('/some/thing'))
    >>> class MyPathLike:
    ...     def __init__(self, fspath):
    ...         self._fspath = fspath
    ...     def __fspath__(self):
    ...         return self._fspath
    ...
    >>> s5 = as_path_str(MyPathLike('/some/thing///'))
    >>> s6 = as_path_str(MyPathLike(b'///some/thing'))
    >>> isinstance(s1, str) and s1 == '/some/thing'
    True
    >>> isinstance(s2, str) and s2 == '/some/thing'
    True
    >>> isinstance(s3, str) and s3 == '/some/thing'
    True
    >>> isinstance(s4, str) and s4 == '/some/thing'
    True
    >>> isinstance(s5, str) and s5 == '/some/thing'
    True
    >>> isinstance(s6, str) and s6 == '/some/thing'
    True
    >>> as_path_str('///some////thing')
    '/some/thing'
    >>> as_path_str('//some////thing')  # (note this!)
    '//some/thing'
    >>> as_path_str('/some////thing')
    '/some/thing'
    >>> as_path_str('./another/thing')
    'another/thing'
    >>> as_path_str('.//another///thing////')
    'another/thing'
    >>> as_path_str('////')
    '/'
    >>> as_path_str('///')
    '/'
    >>> as_path_str('//')  # (note this!)
    '//'
    >>> as_path_str('/')
    '/'
    >>> as_path_str('.////')
    '.'
    >>> as_path_str('')  # (note this!)
    '.'
    """
    return str(Path(os.fsdecode(path)))


def flush_and_fsync_file(file: IO) -> None:
    """
    Flush the given file object, then perform `fsync` on that file.

    Note: `fsync` is *not* needed to make any recent writes to the file
    immediately visible. It increases, however, the likelihood that they
    will remain permanent in the event of a system crash, sudden reboot,
    etc.
    """
    file.flush()
    os.fsync(file.fileno())


def fsync_dir(dir_path: AnyPath) -> None:
    """
    Perform `fsync` on the specified directory.

    Note: this operation applies just to the directory entries referring
    to the files the directory contains, *not* to those files' contents.
    Also, the operation is *not* needed to make any recent additions or
    removals to/from the directory immediately visible. It increases,
    however, the likelihood that such additions/removals will remain
    permanent in the event of a system crash, sudden reboot, etc.
    """
    fd = os.open(as_path_str(dir_path), os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def read_chunks(
    file: int | IO[EitherStrOrBytesT] | io.IOBase,
    /,
    offset: int,
    size: int,
) -> tuple[list[bytes], int]:
    """
    Read `size` bytes from `file`, starting at byte offset `offset`.

    Return a pair containing a list of non-empty `bytes` chunks and the
    total number of bytes read. Reading stops when `size` bytes have
    been read or EOF is reached; in the latter case, fewer bytes may
    be returned. The exact number of chunks and their boundaries are
    not guaranteed.

    `file` must be either an integer file descriptor or a file-like
    object whose `fileno()` method returns a file descriptor. The
    descriptor must support positional reads (so, for example, it can
    refer to a regular file, but not to a pipe or socket). Reads do not
    make use of the descriptor's current position, and do not change
    that position. They bypass Python-level buffering; you need to flush
    any pending buffered writes first if they must be visible to the
    read.

    `offset` and `size` must be non-negative; otherwise, `ValueError`
    is raised. A zero `size` returns an empty list and a count of zero,
    without reading anything (although `fileno()` is still called on
    `file`, if it is a file-like object).

    Errors (in particular, from `fileno()` or `os.pread()`) propagate.
    """
    if offset < 0 or size < 0:
        raise ValueError(
            f'negative offset/size not allowed '
            f'(got: {offset=!a}, {size=!a})'
        )
    fd = file if isinstance(file, int) else file.fileno()
    pos = offset
    chunks = []

    bytes_remaining = size
    while bytes_remaining > 0:
        chunk = os.pread(fd, bytes_remaining, pos)
        if not chunk:
            break
        chunks.append(chunk)
        chunk_size = len(chunk)
        bytes_remaining -= chunk_size
        pos += chunk_size

    read_size = pos - offset
    return chunks, read_size


def write_chunks(
    file: int | IO[EitherStrOrBytesT] | io.IOBase,
    /,
    offset: int,
    chunks: Iterable[Buffer],
    *,
    use_uncopied_mutable: bool = False,
) -> int:
    """
    Write `chunks` to `file`, starting at byte offset `offset`.

    Return the total number of bytes written. Chunks must be objects
    supporting the [buffer protocol] (`bytes` and `bytearray` are
    examples of types that support it). They are written in order;
    empty chunks have no effect. The `chunks` iterable is consumed
    before anything is written; each chunk is converted to a contiguous
    byte view using `as_byte_view()` (if any conversion error occurs,
    nothing is written). Note that, during the conversion, any mutable
    data is copied -- unless `use_uncopied_mutable` is true, in which
    case changes to the underlying data during the write may affect the
    bytes written (see `as_byte_view()` for the exact copying rules).
    The byte views created by the function are released after writing
    finishes (whether normally or as a result of an error).

    `file` must be either an integer file descriptor or a file-like
    object whose `fileno()` method returns a file descriptor. The
    descriptor must support positional writes (so, for example, it can
    refer to a regular file, but not to a pipe or socket). The write
    operation does not use or change the descriptor's current position;
    it bypasses Python-level buffering. Note: if any buffered writes are
    pending, you may need to flush them before calling `write_chunks()`;
    otherwise, they may overwrite the data written by this function.

    *Warning*: on Linux, if the file descriptor has `O_APPEND` set
    (e.g., the file was opened in a mode such as `a` or `a+`), writes
    are appended to the file regardless of the specified `offset` --
    which is not what this function is intended to do. Note that the
    function does not check for that flag, so it is the caller's
    responsibility to ensure the flag is *not* set (at least for the
    duration of the call).

    `offset` must be non-negative, otherwise, `ValueError` is raised.

    Errors (in particular, from converting chunks, `fileno()` or
    `os.pwritev()`) propagate. Note that if an error occurs after
    some bytes have already been written, nothing is rolled back.

    [buffer protocol]: https://docs.python.org/3/c-api/buffer.html#bufferobjects
    """
    if offset < 0:
        raise ValueError(f'negative offset not allowed (got: {offset=!a})')
    fd = file if isinstance(file, int) else file.fileno()
    byte_views = []
    try:
        for chunk in chunks:
            byte_views.append(as_byte_view(
                chunk,
                use_uncopied_mutable=use_uncopied_mutable,
            ))
        return write_byte_views(fd, offset, byte_views)
    finally:
        for view in byte_views:
            view.release()


def write_byte_views(
    file: int | IO[EitherStrOrBytesT] | io.IOBase,
    /,
    offset: int,
    byte_views: Iterable[memoryview],
) -> int:
    """
    Write `byte_views` to `file`, starting at byte offset `offset`.

    Return the total number of bytes written. Views are written in order;
    empty views are ignored. The `byte_views` iterable is consumed before
    anything is written.

    *Warning*: this is a low-level tool. It assumes, without checking,
    that every item of the `byte_views` iterable is a live `memoryview`
    that is one-dimensional, contiguous and has one-byte elements (as if
    it was returned by `as_byte_view()`). Violating these assumptions
    may cause an error or misbehavior. Use `write_chunks()` to write
    data from arbitrary buffer objects.

    No data is copied. Changes to the underlying data during the write
    may affect the bytes written. The caller retains ownership of the
    supplied views.

    `file` must be either an integer file descriptor or a file-like
    object whose `fileno()` method returns a file descriptor. The
    descriptor must support positional writes (so, for example, it can
    refer to a regular file, but not to a pipe or socket). The write
    operation does not use or change the descriptor's current position;
    it bypasses Python-level buffering. Note: if any buffered writes are
    pending, you may need to flush them before calling `write_byte_views()`;
    otherwise, they may overwrite the data written by this function.

    *Warning*: on Linux, if the file descriptor has `O_APPEND` set
    (e.g., the file was opened in a mode such as `a` or `a+`), writes
    are appended to the file regardless of the specified `offset` --
    which is not what this function is intended to do. Note that the
    function does not check for that flag, so it is the caller's
    responsibility to ensure the flag is *not* set (at least for the
    duration of the call).

    `offset` must be non-negative, otherwise, `ValueError` is raised.

    Errors (in particular, from `fileno()` or `os.pwritev()`) propagate.
    Note that if an error occurs after some bytes have already been
    written, nothing is rolled back.
    """
    if offset < 0:
        raise ValueError(f'negative offset not allowed (got: {offset=!a})')

    def delayed_by_1_subview_releaser() -> Generator[None, memoryview, None]:
        to_release_soon = to_release_later = None
        try:
            try:
                to_release_later = yield
                while True:
                    to_release_soon = to_release_later
                    to_release_later = yield
                    to_release_soon.release()
            finally:
                if to_release_soon is not None:
                    to_release_soon.release()
        finally:
            if to_release_later is not None:
                to_release_later.release()

    delayed_releaser = delayed_by_1_subview_releaser()
    next(delayed_releaser)  # (advance to first yield)

    fd = file if isinstance(file, int) else file.fileno()
    byte_views = list(filter(None, byte_views))
    pos = offset

    with contextlib.closing(delayed_releaser):
        i = 0
        while i < len(byte_views):
            batch = byte_views[i : i + SYSTEM_IOV_MAX]
            written = os.pwritev(fd, batch, pos)
            if written == 0:
                raise AssertionError('os.pwritev wrote 0 bytes unexpectedly')
            assert written > 0
            pos += written

            remaining = written
            for i, view in enumerate(batch, start=i):
                assert byte_views[i] is view
                if remaining < view.nbytes:
                    subview = view[remaining:]
                    delayed_releaser.send(subview)
                    byte_views[i] = subview
                    break
                remaining -= view.nbytes
            else:
                i += 1
                if remaining != 0:
                    raise AssertionError(f'{remaining=!a} (should be 0)')

    written_size = pos - offset
    return written_size


def as_byte_view(
    data: Buffer,
    /, *,
    use_uncopied_mutable: bool = False,
) -> memoryview:
    """
    Get a one-dimensional, contiguous, `B`-format `memoryview` for `data`.

    `data` must support the [buffer protocol] (`bytes` and `bytearray`
    are examples of types that support it).

    The resultant view is created in an efficient *zero-copy* way *only*
    if:

    * data is [C-contiguous], *and*
    * either it is backed by an instance of `bytes` (the exact type, not
      a `bytes` subclass) or the `use_uncopied_mutable` argument is true
      (in the latter case, any changes to mutable storage will be visible
      through the view!).

    In any other cases, including also non-C-contiguous inputs, data is
    copied. The copy is made by calling `memoryview.tobytes()` with `'C'`
    as the `order` argument.

    The caller is responsible for releasing the returned view. This is
    especially important when dealing with mutable data. The following
    pattern may prove useful:

        with as_byte_view(my_data, use_uncopied_mutable=True) as view:
            ...  # do something with `view`

    [buffer protocol]: https://docs.python.org/3/c-api/buffer.html#bufferobjects
    [C-contiguous]: https://docs.python.org/3/glossary.html#term-contiguous
    """
    view = memoryview(data)
    try:
        if type(data) is bytes:
            return view
        if view.c_contiguous and (
            use_uncopied_mutable
            or type(view.obj) is bytes
        ):
            if view.format == 'B' and view.ndim == 1:
                return view
            with view:
                return view.cast('B')
        with view:
            return memoryview(view.tobytes('C'))
    except:
        view.release()
        raise
