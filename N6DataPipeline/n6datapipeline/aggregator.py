# Copyright (c) 2013-2026 NASK. All rights reserved.

from __future__ import annotations

import contextvars
import datetime as dt
import contextlib
import functools
import gc
import itertools
import json
import operator
import os
import os.path
import pickle
import signal
import sys
import tempfile
import weakref
from bisect import (
    bisect_right,
    insort_right,
)
from collections.abc import (
    Callable,
    Generator,
    Iterator,
    Sequence,
)
from typing import (
    Any,
    Final,
    IO,
    ClassVar,
    TypeVar,
    Union,
    cast,
)

from pika.exceptions import AMQPError
from sortedcontainers import SortedSet
from typing_extensions import Self

from n6datapipeline.base import (
    LegacyQueuedBase,
    n6AMQPCommunicationError,
    n6QueueProcessingException,
)
from n6lib.class_helpers import attr_repr
from n6lib.common_helpers import (
    ascii_str,
    make_exc_ascii_str,
    walk_exception_chain,
)
from n6lib.config import (
    ConfigError,
    ConfigMixin,
    ConfigSection,
)
from n6lib.datetime_helpers import (
    timestamp_from_datetime,
    parse_iso_datetime_to_utc,
)
from n6lib.file_helpers import (
    AnyPath,
    FileAccessor,
    FilesystemExclusiveFlag,
    HardenedBinaryWriter,
    read_chunks,
)
from n6lib.log_helpers import (
    get_logger,
    logging_configured,
)
from n6lib.record_dict import RecordDict


LOGGER = get_logger(__name__)


# time to wait for the next event before suppressed event is generated
AGGREGATE_WAIT = dt.timedelta(hours=12)

# time after which a source is considered inactive (cleanup should be triggered)
SOURCE_INACTIVITY_TIMEOUT = dt.timedelta(hours=24)

# in seconds, tick between checks of inactive sources
INACTIVITY_CHECK_TICK = 3600

# pickle protocol version (used to store the aggregator's state...)
STATE_PICKLE_PROTOCOL = 5

# each payload in the payload storage is prefixed
# with `P` + bytes representation of the group id
PAYLOAD_BYTES_PREFIX = b'P'
PAYLOAD_ID_BYTES_START = len(PAYLOAD_BYTES_PREFIX)
PAYLOAD_ID_BYTES_LENGTH = RecordDict.data_spec.id.max_length // 2
PAYLOAD_ID_BYTES_STOP = PAYLOAD_ID_BYTES_START + PAYLOAD_ID_BYTES_LENGTH
PAYLOAD_ID_BYTES_SLICE = slice(PAYLOAD_ID_BYTES_START, PAYLOAD_ID_BYTES_STOP)


class AggregatorStateIntegrityError(Exception):

    """
    To be raised when it seems that the aggregator state files might be
    corrupted/desynchronized.
    """

    @staticmethod
    @contextlib.contextmanager
    def causing_fatal_exit():
        try:
            yield
        except AggregatorStateIntegrityError as exc:
            error_msg = (
                f'Aggregator state integrity error ({ascii_str(exc)}) '
                f'occurred, concerning the data stored in the aggregator '
                f'data file and/or the payload storage file! Sorry, both '
                f'are slated for deletion, which means that the current '
                f'aggregation is lost, so it will need to be re-built '
                f'by the aggregator from scratch.')
            with contextlib.suppress(Exception):
                LOGGER.critical(error_msg)
            raise SystemExit(error_msg) from exc


class PayloadHandle:

    __slots__ = ('offset', 'size', 'id_bytes')

    # * Interface for `PayloadStorage` only:

    offset: int
    size: int
    id_bytes: bytes

    def are_payload_bytes_valid(self, payload_bytes) -> bool:
        return (
            payload_bytes.startswith(PAYLOAD_BYTES_PREFIX)
            and payload_bytes[PAYLOAD_ID_BYTES_SLICE] == self.id_bytes
            and len(payload_bytes) == self.size
        )

    # * Public interface (mainly for `AggregationGroup`):

    def __init__(self, payload: dict[str, Any]):
        self.id_bytes = bytes.fromhex(payload['id'])
        assert len(self.id_bytes) == PAYLOAD_ID_BYTES_LENGTH
        payload_bytes = self._bytes_from_payload(payload)
        payload_storage = PayloadStorage.get_existing_instance()
        payload_storage.save_payload_bytes(self, payload_bytes)
        assert hasattr(self, 'offset')
        assert hasattr(self, 'size')

    def load(self) -> dict[str, Any]:
        payload_storage = PayloadStorage.get_existing_instance()
        payload_bytes = payload_storage.load_payload_bytes(self)
        return self._payload_from_bytes(payload_bytes)

    # * Pickle hooks:

    def __getstate__(self) -> tuple[int, int, bytes]:
        return self.offset, self.size, self.id_bytes

    def __setstate__(self, state: tuple[int, int, bytes]) -> None:
        self.offset, self.size, self.id_bytes = state

    # * Private helpers:

    def _bytes_from_payload(self, payload: dict[str, Any], *,
                            # (param below: just a micro-optimization hack...)
                            __prefix=PAYLOAD_BYTES_PREFIX,
                            __pickle=functools.partial(
                                pickle.dumps,
                                protocol=STATE_PICKLE_PROTOCOL,
                            )) -> bytes:
        return b'%b%b%b'% (__prefix, self.id_bytes, __pickle(payload))

    def _payload_from_bytes(self, payload_bytes: bytes, *,
                            # (params below: just a micro-optimization hack...)
                            __pickled_datat_start=PAYLOAD_ID_BYTES_STOP,
                            __memoryview=memoryview,
                            __unpickle=pickle.loads) -> dict[str, Any]:
        return __unpickle(__memoryview(payload_bytes)[__pickled_datat_start:])


class PayloadStorage:

    _get_instance: ClassVar[
        Callable[[], Union[Self, None]]
    ] = staticmethod(lambda: None)

    _aggr_data: AggregatorData
    _prev_payload_handle: PayloadHandle | None
    _writer: HardenedBinaryWriter

    # * Public interface:

    def __init__(
        self,
        payload_storage_path: AnyPath,
        aggr_data: AggregatorData,
        *,
        existing: bool,
    ):
        cls = self.__class__
        if cls._get_instance() is not None:
            raise RuntimeError(
                f'active instance of {cls.__qualname__} already exists',
            )

        self._aggr_data = aggr_data
        self._prev_payload_handle = None

        try:
            if existing:
                try:
                    self._writer = HardenedBinaryWriter(
                        payload_storage_path,
                        exist_ok=True,
                        missing_ok=False,
                    )
                except FileNotFoundError as exc:
                    raise AggregatorStateIntegrityError(
                        f'an error occurred while trying to '
                        f'open the existing payload storage '
                        f'in {str(payload_storage_path)}: '
                        f'{make_exc_ascii_str(exc)}'
                    ) from exc
            else:
                self._writer = HardenedBinaryWriter(
                    payload_storage_path,
                    exist_ok=False,
                    missing_ok=True,
                    creation_permission_mode=0o600,
                )
        except HardenedBinaryWriter.IntegrityError as exc:
            raise AggregatorStateIntegrityError(
                f'a payload storage integrity problem '
                f'detected: {make_exc_ascii_str(exc)}'
            ) from exc

        cls._get_instance = weakref.ref(self)

    @classmethod
    def get_existing_instance(cls) -> Self:
        inst = cls._get_instance()
        if inst is None:
            raise RuntimeError(f'no active instance of {cls.__qualname__}')
        return inst

    def save_payload_bytes(self, payload_handle: PayloadHandle, payload_bytes: bytes) -> None:
        # Note: this method is invoked in `PayloadHandle.__init__()`.
        write_offset = self._writer.tell()
        write_size = self._writer.write_raw(payload_bytes)
        if (prev := self._prev_payload_handle) is not None:
            if not (write_offset >= (prev.offset + prev.size) > prev.offset
                    and len(payload_bytes) == write_size):
                raise AggregatorStateIntegrityError(
                    f'payload-storage-related data corruption '
                    f'or desynchronization?! [{prev.offset=}, '
                    f'{prev.size=}, {len(payload_bytes)=}, '
                    f'{write_offset=}, {write_size=}]'
                )
        payload_handle.offset = write_offset
        payload_handle.size = write_size
        self._prev_payload_handle = payload_handle

    def load_payload_bytes(self, payload_handle: PayloadHandle) -> bytes:
        # Note: this method is invoked in `PayloadHandle.load()`.
        self._writer.flush_if_needed_for_reading(
            read_upper_bound=(payload_handle.offset + payload_handle.size),
        )
        chunks, read_size = read_chunks(
            self._writer,
            payload_handle.offset,
            payload_handle.size,
        )
        read_bytes = b''.join(chunks)
        assert len(read_bytes) == read_size
        if not payload_handle.are_payload_bytes_valid(read_bytes):
            raise AggregatorStateIntegrityError(
                f'payload-storage-related data corruption '
                f'or desynchronization?! [{payload_handle.offset=}, '
                f'{payload_handle.size=}, {read_size=}, '
                f'{read_bytes[:PAYLOAD_ID_BYTES_STOP]=}, '
                f'{payload_handle.id_bytes=}]',
            )
        return read_bytes

    def shrink_disk_space(self) -> None:
        # Keep only the payloads still referenced by the aggregator (see
        # `AggregatorData` and `SourceData`...), moving them towards the
        # beginning of the storage file, and truncating its unused tail.
        #
        # Shrinking changes the storage in place and updates the handles
        # in memory, but it does not save them. *Note* that if shrinking
        # is interrupted or fails, some moves may already have completed.
        # If shrinking returns normally or propagates an exception other
        # than `AggregatorStateIntegrityError`, the storage and the
        # in-memory payload handles (being part of the aggregator state)
        # can still be assumed to match (assuming the storage was not
        # modified or corrupted outside the aggregator's machinery).
        #
        # The higher-level state-saving machinery must save the matching
        # state. If it cannot do so safely, it must discard and recreate
        # the entire state (a separate *dirty* flag file should ensure
        # that an interrupted run is handled that way on the next start).
        #
        # `AggregatorStateIntegrityError` means that corruption or
        # desynchronization was detected, the writer reported an
        # integrity problem, or shrink finalization failed in a way that
        # may have left the state inconsistent. Then the higher-level
        # code should not continue using that state; it needs to discard
        # and recreate it, including also the payload storage (with its
        # writer's data file and internal integrity flag).
        #
        # The writer tries to record and persist an integrity problem
        # internally, but writing or syncing that information may fail
        # (so that a later open might succeed even though the storage
        # is corrupted or out of sync with the handles). Therefore, the
        # higher-level code should not rely on that alone -- it needs to
        # use also its own *dirty* flag mechanism and the aforementioned
        # *discard and recreate* procedure.

        with self._ensuring_shrink_procedure_finalization(self._writer) as writer:
            writer.flush(fsync=True)
            self._prev_payload_handle = None

            partial = functools.partial
            are_chunks_valid = self._get_chunks_validity_checking_func()

            writer_fd_path = f"/proc/self/fd/{self._writer.fileno()}"
            with open(writer_fd_path, 'rb') as reader:
                reader_fd = reader.fileno()
                os.posix_fadvise(reader_fd, 0, 0, os.POSIX_FADV_SEQUENTIAL)
                file_old_size = os.stat(reader_fd).st_size

                all_payload_handles = sorted(
                    (
                        aggr_group.payload_handle
                        for sd in self._aggr_data.sources.values()
                        for aggr_group in sd.iter_all_aggregation_groups()
                    ),
                    key=operator.attrgetter('offset'),
                )

                idle = True
                prev_payload_handle = None
                prev_old_offset = -1
                prev_size = 1
                new_offset = 0

                for payload_handle in all_payload_handles:
                    assert payload_handle is not prev_payload_handle

                    old_offset, size = payload_handle.offset, payload_handle.size
                    old_end = old_offset + size
                    prev_old_end = prev_old_offset + prev_size
                    assert old_offset >= new_offset >= 0
                    assert prev_old_end >= 0
                    assert size > 0

                    if not (prev_old_offset < prev_old_end <= old_offset
                            < old_end <= file_old_size):
                        raise AggregatorStateIntegrityError(
                            f'payload-storage-related data corruption '
                            f'or desynchronization?! [{prev_old_offset=}, '
                            f'{prev_size=}, {prev_old_end=}, {old_offset=}, '
                            f'{size=}, {old_end=}, {file_old_size=}]',
                        )

                    if new_offset == old_offset:
                        assert idle
                    else:
                        assert new_offset < old_offset
                        if idle:
                            writer.seek(new_offset)
                            idle = False

                        chunks, read_size = read_chunks(
                            reader_fd,
                            old_offset,
                            size,
                        )
                        if read_size != size or not are_chunks_valid(
                            payload_handle, chunks,
                        ):
                            read_bytes = b''.join(chunks)
                            raise AggregatorStateIntegrityError(
                                f'payload-storage-related data corruption '
                                f'or desynchronization?! [{old_offset=}, '
                                f'expected {size=}, {read_size=}, '
                                f'{read_bytes[:PAYLOAD_ID_BYTES_STOP]=}, '
                                f'{payload_handle.id_bytes=}]',
                            )

                        writer.write_chunks(
                            chunks,
                            flush_callbacks=(
                                partial(setattr, payload_handle, 'offset', new_offset),
                            ),
                            rollback_callbacks=(
                                partial(setattr, payload_handle, 'offset', old_offset),
                            ),
                        )

                    prev_payload_handle = payload_handle
                    prev_old_offset, prev_size = old_offset, size
                    new_offset += size

                if idle:
                    writer.seek(new_offset)

                final_writer_offset = writer.tell()
                if final_writer_offset != new_offset:
                    raise AggregatorStateIntegrityError(
                        f'payload-storage-related data corruption '
                        f'or desynchronization?! [{new_offset=}, '
                        f'{final_writer_offset=}]',
                    )
                self._prev_payload_handle = prev_payload_handle

    def clear(self) -> None:
        self._prev_payload_handle = None
        self._writer.truncate(0, seek_at_end=True, fsync=True)

    def close(self) -> None:
        with self.ensuring_integrity_error_on_writer_corruption():
            try:
                try:
                    self._writer.close()
                finally:
                    cls = self.__class__
                    if cls._get_instance() is self:
                        cls._get_instance = staticmethod(lambda: None)
            finally:
                self._prev_payload_handle = None

    @contextlib.contextmanager
    def ensuring_integrity_error_on_writer_corruption(
        self,
        *,
        only_on_exc: bool = False,
    ) -> Generator[None]:
        return self._ensuring_integrity_error_on_writer_corruption_impl(
            self._writer, only_on_exc,
        )

    # * Private helpers:

    @staticmethod
    def _get_chunks_validity_checking_func() -> (
        Callable[[PayloadHandle, Sequence[bytes]], bool]
    ):
        payload_bytes_prefix = PAYLOAD_BYTES_PREFIX
        payload_id_bytes_start = PAYLOAD_ID_BYTES_START
        payload_id_bytes_stop = PAYLOAD_ID_BYTES_STOP

        chain_from = itertools.chain.from_iterable
        islice = itertools.islice

        def are_chunks_valid(
            payload_handle: PayloadHandle,
            chunks: Sequence[bytes],
        ) -> bool:
            return bool(
                chunks
                and chunks[0].startswith(payload_bytes_prefix)
                and payload_handle.id_bytes == bytes(
                    islice(
                        chain_from(chunks),
                        payload_id_bytes_start,
                        payload_id_bytes_stop,
                    )
                )
            )

        return are_chunks_valid

    @classmethod
    @contextlib.contextmanager
    def _ensuring_shrink_procedure_finalization(
        cls,
        writer: HardenedBinaryWriter,
    ) -> Generator[HardenedBinaryWriter]:
        seen_exc = None
        with contextlib.ExitStack() as ki_blocking_exit_stack:
            try:
                try:
                    try:
                        yield writer
                    except BaseException as exc:
                        seen_exc = exc
                        writer.seek_at_end(fsync=True)
                        raise
                    else:
                        writer.truncate(
                            writer.tell(),
                            seek_at_end=True,
                            fsync=True,
                        )
                    finally:
                        ki_blocking_exit_stack.enter_context(
                            cls._temporarily_blocking_keyboard_interrupt()
                        )
                        ie = cls._get_integrity_error(writer)
                        if ie is not None:
                            seen_exc = ie
                            raise seen_exc
                except AggregatorStateIntegrityError as exc:
                    seen_exc = exc
                    if not writer.integrity_problem:
                        writer.declare_integrity_problem(make_exc_ascii_str(exc))
                    raise
            except BaseException as exc:
                if exc is seen_exc:
                    raise
                try:
                    writer.declare_integrity_problem(
                        make_exc_ascii_str(exc),
                    )
                finally:
                    raise AggregatorStateIntegrityError(
                        f'an exception occurred at an unfortunate moment '
                        f'while finalizing the payload storage shrinking! '
                        f'({make_exc_ascii_str(exc)})'
                    )
            finally:
                del seen_exc  # (break the traceback-related reference cycle, if any))

    @classmethod
    def _ensuring_integrity_error_on_writer_corruption_impl(
        cls,
        writer: HardenedBinaryWriter,
        only_on_exc: bool = False,
    ) -> Generator[None]:
        seen_exc = None
        with contextlib.ExitStack() as ki_blocking_exit_stack:
            try:
                try:
                    yield
                except BaseException as exc:
                    if only_on_exc:
                        ki_blocking_exit_stack.enter_context(
                            cls._temporarily_blocking_keyboard_interrupt()
                        )
                        ie = cls._get_integrity_error(writer)
                        if ie is not None:
                            seen_exc = ie
                            raise seen_exc
                    seen_exc = exc
                    raise
                finally:
                    if not only_on_exc:
                        ki_blocking_exit_stack.enter_context(
                            cls._temporarily_blocking_keyboard_interrupt()
                        )
                        ie = cls._get_integrity_error(writer)
                        if ie is not None:
                            seen_exc = ie
                            raise seen_exc
            except BaseException as exc:
                if exc is seen_exc:
                    raise
                raise AggregatorStateIntegrityError(
                    f'an exception occurred at an unfortunate moment '
                    f'while checking payload storage integrity status! '
                    f'({make_exc_ascii_str(exc)})'
                )
            finally:
                del seen_exc  # (break the traceback-related reference cycle, if any))

    @staticmethod
    @contextlib.contextmanager
    def _temporarily_blocking_keyboard_interrupt() -> Generator[None]:
        orig_sigint_handler = signal.getsignal(signal.SIGINT)
        try:
            orig_sigint_handler = signal.signal(signal.SIGINT, signal.SIG_IGN)
            yield
        finally:
            signal.signal(signal.SIGINT, orig_sigint_handler)

    @staticmethod
    def _get_integrity_error(
        writer: HardenedBinaryWriter,
    ) -> AggregatorStateIntegrityError | None:
        if info := writer.integrity_problem_info:
            return AggregatorStateIntegrityError(
                f"a payload storage integrity problem "
                f"detected! (writer's details: {info})"
            )
        return None

    # * Tests-only helper (*not* part of the public interface):

    @classmethod
    def _make_for_tests(cls, path=None, aggr_data=None) -> Self:
        if path is None:
            tmp_dir = tempfile.TemporaryDirectory(prefix='n6aggregator-ps-test-')
            path = f'{tmp_dir.name}/test.payload-storage'
        else:
            tmp_dir = None

        instance = cls(path, aggr_data, existing=False)  # type: ignore
        if tmp_dir is not None:
            # (keep this `TemporaryDirectory` object alive, preventing
            # it from removing the temporary directory prematurely)
            instance.__tmp_dir = tmp_dir  # type: ignore
        return instance


class AggregationGroup:

    r"""
    `AggregationGroup` is a helper data class.

    Its instances represent particular *aggregation groups* during the
    aggregation process. Huge numbers of `AggregationGroup` instances
    need to be kept in memory; an effort has been made to reduce their
    memory consumption as much as possible (see the implementation...).

    >>> payload_storage = PayloadStorage._make_for_tests()  # (needs to exist)
    >>> payload = {
    ...     'id': 'd41d8cd98f00b204e9800998ecf8427b',
    ...     'time': '2023-03-04 05:06:07',
    ...     'address': [
    ...         {'ip': '10.20.30.40'},
    ...         {'ip': '10.20.123.124', 'cc': 'PL', 'asn': 54321},
    ...     ],
    ...     'name': 'Ala ma kota',
    ...     '_group': 'Ala ma kota_10.20.30.40',
    ... }
    >>> aggr_group = AggregationGroup(payload)

    ***

    These non-public attributes are intended to be used only internally and
    by `_AggregationGroupSortableWrapper`/`_AggregationGroupsCollection`:

    >>> aggr_group._group_key
    'Ala ma kota_10.20.30.40'
    >>> aggr_group._first_ts
    1677906367.0
    >>> aggr_group._until_ts
    1677906367.0
    >>> isinstance(aggr_group._payload_handle, PayloadHandle)
    True

    >>> aggr_group._until_ts = 1677996407.0
    >>> aggr_group._until_ts
    1677996407.0

    ***

    Here we examine a property intended to be used only by the
    `PayloadStorage`'s stuff:

    >>> isinstance(aggr_group.payload_handle, PayloadHandle)
    True

    ***

    And below we demonstrate the operations exposed by the
    `AggregationGroup` instances' public interface:

    >>> aggr_group.first
    datetime.datetime(2023, 3, 4, 5, 6, 7)
    >>> aggr_group.until
    datetime.datetime(2023, 3, 5, 6, 6, 47)
    >>> aggr_group.count
    1
    >>> aggr_group.count += 1
    >>> aggr_group.count
    2
    >>> aggr_group.count = 123
    >>> aggr_group.count
    123
    >>> expected_dict = {
    ...     'id': 'd41d8cd98f00b204e9800998ecf8427b',
    ...     'time': '2023-03-04 05:06:07',
    ...     'address': [
    ...         {'ip': '10.20.30.40'},
    ...         {'ip': '10.20.123.124', 'cc': 'PL', 'asn': 54321},
    ...     ],
    ...     'name': 'Ala ma kota',
    ...     '_group': 'Ala ma kota_10.20.30.40',
    ...     '_first_time':  '2023-03-04 05:06:07',
    ...     'count': 123,
    ...     'until': '2023-03-05 06:06:47',
    ... }
    >>> aggr_group.as_suppressed_event() == expected_dict
    True

    Finally, let's check pickling and unpickling:

    >>> pickled = pickle.dumps(aggr_group)
    >>> aggr_group_unpickled = pickle.loads(pickled)
    >>> aggr_group_unpickled.first
    datetime.datetime(2023, 3, 4, 5, 6, 7)
    >>> aggr_group_unpickled.until
    datetime.datetime(2023, 3, 5, 6, 6, 47)
    >>> aggr_group_unpickled.count
    123
    >>> aggr_group_unpickled.as_suppressed_event() == expected_dict
    True

    ***

    And, before the end of this session, we need to clean up the entire
    storage, so as not to interfere with further testing (if any):

    >>> payload_storage.close()
    """

    __slots__ = (
        '_group_key', '_first_ts', '_until_ts', '_payload_handle', 'count',
    )

    _group_key: str
    _first_ts: float
    _until_ts: float
    _payload_handle: PayloadHandle

    # * Interface for the `PayloadStorage` class:

    @property
    def payload_handle(self) -> PayloadHandle:
        return self._payload_handle

    # * Public interface:

    count: int

    def __init__(self, payload: dict[str, Any]):
        self._group_key = payload['_group']
        # Note: keeping `float` and `bytes` objects, rather that
        # `datetime` and `dict` objects, lets us save a significant
        # amount of memory. Even more is saved thanks to saving the
        # pickled payload in an on-disk storage...
        first_timestamp = self._timestamp_from_iso_formatted_dt(payload['time'])
        self._first_ts = first_timestamp
        self._until_ts = first_timestamp
        self._payload_handle = PayloadHandle(payload)
        self.count = 1  # XXX: see ticket #6243

    @property
    def first(self, *,  # noqa
              # (param below: just a micro-optimization hack...)
              __dt_from_timestamp=dt.datetime.utcfromtimestamp) -> dt.datetime:
        return __dt_from_timestamp(self._first_ts)

    @property
    def until(self, *,  # noqa
              # (param below: just a micro-optimization hack...)
              __dt_from_timestamp=dt.datetime.utcfromtimestamp) -> dt.datetime:
        return __dt_from_timestamp(self._until_ts)

    def as_suppressed_event(self, *,
                            # (param below: just a micro-optimization hack...)
                            __str=dt.datetime.__str__) -> dict[str, Any]:
        result = self._payload_handle.load()
        result['count'] = self.count
        result['until'] = __str(self.until)
        result['_first_time'] = __str(self.first)
        return result

    # * Pickle hooks:

    _StateTuple = tuple[str, float, float, PayloadHandle, int]

    def __getstate__(self) -> _StateTuple:
        return (
            self._group_key,
            self._first_ts,
            self._until_ts,
            self._payload_handle,
            self.count,
        )

    def __setstate__(self, state: _StateTuple) -> None:
        (self._group_key,
         self._first_ts,
         self._until_ts,
         self._payload_handle,
         self.count) = state

    # * Private helpers:

    @staticmethod
    def _timestamp_from_iso_formatted_dt(iso_formatted_dt: str, *,
                                         # (params below: just a micro-optimization hack...)
                                         __timestamp_from_dt=timestamp_from_datetime,
                                         __parse_iso_formatted_dt=parse_iso_datetime_to_utc,
                                         ) -> float:
        return __timestamp_from_dt(__parse_iso_formatted_dt(iso_formatted_dt))


class _AggregationGroupSortableWrapper:

    __slots__ = 'aggr_group'

    def __init__(self, aggr_group: AggregationGroup):
        self.aggr_group: AggregationGroup = aggr_group

    def __repr__(self) -> str:
        return f'{self.__class__.__qualname__}({self.aggr_group})'

    def __eq__(self, other: object, /) -> bool:
        if isinstance(other, (float, int)):
            return self.aggr_group._first_ts == other
        try:
            return self.aggr_group._first_ts == other.aggr_group._first_ts  # type: ignore
        except (AttributeError, TypeError):
            return False

    def __lt__(self, other: float | _AggregationGroupSortableWrapper, /) -> bool:
        if isinstance(other, (float, int)):
            return self.aggr_group._first_ts < other
        return self.aggr_group._first_ts < other.aggr_group._first_ts

    def __le__(self, other: float | _AggregationGroupSortableWrapper, /) -> bool:
        if isinstance(other, (float, int)):
            return self.aggr_group._first_ts <= other
        return self.aggr_group._first_ts <= other.aggr_group._first_ts

    def __gt__(self, other: float | _AggregationGroupSortableWrapper, /) -> bool:
        if isinstance(other, (float, int)):
            return self.aggr_group._first_ts > other
        return self.aggr_group._first_ts > other.aggr_group._first_ts

    def __ge__(self, other: float | _AggregationGroupSortableWrapper, /) -> bool:
        if isinstance(other, (float, int)):
            return self.aggr_group._first_ts >= other
        return self.aggr_group._first_ts >= other.aggr_group._first_ts


class _AggregationGroupsCollection:

    def __init__(self, source: str):
        self._source = source
        self._groups = SortedSet(key=operator.attrgetter('_first_ts'))
        self._index = {}

    def __repr__(self) -> str:
        return (
            f'<{self.__class__.__qualname__} (for source '
            f'{self._source!a}) of length {len(self)}>'
        )

    _source: Final[str]
    _groups: Final[SortedSet]
    _index: Final[dict[str, list[_AggregationGroupSortableWrapper]]]
    # ^ Note regarding the `_index` type: it would be much more convenient
    #   to implement the stuff using `dict[str, SortedSet[AggregationGroup]]`
    #   -- but that would incur non-negligible memory overhead.

    def __len__(self) -> int:
        return len(self._groups)

    def __iter__(self) -> Iterator[AggregationGroup]:
        return iter(self._groups)

    def add_or_update(
        self,
        recv_event: dict[str, Any],
        *,
        aggregation_period: dt.timedelta,
        min_tolerated_creation_time: dt.datetime,
    ) -> bool:
        group_key: str = recv_event['_group']
        recv_event_time: float = (
            AggregationGroup._timestamp_from_iso_formatted_dt(recv_event['time'])
        )
        if self._find_and_update_existing_aggr_group(
            group_key,
            recv_event_time,
            aggr_period=aggregation_period.total_seconds(),
        ):
            LOGGER.debug(
                'Event updates an existing aggregation '
                'group (source: %a, group key: %a)',
                self._source, group_key,
            )
            return False   # Do *not* publish the received event.

        min_creation_time = timestamp_from_datetime(min_tolerated_creation_time)
        if recv_event_time >= min_creation_time:
            # Either no aggregation groups have been found for this key
            # or some have been found, but the received event does not
            # fit any of them; so let's create a new aggregation group.
            self._add_new(group_key, recv_event)
            LOGGER.debug(
                'Event initializes a new aggregation '
                'group (source: %a, group key: %a)',
                self._source, group_key,
            )
            return True   # Publish the received event.

        LOGGER.error(
            'Event out of order, *not* within the time tolerance '
            'range, and fitting none of the current aggregation '
            'groups... Rejecting! (source: %a, group key: %a)',
            self._source, group_key,
        )
        raise n6QueueProcessingException('Event too old')

    @contextlib.contextmanager
    def safely_draining(self) -> Generator[Generator[AggregationGroup]]:
        cmd_stop = object()
        generator = self._draining_generator_impl(cmd_stop)
        with _throwing_and_closing(generator):
            none = next(generator)
            assert none is None
            try:
                yield cast(Generator[AggregationGroup], generator)
            except GeneratorExit:
                # Got a `GeneratorExit` exception from outside (presumably,
                # the end of a batch has been reached *without an error*)
                # => we want to stop the collection-draining generator
                # *with* the removal of the recently yielded aggregation
                # group; and then re-raise the `GeneratorExit` exception.
                try:
                    generator.send(cmd_stop)  # type: ignore
                except StopIteration:
                    pass
                else:
                    raise AssertionError(f'{generator=!a} did not stop')
                raise

    def _find_and_update_existing_aggr_group(
        self,
        group_key: str,
        recv_event_time: float,
        aggr_period: float,
    ) -> bool:
        subindex = self._index.get(group_key)
        if subindex is None:
            return False

        if aggr_group := self._find_matching_aggr_group_in_subindex(
            subindex,
            recv_event_time,
            aggr_period,
        ):
            # The received event fits an existing aggregation group, so
            # just update the latter (*no rollback* is attempted in the
            # case of an exception that could occur at some point during
            # updating, as the harmfulness of a resulting inconsistency
            # would be negligible).
            aggr_group.count += 1
            if aggr_group._until_ts < recv_event_time:
                aggr_group._until_ts = recv_event_time
            return True
        return False

    def _find_matching_aggr_group_in_subindex(
        self,
        subindex: Sequence[_AggregationGroupSortableWrapper],
        recv_event_time: float,
        aggr_period: float,
    ) -> AggregationGroup | None:
        idx = bisect_right(subindex, recv_event_time) - 1
        if idx >= 0:
            wrapper = subindex[idx]
            if recv_event_time < wrapper.aggr_group._first_ts + aggr_period:
                return wrapper.aggr_group
        return None

    def _add_new(self, group_key: str, recv_event: dict[str, Any]) -> None:
        new_aggr_group = AggregationGroup(payload=recv_event)
        wrapper = _AggregationGroupSortableWrapper(new_aggr_group)
        index = self._index
        subindex = index.get(group_key)
        rolled_back = False
        try:
            try:
                self._groups.add(new_aggr_group)
                if subindex is None:
                    index[group_key] = [wrapper]
                else:
                    insort_right(subindex, wrapper)
            except:
                # Roll back the addition of the aggregation group.
                if subindex is None:
                    index.pop(group_key, None)
                else:
                    index[group_key] = [
                        wr for wr in subindex if wr is not wrapper
                    ]
                self._groups.discard(new_aggr_group)
                rolled_back = True
                raise
        except BaseException as exc:
            if rolled_back:
                raise
            raise AggregatorStateIntegrityError(
                f'failed to cleanly roll back the '
                f'addition of an aggregation group '
                f'({make_exc_ascii_str(exc)})'
            ) from exc

    def _draining_generator_impl(
        self,
        cmd_stop: object,
    ) -> Generator[AggregationGroup | None, object | None]:
        groups = self._groups

        cmd = yield None
        while cmd is not cmd_stop:
            try:
                aggr_group = groups[0]
            except IndexError:
                return

            cmd = yield aggr_group
            self._discard(aggr_group)

    def _discard(self, aggr_group: AggregationGroup) -> None:
        group_key = aggr_group._group_key
        index = self._index
        subindex = self._index.get(group_key)
        idx = wrapper = rollback_len = None
        if subindex is not None:
            idx = self._find_wrapper_idx_in_subindex(subindex, aggr_group)
            if idx is not None:
                wrapper = subindex[idx]
                rollback_len = len(subindex)
        rolled_back = False
        try:
            try:
                if idx is not None:
                    del subindex[idx]
                if not subindex:
                    index.pop(group_key, None)
                self._groups.discard(aggr_group)
            except:
                # Roll back the discard of the aggregation group.
                self._groups.add(aggr_group)
                if idx is not None:
                    assert (
                        subindex is not None
                        and wrapper is not None
                        and rollback_len is not None
                    )
                    if len(subindex) < rollback_len:
                        subindex.insert(idx, wrapper)
                        index.setdefault(group_key, subindex)
                    assert index.get(group_key) is subindex
                    assert len(subindex) == rollback_len
                rolled_back = True
                raise
        except BaseException as exc:
            if rolled_back:
                raise
            raise AggregatorStateIntegrityError(
                f'failed to cleanly roll back the '
                f'discard of an aggregation group '
                f'({make_exc_ascii_str(exc)})'
            ) from exc

    def _find_wrapper_idx_in_subindex(
        self,
        subindex: Sequence[_AggregationGroupSortableWrapper],
        aggr_group: AggregationGroup,
    ) -> int | None:
        aggr_group_time = aggr_group._first_ts
        start_idx = bisect_right(subindex, aggr_group_time) - 1
        if start_idx >= 0:
            for idx, wrapper in enumerate(
                itertools.islice(subindex, start_idx, None),
                start=start_idx,
            ):
                if aggr_group is wrapper.aggr_group:
                    return idx
                if aggr_group_time != wrapper.aggr_group._first_ts:
                    break
        return None


class SourceData:

    def __init__(self, source: str):
        # Note: only these instance attributes are to be pickled
        # (unlike those created via `@functools.cached_property`).
        self.source = source
        self._aggregation_groups = _AggregationGroupsCollection(source)
        self._tracked_time = None
        self._last_active = None

    __repr__ = attr_repr('source')

    source: Final[str]
    _aggregation_groups: Final[_AggregationGroupsCollection]
    _tracked_time: dt.datetime | None   # Current *event time* tracked for the source
    _last_active: dt.datetime | None    # *Real-time*-based, for inactivity detection

    @functools.cached_property
    def _aggregation_period(self) -> dt.timedelta:
        # *Event-time*-referring aggregation period.
        config = aggregator_config_cv.get()
        value = config['aggregation_period_per_source'].get(self.source)
        if value is None:
            value = config['aggregation_period']
        return value

    @functools.cached_property
    def _time_tolerance(self) -> dt.timedelta:
        # *Event-time*-referring time tolerance for old events.
        config = aggregator_config_cv.get()
        value = config['time_tolerance_per_source'].get(self.source)
        if value is None:
            value = config['time_tolerance']
        return value

    @functools.cached_property
    def _max_source_held_groups(self) -> int:
        # *Event-time*-referring aggregation period.
        config = aggregator_config_cv.get()
        if value := config['max_source_held_groups']:
            return value
        return sys.maxsize

    def __getstate__(self) -> tuple[
        str,
        _AggregationGroupsCollection,
        dt.datetime | None,
        dt.datetime | None,
    ]:
        return (
            self.source,
            self._aggregation_groups,
            self._tracked_time,
            self._last_active,
        )

    def __setstate__(self, state: tuple[
        str,
        _AggregationGroupsCollection,
        dt.datetime | None,
        dt.datetime | None,
    ]) -> None:
        (self.source,                # type: ignore
         self._aggregation_groups,   # type: ignore
         self._tracked_time,
         self._last_active) = state

    def iter_all_aggregation_groups(self) -> Iterator[AggregationGroup]:
        return iter(self._aggregation_groups)

    def get_inactivity_deadline(self) -> dt.datetime:
        if self._last_active is None:
            return dt.datetime.max  # No relevant activity yet
        return self._last_active + SOURCE_INACTIVITY_TIMEOUT

    def process_event(self, recv_event: dict[str, Any]) -> bool:
        recv_event_time: dt.datetime = parse_iso_datetime_to_utc(recv_event['time'])
        if self._tracked_time is None:
            self._tracked_time = recv_event_time
        assert self._tracked_time is not None
        assert recv_event['source'] == self.source

        new: bool = self._aggregation_groups.add_or_update(
            recv_event,
            aggregation_period=self._aggregation_period,
            min_tolerated_creation_time=(self._tracked_time - self._time_tolerance),
        )
        if self._tracked_time < recv_event_time:
            self._tracked_time = recv_event_time
        return new

    def generate_suppressed_events(self) -> Generator[dict[str, Any] | None]:
        self._last_active = dt.datetime.utcnow()
        if self._tracked_time is None:
            return  # No event received yet

        # Values that remain constant throughout instance's lifetime:
        max_aggr_period = self._aggregation_period + self._time_tolerance
        max_source_held_groups = self._max_source_held_groups

        # *Note*: below, any relevant instance state that could change
        # between the `yield` statements (even if only theoretically) is
        # read afresh when needed, not using local-variable-kept values.
        with self._aggregation_groups.safely_draining() as aggr_groups_drain:
            for aggr_group in aggr_groups_drain:
                if aggr_group.first >= self._tracked_time - max_aggr_period and (
                    len(self._aggregation_groups) <= max_source_held_groups
                ):
                    break
                yield (
                    aggr_group.as_suppressed_event() if aggr_group.count > 1
                    else None
                )

    def generate_suppressed_events_after_inactive(self) -> Generator[dict[str, Any] | None]:
        with self._aggregation_groups.safely_draining() as aggr_groups_drain:
            for aggr_group in aggr_groups_drain:
                yield (
                    aggr_group.as_suppressed_event() if aggr_group.count > 1
                    else None
                )

        self._last_active = dt.datetime.utcnow()
        if not self._aggregation_groups:
            self._tracked_time = None


class AggregatorData:

    def __init__(self):
        # All instance attributes are to be pickled.
        self.sources: dict[str, SourceData] = {}
        self.dispensable_payloads_count = 0
        # (the following dict is used just as a kind of ordered set)
        self.waiting_for_publication: dict[str, None] = {}

    @classmethod
    def unpickle(cls, file: IO[bytes]) -> Self:
        inst = pickle.load(file)
        if not isinstance(inst, cls):
            raise TypeError(
                f'the unpickled object is not an instance of {cls.__qualname__}'
            )
        return inst

    def get_or_create_sourcedata(self, source):
        sd = self.sources.get(source)
        if sd is None:
            sd = self.sources[source] = SourceData(source)
        return sd

    __repr__ = attr_repr('sources')


class AggregatorDataManager:

    def __init__(self, dbpath: AnyPath, events_per_batch: int):
        self.aggr_data: AggregatorData | None = None
        self.aggr_data_fac = FileAccessor(dbpath)
        self.payload_storage: PayloadStorage | None = None
        self.payload_storage_path = (
            self.aggr_data_fac.path.with_suffix('.payload-storage')
        )
        self._events_per_batch = events_per_batch

        dirty = None
        try:
            dirty = self.dirty = FilesystemExclusiveFlag(
                self.aggr_data_fac.path.with_suffix('.dirty-flag'),
                state_on_creation=True,
                fallback_state=True,
            )
            if dirty:
                LOGGER.error(
                    'Found dirty flag set, which means that the aggregator '
                    'state might be corrupted. Because of that, it will be '
                    'completely discarded now!'
                )
                self._discard_entire_state()
                dirty.unset()
            self.restore_state()
        except:
            try:
                if self.payload_storage is not None:
                    self.payload_storage.close()
            finally:
                if dirty is not None:
                    dirty.close()
            raise

    @AggregatorStateIntegrityError.causing_fatal_exit()
    def restore_state(self):
        assert self.aggr_data is None
        assert self.payload_storage is None
        try:
            try:
                with self.aggr_data_fac.binary_reader() as aggr_data_reader:
                    self.aggr_data = AggregatorData.unpickle(aggr_data_reader)
                assert self.aggr_data is not None
                self.payload_storage = PayloadStorage(
                    self.payload_storage_path,
                    self.aggr_data,
                    existing=True,
                )
            except FileNotFoundError as exc:
                LOGGER.warning(
                    'Some of the aggregator state files do '
                    'not exist (%s). Discarding everything '
                    'and initializing a new empty state...',
                    make_exc_ascii_str(exc)
                )
                try:
                    self._discard_entire_state()
                except BaseException as exc:
                    raise AggregatorStateIntegrityError(
                        f'something wrong, could not discard at least '
                        f'some component files of the aggregator state! '
                        f'({make_exc_ascii_str(exc)})'
                    ) from exc

                self.aggr_data = AggregatorData()
                assert self.aggr_data is not None
                self.payload_storage = PayloadStorage(
                    self.payload_storage_path,
                    self.aggr_data,
                    existing=False,
                )
                LOGGER.info(
                    'Prepared a fresh (empty) aggregator state data '
                    '(to be finally stored in %a) and created a new '
                    '(empty) payload storage in %a.',
                    str(self.aggr_data_fac.path),
                    str(self.payload_storage_path),
                )
            except BaseException as exc:
                with contextlib.suppress(Exception):
                    LOGGER.error(
                        'Failed to restore the aggregator state data '
                        'from %a or open the payload storage in %a '
                        '(%s). Depending on the problem, you may need '
                        'to deal with that manually!',
                        str(self.aggr_data_fac.path),
                        str(self.payload_storage_path),
                        make_exc_ascii_str(exc)
                    )
                raise
            else:
                LOGGER.info(
                    'Restored the aggregator state data from '
                    '%a and opened the payload storage in %a.',
                    str(self.aggr_data_fac.path),
                    str(self.payload_storage_path),
                )
        except AggregatorStateIntegrityError:
            self.dirty.set()
            raise
        else:
            assert self.aggr_data is not None
            assert self.payload_storage is not None

    def _discard_entire_state(self):
        self.aggr_data_fac.path.unlink(missing_ok=True)
        HardenedBinaryWriter.discard_everything(self.payload_storage_path)

    @contextlib.contextmanager
    def ensuring_finally_freeing_resources(self):
        assert self.payload_storage is not None
        with contextlib.closing(self.payload_storage):
            try:
                try:
                    yield
                finally:
                    self.aggr_data = None
            finally:
                self.payload_storage = None

    def ensuring_integrity_error_on_payload_storage_corruption(self,
        *,
        only_on_exc: bool = False,
    ):
        return self.payload_storage.ensuring_integrity_error_on_writer_corruption(
            only_on_exc=only_on_exc,
        )

    def store_and_maintain_state(self):
        assert self.aggr_data is not None
        assert self.payload_storage is not None
        self._shrink_payload_storage()
        self.only_store_state()

    @AggregatorStateIntegrityError.causing_fatal_exit()
    def _shrink_payload_storage(self):
        try:
            self.payload_storage.shrink_disk_space()
        except AggregatorStateIntegrityError as exc:
            with contextlib.suppress(Exception):
                LOGGER.error(
                    'Failed to shrink the aggregator payload storage '
                    'in %a (%s), due to a problem that might cause '
                    'data corruption! This means that the entire '
                    'aggregator state will be discarded on next start!',
                    str(self.payload_storage_path),
                    make_exc_ascii_str(exc),
                )
            raise
        except BaseException as exc:
            with contextlib.suppress(Exception):
                LOGGER.warning(
                    'Failed to shrink the aggregator payload storage '
                    'in %a (%s), but the storage consistency is '
                    'retained (nothing really bad happened).',
                    str(self.payload_storage_path),
                    make_exc_ascii_str(exc),
                )
            raise
        else:
            LOGGER.info(
                'Shrank the aggregator payload storage in %a.',
                str(self.payload_storage_path),
            )

    @AggregatorStateIntegrityError.causing_fatal_exit()
    def only_store_state(self):
        assert self.aggr_data is not None
        assert self.payload_storage is not None

        self.payload_storage.close()
        try:
            with self.aggr_data_fac.binary_atomic_writer(do_fsync=True) as aggr_data_writer:
                pickle.dump(self.aggr_data, aggr_data_writer, STATE_PICKLE_PROTOCOL)
        except BaseException as exc:
            with contextlib.suppress(Exception):
                LOGGER.error(
                    'Failed to save the aggregator state data to %a (%s), '
                    'which means that the persisted state can no longer '
                    'be considered consistent; this means that the entire '
                    'aggregator state will be discarded on next start!',
                    str(self.aggr_data_fac.path),
                    make_exc_ascii_str(exc),
                )
            raise
        else:
            LOGGER.info(
                'Saved the aggregator state to %a.',
                str(self.aggr_data_fac.path),
            )

    def process_new_message(self, recv_event):
        """
        Process a message and check it against the database to detect
        a suppressed event -- adding a new entry to the database if
        necessary (new), or updating an existing entry.

        Returns:
            `True`:
                if the first event in the group has been received
                (so it should *not* be suppressed).
            `False`:
                if a subsequent event in the group has been received (so
                it *should* be suppressed + its count should be updated).
        """
        assert self.aggr_data is not None
        source = recv_event['source']
        source_data = self.aggr_data.get_or_create_sourcedata(source)
        result = source_data.process_event(recv_event)
        return result

    def generate_suppressed_events_for_source(self, source):
        assert self.aggr_data is not None
        source_data = self.aggr_data.sources[source]
        unfinished = (
            yield from self._generate_suppressed_for_immediate_publication(
                source_data.generate_suppressed_events()
            )
        )
        if unfinished:
            self.aggr_data.waiting_for_publication[source] = None
        return unfinished

    def generate_suppressed_events_after_timeout(self):
        assert self.aggr_data is not None
        unfinished = (
            yield from self._generate_suppressed_for_immediate_publication(
                self._generate_suppressed_events_from_inactive_sources()
            )
        )
        if unfinished:
            self.aggr_data.waiting_for_publication['ALL-INACTIVE'] = None
        return unfinished

    def generate_suppressed_events_waiting_for_publication(self):
        return (
            yield from self._generate_suppressed_for_immediate_publication(
                self._generate_all_suppressed_waiting_for_publication()
            )
        )

    def _generate_suppressed_for_immediate_publication(
        self, suppressed,
    ) -> Generator[dict[str, Any] | None, None, bool]:
        batching = bool(self._events_per_batch)
        return (
            self._generate_batch_of_suppressed_from(suppressed) if batching
            else self._generate_all_suppressed_from(suppressed)
        )

    def _generate_batch_of_suppressed_from(self, suppressed):
        assert self._events_per_batch
        aggr_data = self.aggr_data
        batch_len = self._events_per_batch
        yielded = 0
        with _throwing_and_closing(suppressed):
            for event in suppressed:
                if event is not None:
                    yield event
                    yielded += 1
                aggr_data.dispensable_payloads_count += 1
                if yielded >= batch_len:
                    return True
        return False

    def _generate_all_suppressed_from(self, suppressed):
        aggr_data = self.aggr_data
        yielded = 0
        with _throwing_and_closing(suppressed):
            for event in suppressed:
                if event is not None:
                    yield event
                    yielded += 1
                aggr_data.dispensable_payloads_count += 1
        return False

    def _generate_all_suppressed_waiting_for_publication(self):
        assert self.aggr_data is not None
        aggr_data_sources = self.aggr_data.sources
        waiting_for_publication = self.aggr_data.waiting_for_publication

        while waiting_for_publication:
            source = next(iter(waiting_for_publication))
            if source == 'ALL-INACTIVE':
                suppressed = self._generate_suppressed_events_from_inactive_sources()
            else:
                suppressed = aggr_data_sources[source].generate_suppressed_events()

            try:
                del waiting_for_publication[source]
                yield from suppressed
            except:
                # Re-add, but at the end of the waiting queue.
                waiting_for_publication[source] = None
                raise

    def _generate_suppressed_events_from_inactive_sources(self):
        """Scans all stored sources and based on real time
         (i.e. source has been inactive for defined time)
        generates suppressed events for inactive sources
        """
        LOGGER.debug('Detecting inactive sources after tick timeout')
        now = dt.datetime.utcnow()
        for source_data in self.aggr_data.sources.values():
            LOGGER.debug('Checking source: %a', source_data)
            if source_data.get_inactivity_deadline() < now:
                LOGGER.debug('Source inactive. Generating suppressed events')
                yield from source_data.generate_suppressed_events_after_inactive()

    def get_dispensable_payloads_count(self) -> int:
        aggr_data = self._get_aggr_data()
        return aggr_data.dispensable_payloads_count

    def reset_dispensable_payloads_count(self) -> None:
        aggr_data = self._get_aggr_data()
        aggr_data.dispensable_payloads_count = 0

    def _get_aggr_data(self) -> AggregatorData:
        aggr_data = self.aggr_data
        if aggr_data is None:
            raise RuntimeError('`aggr_data` not yet restored/initialized')
        return aggr_data


class Aggregator(ConfigMixin, LegacyQueuedBase):

    input_queue = {
        'exchange': 'event',
        'exchange_type': 'topic',
        'queue_name': 'aggregator',
        'accepted_event_types': [
            'hifreq',
        ],
    }
    output_queue = {
        'exchange': 'event',
        'exchange_type': 'topic',
    }

    # Guarantee that `start_publishing()` will be
    # called before any call to `input_callback().
    allow_input_setup_before_output_setup = False

    config_spec = '''
        [aggregator]

        # Path to the aggregator's local database file (the file is
        # created automatically if it does not exist). The path may
        # contain a `~`-based home directory placeholder.
        dbpath

        # Aggregation time window size in seconds. `aggregation_period`
        # specifies the global default; `aggregation_period_per_source`
        # allows to customize the setting for particular sources.
        aggregation_period = 43200 :: int
        aggregation_period_per_source = {} :: py_namespaces_dict

        # Tolerance for *out-of-order* input. Events with `time` values
        # being less than the current *tracked time* (the largest value
        # of `time` seen so far for a particular source) by a number of
        # seconds exceeding this setting *may* (not necessarily will)
        # be rejected. `time_tolerance` specifies the global default;
        # `time_tolerance_per_source` allows to customize the setting
        # for particular sources.
        time_tolerance = 600 :: int
        time_tolerance_per_source = {} :: py_namespaces_dict

        # Larger numbers of suppressed events are published in batches
        # to avoid starving the IO loop and filling output buffers too
        # much; `events_per_batch` specifies the batch size (number of
        # events per batch). To customize the time interval between
        # batches, set `pause_between_batches`. To disable the feature,
        # set `events_per_batch` to 0 (then any pending events restored
        # from a batched run will be published synchronously at the next
        # aggregator startup, just once).
        events_per_batch = 5000 :: int
        pause_between_batches = 0.02 :: float

        # `max_source_held_groups` allows to impose an approximate limit
        # of aggregation groups held in operational memory for a source
        # (it is checked separately for each source); when exceeded for
        # a source, the source's suppressed events are generated even if
        # the aggregation window upper limit (see: `aggregation_period`
        # and `aggregation_period_per_source`...) has not been reached.
        # The value of 0 (which is the default) disables the mechanism.
        max_source_held_groups = 0 :: int

        # `dispensable_payloads_count_triggering_clean_stop` specifies the
        # approximate limit of processed aggregation groups that causes
        # stopping (or restarting within the same Python interpreter if
        # the `run_in_loop` option is true) the aggregator machinery --
        # to shrink the disk space occupied by the payload storage file.
        # To disable the feature, set this option to 0. (*But* then the
        # payload storage size will keep growing indefinitely!)
        dispensable_payloads_count_triggering_clean_stop = 10_000_000 :: int
        run_in_loop = false :: bool
    '''

    def __init__(self, **kwargs):
        config = self.config = self.get_config_section()
        config['dbpath'] = os.path.expanduser(config['dbpath'])
        self._prepare_options_specifying_time_intervals(config)
        self._prepare_other_non_negative_num_options(config)
        aggregator_config_cv.set(config)

        dbpath_dirname = os.path.dirname(config['dbpath'])
        try:
            os.makedirs(dbpath_dirname, 0o700)
        except OSError:
            pass
        super(Aggregator, self).__init__(**kwargs)
        # state dir doesn't exist
        if not os.path.isdir(dbpath_dirname):
            raise Exception(f'stopping the aggregator - the state '
                            f'directory does not exist; its path: '
                            f'{config["dbpath"]!a}')
        # state directory exists, but we have no write access to it
        if not os.access(dbpath_dirname, os.W_OK):
            raise Exception(f'stopping the aggregator - write access '
                            f'to the state directory needed; its path: '
                            f'{config["dbpath"]!a}')

        self.run_in_loop = config['run_in_loop']
        self.timeout_id = None   # id of the 'tick' timeout that executes source cleanup
        self.db = AggregatorDataManager(
            dbpath=config['dbpath'],
            events_per_batch=config['events_per_batch'],
        )
        self._pause_between_batches = config['pause_between_batches']
        self._next_batch_needed = False
        self._next_batch_scheduled = False

    def _prepare_options_specifying_time_intervals(self, config):
        opt = '???'
        try:
            for opt in ('time_tolerance', 'aggregation_period'):
                config[opt] = dt.timedelta(
                    seconds=self._non_negative(config[opt]),
                )
            for opt in ('time_tolerance_per_source', 'aggregation_period_per_source'):
                config[opt] = {
                    source: dt.timedelta(seconds=self._non_negative(interval))
                    for source, interval in config[opt].items()
                }
        except Exception as exc:
            raise ConfigError(
                f'problem with the `{opt}` option, supposed to specify '
                f'a non-negative time interval(s)... ({ascii_str(exc)})'
            ) from exc

    def _prepare_other_non_negative_num_options(self, config):
        opt = '???'
        try:
            for opt in (
                'events_per_batch',
                'pause_between_batches',
                'max_source_held_groups',
                'dispensable_payloads_count_triggering_clean_stop',
            ):
                config[opt] = self._non_negative(config[opt])
        except Exception as exc:
            raise ConfigError(
                f'problem with the `{opt}` option, supposed to specify '
                f'a non-negative number... ({ascii_str(exc)})'
            ) from exc

    @staticmethod
    def _non_negative(i: int):
        if i < 0:
            raise ConfigError(f'{i} is negative')
        return i

    @AggregatorStateIntegrityError.causing_fatal_exit()
    def run(self):
        db = self.db
        with db.dirty as dirty, \
             db.ensuring_finally_freeing_resources():

            dirty.set()
            try:
                with db.ensuring_integrity_error_on_payload_storage_corruption():
                    super().run()
            except BaseException as exc:
                if self._is_integrity_error_or_caused_by_it(exc):
                    raise

                db.only_store_state()
                # Here we can assume our state is consistent and safely stored.
                dirty.unset()

                if self._is_ki_or_amqp_error_or_sys_exit_caused_by_it(exc):
                    try:
                        self.stop()
                    except Exception as e:
                        LOGGER.error(
                            f'Suppressing an exception from {self.stop.__qualname__} (%s). '
                            f'Note that the aggregator state has already been saved anyway.',
                            make_exc_ascii_str(e), exc_info=True)
                else:
                    LOGGER.error(
                        f'Exiting because of an unexpected exception (%s). '
                        f'But relax. The aggregator state has been saved.',
                        make_exc_ascii_str(exc)
                    )
                raise
            else:
                try:
                    db.store_and_maintain_state()
                except BaseException as exc:
                    if self._is_integrity_error_or_caused_by_it(exc):
                        raise

                    db.only_store_state()
                    # Here we can assume our state is consistent and safely stored.
                    dirty.unset()

                    if not self._is_ki_or_amqp_error_or_sys_exit_caused_by_it(exc):
                        LOGGER.error(
                            f'Exiting with an exception (%s). But relax. '
                            f'The aggregator state has been saved.',
                            make_exc_ascii_str(exc)
                        )
                    raise
                else:
                    # Here we can assume our state is consistent and safely stored.
                    dirty.unset()

    @staticmethod
    def _is_integrity_error_or_caused_by_it(exc):
        try:
            return any(
                isinstance(e, AggregatorStateIntegrityError)
                for e in walk_exception_chain(
                    exc, accept_suppressed_context=True,
                )
            )
        finally:
            del exc  # (break the traceback-related reference cycle, if any)

    @staticmethod
    def _is_ki_or_amqp_error_or_sys_exit_caused_by_it(exc):
        try:
            cause_exc_types = (
                KeyboardInterrupt, AMQPError, n6AMQPCommunicationError,
            )
            return (
                isinstance(exc, cause_exc_types)
                or isinstance(exc, SystemExit) and any(
                    isinstance(e, cause_exc_types)
                    for e in walk_exception_chain(
                        exc, accept_suppressed_context=True,
                    )
                )
            )
        finally:
            del exc  # (break the traceback-related reference cycle, if any)

    @AggregatorStateIntegrityError.causing_fatal_exit()
    def input_callback(self, routing_key, body, properties):
        record_dict = RecordDict.from_json(body)
        with self.setting_error_event_info(record_dict):
            recv_event = dict(record_dict)
            if '_group' not in recv_event:
                raise n6QueueProcessingException("Hi-frequency source missing '_group' field.")
            with self.db.ensuring_integrity_error_on_payload_storage_corruption(
                only_on_exc=True,
            ):
                self.process_event(recv_event)

        if self._should_restart():
            self.trigger_inner_stop_trying_gracefully_shutting_input_then_output()
            self.db.reset_dispensable_payloads_count()

    def process_event(self, recv_event):
        """
        Process an incoming event (got from the AMQP input queue(s)),
        performing event aggregation, and publishing the event if that
        is necessary. It may also trigger generation and publication of
        other suppressed events originating from the same *source*...
        """
        do_publish_new_message = self.db.process_new_message(recv_event)
        if do_publish_new_message:
            self.publish_event('event', recv_event.copy())
        self._publish_suppressed_and_schedule_next_batch_if_needed(
            self.db.generate_suppressed_events_for_source(recv_event['source'])
        )

    def start_publishing(self):
        # Ensure that triggering generation and publication of suppressed
        # events will be attempted periodically for all relevant *sources*
        # -- independently of whether and when incoming events appear...
        self._schedule_next_flush_of_inactive_sources()

        # Resume pending events from previous aggregator runs.
        if self.config['events_per_batch']:
            # Just make any pending suppressed events to be published
            # soon (in batches).
            self._schedule_publishing_next_batch_of_suppressed()
        else:
            # Publish any pending suppressed events now, synchronously.
            self._publish_next_batch_of_suppressed_if_any()

    def _schedule_next_flush_of_inactive_sources(self):
        LOGGER.debug('Setting tick timeout')
        self.timeout_id = self._connection.add_timeout(
            INACTIVITY_CHECK_TICK,
            self._flush_inactive_sources,
        )

    @AggregatorStateIntegrityError.causing_fatal_exit()
    def _flush_inactive_sources(self):
        LOGGER.debug('Tick passed')
        self._publish_suppressed_and_schedule_next_batch_if_needed(
            self.db.generate_suppressed_events_after_timeout()
        )
        if self._should_restart():
            self.trigger_inner_stop_trying_gracefully_shutting_input_then_output(
                immediately=True,
            )
            self.db.reset_dispensable_payloads_count()
        else:
            self._schedule_next_flush_of_inactive_sources()
            gc.collect()

    @AggregatorStateIntegrityError.causing_fatal_exit()
    def _publish_next_batch_of_suppressed_if_any(self):
        self._next_batch_scheduled = False
        if self.is_shutting_down():
            return
        if self._should_restart():
            self.trigger_inner_stop_trying_gracefully_shutting_input_then_output(
                immediately=True,
            )
            self.db.reset_dispensable_payloads_count()
            return
        self._publish_suppressed_and_schedule_next_batch_if_needed(
            self.db.generate_suppressed_events_waiting_for_publication(),
            is_continuation=True,
        )

    def _publish_suppressed_and_schedule_next_batch_if_needed(
        self, suppressed, *, is_continuation=False,
    ):
        gen = self._generate_suppressed_and_update_need_for_next_batch(suppressed)
        with _throwing_and_closing(gen):
            for event in gen:
                self.publish_event('suppressed', event)

        if self._should_restart():
            if is_continuation:
                self.trigger_inner_stop_trying_gracefully_shutting_input_then_output(
                    immediately=True,
                )
                self.db.reset_dispensable_payloads_count()
        elif self._next_batch_needed and not self._next_batch_scheduled:
            self._schedule_publishing_next_batch_of_suppressed()
            self._next_batch_needed = False

    def _generate_suppressed_and_update_need_for_next_batch(self, suppressed):
        self._next_batch_needed = (yield from suppressed)

    def _schedule_publishing_next_batch_of_suppressed(self):
        self._connection.add_timeout(
            self._pause_between_batches,
            self._publish_next_batch_of_suppressed_if_any,
        )
        self._next_batch_scheduled = True

    def _should_restart(self):
        count_triggering_restart = self.config['dispensable_payloads_count_triggering_clean_stop']
        return self.db.get_dispensable_payloads_count() >= count_triggering_restart > 0

    def publish_event(self, event_type, event):
        """Publish the given event to the output AMQP exchange."""
        event['type'] = event_type
        event.pop('_group', None)
        source_provider, source_channel = event['source'].split('.')
        rk = f'{event_type}.aggregated.{source_provider}.{source_channel}'
        body = json.dumps(event)
        self.publish_output(routing_key=rk, body=body)


aggregator_config_cv: contextvars.ContextVar[ConfigSection] = (
    contextvars.ContextVar('aggregator_config')
)


_G = TypeVar('_G', bound=Generator[Any, Any, Any])

@contextlib.contextmanager
def _throwing_and_closing(generator: _G) -> Generator[_G]:
    # Minor helper used here and there...
    try:
        yield generator
    except BaseException as exc:
        try:
            yielded_unexpectedly = generator.throw(exc)
        except StopIteration as si:
            if si.value is not None:
                raise RuntimeError(
                    f'{generator=!a} unexpectedly ignored the exception '
                    f'thrown into it ({make_exc_ascii_str(exc)}) and '
                    f'returned {si.value!a}'
                ) from exc
        except:
            raise
        else:
            raise RuntimeError(
                f'{generator=!a} unexpectedly ignored the exception '
                f'thrown into it ({make_exc_ascii_str(exc)}) and '
                f'yielded {yielded_unexpectedly!a}'
            ) from exc
        raise
    finally:
        generator.close()


def main():
    with logging_configured():
        if os.environ.get('n6integration_test'):
            # for debugging only
            import logging
            import sys
            LOGGER.setLevel(logging.DEBUG)
            LOGGER.addHandler(logging.StreamHandler(stream=sys.__stdout__))

        while True:
            a = Aggregator()
            a.run()
            if a.run_in_loop:
                del a
                gc.collect()
            else:
                LOGGER.info('OK, exiting gracefully...')
                break


if __name__ == '__main__':
    main()
