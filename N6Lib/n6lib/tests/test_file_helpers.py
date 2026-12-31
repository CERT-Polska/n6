# Copyright (c) 2026 NASK. All rights reserved.

from __future__ import annotations

import array
import contextlib
import gc
import os
import weakref
from types import SimpleNamespace
from unittest.mock import (
    MagicMock,
    call,
)

import pytest

from n6lib import file_helpers
from n6lib.file_helpers import (
    SYSTEM_IOV_MAX,
    as_byte_view,
    read_chunks,
    write_byte_views,
    write_chunks,
)


class TestReadChunks:

    def test_reads_requested_range_from_file_descriptor_without_changing_position(
        self, tmp_path,
    ):
        path = tmp_path / 'data'
        path.write_bytes(b'abcdefgh')
        with path.open('rb') as file:
            file.seek(6)

            chunks, read_size = read_chunks(file.fileno(), 1, 3)

            assert b''.join(chunks) == b'bcd'
            assert all(chunks)
            assert all(type(ch) is bytes for ch in chunks)
            assert read_size == 3
            assert file.tell() == 6

    def test_reads_requested_range_from_file_object_without_changing_position(
        self, tmp_path,
    ):
        path = tmp_path / 'data'
        path.write_bytes(b'abcdefgh')
        with path.open('rb') as file:
            file.seek(4)

            chunks, read_size = read_chunks(file, 5, 2)

            assert b''.join(chunks) == b'fg'
            assert all(chunks)
            assert all(type(ch) is bytes for ch in chunks)
            assert read_size == 2
            assert file.tell() == 4

    def test_returns_short_read_at_eof(self, tmp_path):
        path = tmp_path / 'data'
        path.write_bytes(b'abcde')
        with path.open('rb') as file:
            file.seek(1)

            chunks, read_size = read_chunks(file.fileno(), 3, 10)

            assert b''.join(chunks) == b'de'
            assert all(chunks)
            assert all(type(ch) is bytes for ch in chunks)
            assert read_size == 2
            assert file.tell() == 1

    @pytest.mark.parametrize(
        ('data', 'offset'),
        [
            (b'', 0),
            (b'', 1),
            (b'abc', 3),
            (b'abc', 5),
        ],
    )
    def test_returns_empty_result_when_reading_at_or_past_eof(
        self, tmp_path, data, offset,
    ):
        path = tmp_path / 'data'
        path.write_bytes(data)
        with path.open('rb') as file:

            chunks, read_size = read_chunks(file, offset, 1)

            assert chunks == []
            assert read_size == 0

    def test_repeats_reads_after_short_reads(self, monkeypatch):
        pread = MagicMock(side_effect=[b'ab', b'cd', b'e'])
        monkeypatch.setattr(os, 'pread', pread)

        chunks, read_size = read_chunks(42, 10, 5)

        assert chunks == [b'ab', b'cd', b'e']
        assert read_size == 5
        assert pread.mock_calls == [
            call(42, 5, 10),
            call(42, 3, 12),
            call(42, 1, 14),
        ]

    def test_zero_size_does_not_read_but_still_gets_file_descriptor(
        self, monkeypatch,
    ):
        file = SimpleNamespace(fileno=MagicMock(return_value=42))
        pread = MagicMock()
        monkeypatch.setattr(os, 'pread', pread)

        chunks, read_size = read_chunks(file, 0, 0)  # type: ignore

        assert file.fileno.mock_calls == [call()]
        assert chunks == []
        assert read_size == 0
        assert not pread.mock_calls

    @pytest.mark.parametrize(
        ('offset', 'size'),
        [
            (-1, 0),
            (0, -1),
        ],
    )
    def test_rejects_negative_offset_or_size_without_dealing_with_file(
        self, monkeypatch, offset, size,
    ):
        file = SimpleNamespace(fileno=MagicMock())
        pread = MagicMock()
        monkeypatch.setattr(os, 'pread', pread)

        with pytest.raises(ValueError, match='negative offset/size'):
            read_chunks(file, offset, size)  # type: ignore

        assert not file.fileno.mock_calls
        assert not pread.mock_calls

    def test_fileno_errors_propagate(self):
        error = OSError('fileno failed')
        file = SimpleNamespace(fileno=MagicMock(side_effect=error))

        with pytest.raises(OSError) as einfo:
            read_chunks(file, 0, 1)  # type: ignore

        assert einfo.value is error

    def test_pread_errors_propagate(self, monkeypatch):
        error = OSError('pread failed')
        pread = MagicMock(side_effect=error)
        monkeypatch.setattr(os, 'pread', pread)

        with pytest.raises(OSError) as einfo:
            read_chunks(42, 0, 1)

        assert einfo.value is error


class TestWriteChunks:

    # * Class-local fixtures:

    @pytest.fixture
    def as_byte_view_calls_and_results(self, monkeypatch):
        calls = []
        results = []

        def as_byte_view_wrapper(chunk, **kwargs):
            calls.append(call(chunk, **kwargs))
            view = as_byte_view(chunk, **kwargs)
            results.append(view)
            return view

        monkeypatch.setattr(
            'n6lib.file_helpers.as_byte_view',
            as_byte_view_wrapper,
        )
        return calls, results

    # * Actual tests:

    def test_writes_chunks_to_file_descriptor_at_offset_without_changing_file_position(
        self, tmp_path,
    ):
        path = tmp_path / 'data'
        path.write_bytes(b'abcdefgh')
        with path.open('r+b') as file:
            file.seek(1)

            written_size = write_chunks(
                file.fileno(), 2, [
                    b'12',
                    bytearray(b'34'),
                    b'',
                ],
            )

            assert path.read_bytes() == b'ab1234gh'
            assert written_size == 4
            assert file.tell() == 1

    def test_writes_chunks_to_file_object_at_offset_without_changing_file_position(
        self, tmp_path,
    ):
        path = tmp_path / 'data'
        path.write_bytes(b'abcdefgh')
        with path.open('r+b') as file:
            file.seek(6)

            written_size = write_chunks(
                file, 1, [
                    memoryview(b'1'),
                    memoryview(array.array('H')),
                    memoryview(bytearray(b'_2_3'))[1::2],
                ],
            )

            assert path.read_bytes() == b'a123efgh'
            assert written_size == 3
            assert file.tell() == 6

    @pytest.mark.parametrize('use_uncopied_mutable', [False, True])
    @pytest.mark.parametrize(
        'case', [
            # Overwrite the beginning, ending before EOF.
            SimpleNamespace(
                initial_content=b'abcdef',
                offset=0,
                chunks=[b'XY'],
                expected_content=b'XYcdef',
                expected_written_size=2,
            ),
            # Overwrite the whole file.
            SimpleNamespace(
                initial_content=b'abcdef',
                offset=0,
                chunks=[bytearray(b'123'), b'456'],
                expected_content=b'123456',
                expected_written_size=6,
            ),
            # Overwrite from the beginning and extend past EOF.
            SimpleNamespace(
                initial_content=b'abcdef',
                offset=0,
                chunks=(b'12', bytearray(b'34567890')),
                expected_content=b'1234567890',
                expected_written_size=10,
            ),
            # Overwrite the middle; contiguous bytes-backed view.
            SimpleNamespace(
                initial_content=b'abcdef',
                offset=2,
                chunks=[memoryview(b'XY')],
                expected_content=b'abXYef',
                expected_written_size=2,
            ),
            # Overwrite the middle; non-contiguous bytes-backed view.
            SimpleNamespace(
                initial_content=b'abcdef',
                offset=1,
                chunks=[memoryview(b'1234')[::2]],
                expected_content=b'a13def',
                expected_written_size=2,
            ),
            # Overwrite the middle; non-contiguous mutable view.
            SimpleNamespace(
                initial_content=b'abcdef',
                offset=1,
                chunks=[memoryview(bytearray(b'_1_2_3'))[1::2]],
                expected_content=b'a123ef',
                expected_written_size=3,
            ),
            # Overwrite the middle; multidimensional view.
            SimpleNamespace(
                initial_content=b'abcdef',
                offset=1,
                chunks=[memoryview(b'1234').cast('B', shape=[2, 2])],
                expected_content=b'a1234f',
                expected_written_size=4,
            ),
            # Overwrite the middle; single signed array element.
            SimpleNamespace(
                initial_content=b'abcdef',
                offset=3,
                chunks=[array.array('b', [-1])],
                expected_content=b'abc\xffef',
                expected_written_size=1,
            ),
            # Overwrite from the middle through EOF.
            SimpleNamespace(
                initial_content=b'abcdef',
                offset=2,
                chunks=(b'1', memoryview(bytearray(b'234'))),
                expected_content=b'ab1234',
                expected_written_size=4,
            ),
            # Overwrite from the middle and extend past EOF; non-byte array.
            SimpleNamespace(
                initial_content=b'abcdef',
                offset=3,
                chunks=[array.array('H', b'qwertyui')],
                expected_content=b'abc' + array.array('H', b'qwertyui').tobytes(),
                expected_written_size=len(array.array('H', b'qwertyui').tobytes()),
            ),
            # Write passing no chunks, so the file content is unchanged.
            SimpleNamespace(
                initial_content=b'abc',
                offset=2,
                chunks=[],
                expected_content=b'abc',
                expected_written_size=0,
            ),
            # Write passing empty chunks, so the file content is unchanged.
            SimpleNamespace(
                initial_content=b'abc',
                offset=2,
                chunks=(b'', memoryview(b'')),
                expected_content=b'abc',
                expected_written_size=0,
            ),
            # Append to a non-empty file.
            SimpleNamespace(
                initial_content=b'abc',
                offset=3,
                chunks=[bytearray(b'de'), memoryview(b'f')],
                expected_content=b'abcdef',
                expected_written_size=3,
            ),
            # Append to a non-empty file; view of a non-byte array.
            SimpleNamespace(
                initial_content=b'abc',
                offset=3,
                chunks=[memoryview(array.array('H', b'qwertyui'))],
                expected_content=b'abc' + array.array('H', b'qwertyui').tobytes(),
                expected_written_size=len(array.array('H', b'qwertyui').tobytes()),
            ),
            # Write beyond EOF in a non-empty file; zero-filled gap.
            SimpleNamespace(
                initial_content=b'abc',
                offset=5,
                chunks=[memoryview(bytearray(b'XY'))],
                expected_content=b'abc\x00\x00XY',
                expected_written_size=2,
            ),
            # Write beyond EOF; no chunks, the file is not extended.
            SimpleNamespace(
                initial_content=b'abc',
                offset=5,
                chunks=(),
                expected_content=b'abc',
                expected_written_size=0,
            ),
            # Write beyond EOF; empty chunks do not extend the file (!).
            SimpleNamespace(
                initial_content=b'abc',
                offset=5,
                chunks=[b'', memoryview(b'')],
                expected_content=b'abc',
                expected_written_size=0,
            ),
            # Write into an empty file at EOF.
            SimpleNamespace(
                initial_content=b'',
                offset=0,
                chunks=[b'abc'],
                expected_content=b'abc',
                expected_written_size=3,
            ),
            # Write beyond EOF in an empty file; zero-filled gap.
            SimpleNamespace(
                initial_content=b'',
                offset=3,
                chunks=[b'xy'],
                expected_content=b'\x00\x00\x00xy',
                expected_written_size=2,
            ),
        ],
    )
    def test_writes_chunks_properly_at_given_offset_regardless_of_chunk_number_sizes_and_types(
        self, tmp_path, use_uncopied_mutable, case,
    ):
        path = tmp_path / 'data'
        path.write_bytes(case.initial_content)
        with path.open('r+b') as file:

            written_size = write_chunks(
                file,
                offset=case.offset,
                chunks=case.chunks,
                use_uncopied_mutable=use_uncopied_mutable,
            )

            assert path.read_bytes() == case.expected_content
            assert written_size == case.expected_written_size

    @pytest.mark.parametrize('use_uncopied_mutable', [False, True])
    def test_argument_use_uncopied_mutable_controls_sharing_during_write(
        self, monkeypatch, use_uncopied_mutable,
    ):
        def fake_write_byte_views_mutating_data(file, offset, byte_views):
            assert file == 42
            assert offset == 123
            assert len(byte_views) == 1
            [view] = byte_views
            assert view.tobytes() == b'abc'
            data[1:2] = b'*'
            assert view.tobytes() == (
                b'a*c' if use_uncopied_mutable else b'abc'
            )
            return view.nbytes
        data = bytearray(b'abc')
        wbv = MagicMock(side_effect=fake_write_byte_views_mutating_data)
        monkeypatch.setattr('n6lib.file_helpers.write_byte_views', wbv)

        written_size = write_chunks(
            42,
            offset=123,
            chunks=[data],
            use_uncopied_mutable=use_uncopied_mutable,
        )

        assert written_size == 3
        assert wbv.call_count == 1

    @pytest.mark.parametrize('use_uncopied_mutable', [False, True])
    def test_does_not_release_input_views(
        self, tmp_path, use_uncopied_mutable,
    ):
        data1 = bytearray(b'first')
        data2 = bytearray(b'second')
        expected_content = bytes(data1 + data2)
        expected_size = len(expected_content)
        path = tmp_path / 'data'
        with path.open('wb') as file, \
             memoryview(data1) as input_view_1, \
             memoryview(data2) as input_view_2:

            written_size = write_chunks(
                file, 0, [
                    input_view_1,
                    input_view_2,
                ],
                use_uncopied_mutable=use_uncopied_mutable,
            )

            assert written_size == expected_size
            assert path.read_bytes() == expected_content
            assert input_view_1.tobytes() == b'first'
            assert input_view_2.tobytes() == b'second'
            for data in (data1, data2):
                with pytest.raises(BufferError):
                    data.extend(b'!')

    @pytest.mark.parametrize('use_uncopied_mutable', [False, True])
    def test_does_not_release_input_views_also_if_write_fails(
        self, tmp_path, monkeypatch, use_uncopied_mutable,
    ):
        data = bytearray(b'data')
        error = OSError('pwritev failed')
        pwritev = MagicMock(side_effect=error)
        monkeypatch.setattr(os, 'pwritev', pwritev)
        with memoryview(data) as input_view:

            with pytest.raises(OSError) as einfo:
                write_chunks(
                    42, 0, [input_view],
                    use_uncopied_mutable=use_uncopied_mutable,
                )

            assert einfo.value is error
            assert input_view.tobytes() == b'data'
            with pytest.raises(BufferError):
                data.extend(b'!')

    @pytest.mark.parametrize('write_fails', [False, True])
    @pytest.mark.parametrize('use_uncopied_mutable', [False, True])
    def test_releases_created_views_after_write_attempt(
        self,
        monkeypatch,
        as_byte_view_calls_and_results,
        write_fails,
        use_uncopied_mutable,
    ):
        def fake_write_byte_views(file, offset, byte_views):
            assert file == 42
            assert offset == 123
            assert len(byte_views) == 2
            [view1, view2] = byte_views
            assert view1.tobytes() == b'first'
            assert view2.tobytes() == b'second'
            if write_fails:
                raise error
            else:
                return view1.nbytes + view2.nbytes
        data1 = bytearray(b'first')
        data2 = bytearray(b'second')
        expected_size = len(data1) + len(data2)
        error = OSError('write failed')
        abv_calls, abv_results = as_byte_view_calls_and_results
        monkeypatch.setattr(
            file_helpers,
            'write_byte_views',
            fake_write_byte_views,
        )

        try:
            written_size = write_chunks(
                42, 123, [
                    data1,
                    data2,
                ],
                use_uncopied_mutable=use_uncopied_mutable,
            )

        except OSError as exc:
            assert write_fails
            assert exc is error
        else:
            assert not write_fails
            assert written_size == expected_size
        assert abv_calls == [
            call(data1, use_uncopied_mutable=use_uncopied_mutable),
            call(data2, use_uncopied_mutable=use_uncopied_mutable),
        ]
        assert len(abv_results) == 2  # type: ignore
        for view in abv_results:
            with pytest.raises(ValueError, match='released memoryview'):
                view.tobytes()
        data1.extend(b'!')
        data2.extend(b'...')
        assert data1 == b'first!' and data2 == b'second...'

    @pytest.mark.parametrize('use_uncopied_mutable', [False, True])
    def test_releases_created_views_if_chunk_conversion_fails(
        self, as_byte_view_calls_and_results, use_uncopied_mutable,
    ):
        data1 = bytearray(b'first')
        data2 = bytearray(b'second')
        abv_calls, abv_results = as_byte_view_calls_and_results

        with pytest.raises(TypeError):
            write_chunks(
                42, 0, [  # type: ignore
                    data1,
                    data2,
                    'invalid',
                ],
                use_uncopied_mutable=use_uncopied_mutable,
            )

        assert abv_calls == [
            call(data1, use_uncopied_mutable=use_uncopied_mutable),
            call(data2, use_uncopied_mutable=use_uncopied_mutable),
            call('invalid', use_uncopied_mutable=use_uncopied_mutable),
        ]
        assert len(abv_results) == 2  # type: ignore
        for view in abv_results:
            with pytest.raises(ValueError, match='released memoryview'):
                view.tobytes()
        data1.extend(b'!')
        data2.extend(b'...')
        assert data1 == b'first!' and data2 == b'second...'

    @pytest.mark.parametrize('use_uncopied_mutable', [False, True])
    def test_releases_created_views_if_iteration_over_chunks_fails(
        self, as_byte_view_calls_and_results, use_uncopied_mutable,
    ):
        data1 = bytearray(b'first')
        data2 = bytearray(b'second')
        failing_chunks = _failing_generator_func(data1, data2)
        abv_calls, abv_results = as_byte_view_calls_and_results

        with pytest.raises(RuntimeError, match='iteration failed'):
            write_chunks(
                42, 0, failing_chunks(),
                use_uncopied_mutable=use_uncopied_mutable,
            )

        assert abv_calls == [
            call(data1, use_uncopied_mutable=use_uncopied_mutable),
            call(data2, use_uncopied_mutable=use_uncopied_mutable),
        ]
        assert len(abv_results) == 2  # type: ignore
        for view in abv_results:
            with pytest.raises(ValueError, match='released memoryview'):
                view.tobytes()
        data1.extend(b'!')
        data2.extend(b'...')
        assert data1 == b'first!' and data2 == b'second...'

    def test_never_writes_anything_if_chunk_conversion_fails(self, monkeypatch):
        pwritev = MagicMock()
        monkeypatch.setattr(os, 'pwritev', pwritev)

        with pytest.raises(TypeError):
            write_chunks(
                42, 0, [  # type: ignore
                    b'valid',
                    'invalid',
                ],
            )

        assert not pwritev.mock_calls

    def test_never_writes_anything_if_iteration_over_chunks_fails(self, monkeypatch):
        failing_chunks = _failing_generator_func(b'something')
        pwritev = MagicMock()
        monkeypatch.setattr(os, 'pwritev', pwritev)

        with pytest.raises(RuntimeError, match='iteration failed'):
            write_chunks(42, 0, failing_chunks())

        assert not pwritev.mock_calls

    def test_gets_file_descriptor_before_starting_iterating_over_chunks(self):
        def fileno_side_effect():
            assert not failing_chunks.started_iterating  # type: ignore
            return 42
        file = SimpleNamespace(fileno=MagicMock(side_effect=fileno_side_effect))
        failing_chunks = _failing_generator_func()
        assert not failing_chunks.started_iterating  # type: ignore

        with pytest.raises(RuntimeError, match='iteration failed'):
            write_chunks(file, 0, failing_chunks())  # type: ignore

        assert file.fileno.mock_calls == [call()]
        assert failing_chunks.started_iterating      # type: ignore

    @pytest.mark.parametrize('chunks', [
        (b'', b''),
        (),
    ])
    def test_empty_or_no_chunks_do_not_write_but_still_get_file_descriptor(
        self, monkeypatch, chunks,
    ):
        file = SimpleNamespace(fileno=MagicMock(return_value=42))
        pwritev = MagicMock()
        monkeypatch.setattr(os, 'pwritev', pwritev)

        written_size = write_chunks(file, 0, chunks)  # type: ignore

        assert file.fileno.mock_calls == [call()]
        assert written_size == 0
        assert not pwritev.mock_calls

    def test_rejects_negative_offset_without_dealing_with_file_or_iterating_over_chunks(
        self, monkeypatch,
    ):
        file = SimpleNamespace(fileno=MagicMock())
        failing_chunks = _failing_generator_func(b'something')
        assert not failing_chunks.started_iterating   # type: ignore
        pwritev = MagicMock()
        monkeypatch.setattr(os, 'pwritev', pwritev)

        with pytest.raises(ValueError, match='negative offset'):
            write_chunks(file, -1, failing_chunks())  # type: ignore

        assert not file.fileno.mock_calls
        assert not failing_chunks.started_iterating   # type: ignore
        assert not pwritev.mock_calls

    @pytest.mark.parametrize('chunks', [
        (b'abc',),
        (),  # Even if the iterable is empty.
    ])
    def test_fileno_errors_propagate(self, chunks):
        error = OSError('fileno failed')
        file = SimpleNamespace(fileno=MagicMock(side_effect=error))

        with pytest.raises(OSError) as einfo:
            write_chunks(file, 0, chunks)  # type: ignore

        assert einfo.value is error

    def test_pwritev_errors_propagate(self, monkeypatch):
        error = OSError('pwritev failed')
        pwritev = MagicMock(side_effect=error)
        monkeypatch.setattr(os, 'pwritev', pwritev)

        with pytest.raises(OSError) as einfo:
            write_chunks(42, 0, [b'data'])

        assert einfo.value is error


class TestWriteByteViews:

    def test_writes_byte_views_to_file_descriptor_at_offset_without_changing_file_position(
        self, tmp_path,
    ):
        path = tmp_path / 'data'
        path.write_bytes(b'abcdefgh')
        with path.open('r+b') as file, \
             memoryview(bytearray(b'')) as first_view, \
             memoryview(b'1234567890') as second_view, \
             memoryview(bytearray(b'AB')) as third_view:
            file.seek(3)

            written_size = write_byte_views(
                file.fileno(), 2, [first_view, second_view, third_view],
            )

            assert path.read_bytes() == b'ab1234567890AB'
            assert written_size == 12
            assert file.tell() == 3
            # Input views not released:
            assert first_view.tobytes() == b''
            assert second_view.tobytes() == b'1234567890'
            assert third_view.tobytes() == b'AB'

    def test_writes_byte_views_to_file_object_at_offset_without_changing_file_position(
        self, tmp_path,
    ):
        path = tmp_path / 'data'
        path.write_bytes(b'abcdefgh')
        with path.open('r+b') as file, \
             memoryview(b'12') as first_view, \
             memoryview(array.array('H')).cast('B') as second_view, \
             memoryview(b'3') as third_view:
            file.seek(6)

            written_size = write_byte_views(
                file, 1, [first_view, second_view, third_view],
            )

            assert path.read_bytes() == b'a123efgh'
            assert written_size == 3
            assert file.tell() == 6
            # Input views not released:
            assert first_view.tobytes() == b'12'
            assert second_view.tobytes() == b''
            assert third_view.tobytes() == b'3'

    def test_repeats_writes_after_partial_pwritev(self, tmp_path, monkeypatch):
        def pwritev_with_short_writes(fd, views, offset):
            pwritev_offset_bytes_seq.append((
                offset,
                [view.tobytes() for view in views],
            ))
            written_views = []
            try:
                remaining = 3
                for view in views:
                    if remaining == 0:
                        break
                    wr_view = view[:remaining]
                    written_views.append(wr_view)
                    remaining -= wr_view.nbytes
                return pwritev_orig(fd, written_views, offset)
            finally:
                for wr_view in written_views:
                    wr_view.release()
        pwritev_offset_bytes_seq = []
        pwritev_orig = os.pwritev
        monkeypatch.setattr(os, 'pwritev', pwritev_with_short_writes)
        path = tmp_path / 'data'
        path.write_bytes(b'......')
        with path.open('r+b') as file, \
             memoryview(b'abcd') as first_view, \
             memoryview(b'EF') as second_view:

            written_size = write_byte_views(
                file.fileno(), 1, [first_view, second_view],
            )

            assert written_size == 6
            assert path.read_bytes() == b'.abcdEF'
            assert pwritev_offset_bytes_seq == [
                (1, [b'abcd', b'EF']),
                (4, [b'd', b'EF']),
            ]
            # Input views not released:
            assert first_view.tobytes() == b'abcd'
            assert second_view.tobytes() == b'EF'

    @pytest.mark.parametrize('write_fails', [False, True])
    def test_releases_temporary_subviews_after_partial_write(
        self, tmp_path, monkeypatch, write_fails,
    ):
        def pwritev_with_partial_write_then_retry(fd, views, offset):
            pwritev_offset_bytes_seq.append((
                offset,
                [view.tobytes() for view in views],
            ))
            assert len(views) == 2
            view1 = views[0].actual_memoryview
            view2 = views[1].actual_memoryview
            if len(pwritev_offset_bytes_seq) <= 2:
                with view1[:1] as view1_trunc:
                    return pwritev_orig(fd, [view1_trunc], offset)
            elif write_fails:
                raise error
            else:
                return pwritev_orig(fd, [view1, view2], offset)
        pwritev_offset_bytes_seq = []
        pwritev_orig = os.pwritev
        error = OSError('pwritev failed after a partial write')
        monkeypatch.setattr(os, 'pwritev', pwritev_with_partial_write_then_retry)
        path = tmp_path / 'data'
        path.write_bytes(b'......')
        with path.open('r+b') as file, \
             _TrackingMemoryView(b'abcd') as first_view, \
             _TrackingMemoryView(b'EF') as second_view:

            try:
                written_size = write_byte_views(
                    file.fileno(), 1, [first_view, second_view],  # type: ignore
                )

            except OSError as exc:
                assert write_fails
                assert exc is error
                assert path.read_bytes() == b'.ab...'
            else:
                assert not write_fails
                assert written_size == 6
                assert path.read_bytes() == b'.abcdEF'
            assert pwritev_offset_bytes_seq == [
                (1, [b'abcd', b'EF']),
                (2, [b'bcd', b'EF']),
                (3, [b'cd', b'EF']),
            ]
            [tmp_subview_1] = first_view.created_subviews
            [tmp_subview_2] = tmp_subview_1.created_subviews
            for subview in (tmp_subview_1, tmp_subview_2):
                assert subview.has_been_released()
                with pytest.raises(ValueError, match='released memoryview'):
                    subview.tobytes()
            # Input views not released:
            assert not first_view.has_been_released()
            assert not second_view.has_been_released()
            assert first_view.tobytes() == b'abcd'
            assert second_view.tobytes() == b'EF'

    @pytest.mark.slow  # (`gc.collect()` may, sometimes, take tens of secs...)
    @pytest.mark.parametrize('write_fails', [False, True])
    def test_many_partial_writes_do_not_retain_temporary_subviews_longer_than_needed(
        self, tmp_path, monkeypatch, write_fails,
    ):
        def pwritev_with_one_byte_writes(fd, views, offset):
            nonlocal max_live_subviews
            [view] = views
            if offset:
                subview_weakrefs.append(weakref.ref(view))
                gc.collect()
                live_subviews = sum(
                    1 for ref in subview_weakrefs
                    if ref() is not None
                )
                if live_subviews > max_live_subviews:
                    max_live_subviews = live_subviews
            if write_fails and offset == 100:
                raise error
            with view[:1] as first_byte:
                return pwritev_orig(fd, [first_byte], offset)
        pwritev_orig = os.pwritev
        monkeypatch.setattr(os, 'pwritev', pwritev_with_one_byte_writes)
        subview_weakrefs = []
        max_live_subviews = 0
        error = OSError('pwritev failed after partial writes')
        data = b'a' * 128
        path = tmp_path / 'data'
        with path.open('w+b') as file, memoryview(data) as input_view:

            try:
                written_size = write_byte_views(file, 0, [input_view])

            except OSError as exc:
                assert write_fails
                assert exc is error
                assert path.read_bytes() == data[:100]
            else:
                assert not write_fails
                assert written_size == len(data)
                assert path.read_bytes() == data
            assert len(subview_weakrefs) >= 100
            assert max_live_subviews <= 2
            assert input_view.tobytes() == data

    def test_repeats_writes_when_partial_write_crosses_a_view_boundary(
        self, tmp_path, monkeypatch,
    ):
        def pwritev_with_short_first_write(fd, views, offset):
            pwritev_offset_bytes_seq.append((
                offset,
                [view.tobytes() for view in views],
            ))
            if len(pwritev_offset_bytes_seq) == 1:
                assert len(views) == 2
                view1, view2 = views
                with view2[:1] as view2_trunc:
                    return pwritev_orig(fd, [view1, view2_trunc], offset)
            return pwritev_orig(fd, views, offset)
        pwritev_offset_bytes_seq = []
        pwritev_orig = os.pwritev
        monkeypatch.setattr(os, 'pwritev', pwritev_with_short_first_write)
        path = tmp_path / 'data'
        path.write_bytes(b'......')
        with path.open('r+b') as file, \
             memoryview(b'abcd') as first_view, \
             memoryview(b'EF') as second_view:

            written_size = write_byte_views(
                file, 1, [first_view, second_view],
            )

            assert written_size == 6
            assert path.read_bytes() == b'.abcdEF'
            assert pwritev_offset_bytes_seq == [
                (1, [b'abcd', b'EF']),
                (6, [b'F']),
            ]
            # Input views not released:
            assert first_view.tobytes() == b'abcd'
            assert second_view.tobytes() == b'EF'

    def test_repeats_writes_when_partial_write_ends_at_a_view_boundary(
        self, tmp_path, monkeypatch,
    ):
        def pwritev_with_short_first_write(fd, views, offset):
            pwritev_offset_bytes_seq.append((offset, [view.tobytes() for view in views]))
            if len(pwritev_offset_bytes_seq) == 1:
                return pwritev_orig(fd, views[:1], offset)
            return pwritev_orig(fd, views, offset)
        pwritev_offset_bytes_seq = []
        pwritev_orig = os.pwritev
        monkeypatch.setattr(os, 'pwritev', pwritev_with_short_first_write)
        path = tmp_path / 'data'
        path.write_bytes(b'......')
        with path.open('r+b') as file, \
             memoryview(b'abcd') as first_view, \
             memoryview(b'EF') as second_view:

            written_size = write_byte_views(
                file.fileno(), 1, [first_view, second_view],
            )

            assert written_size == 6
            assert path.read_bytes() == b'.abcdEF'
            assert pwritev_offset_bytes_seq == [
                (1, [b'abcd', b'EF']),
                (5, [b'EF']),
            ]
            # Input views not released:
            assert first_view.tobytes() == b'abcd'
            assert second_view.tobytes() == b'EF'

    def test_splits_writes_at_system_iov_max(self, tmp_path, monkeypatch):
        def recording_pwritev(fd, batch, offset):
            pwritev_offset_size_seq.append((offset, len(batch)))
            return pwritev_orig(fd, batch, offset)
        pwritev_offset_size_seq = []
        pwritev_orig = os.pwritev
        monkeypatch.setattr(os, 'pwritev', recording_pwritev)
        path = tmp_path / 'data'
        with path.open('wb') as file, \
             contextlib.ExitStack() as exit_stack:
            input_views = [
                exit_stack.enter_context(memoryview(b'x'))
                for _ in range(SYSTEM_IOV_MAX + 1)
            ]

            written_size = write_byte_views(file, 0, input_views)

            assert written_size == SYSTEM_IOV_MAX + 1
            assert path.read_bytes() == b'x' * (SYSTEM_IOV_MAX + 1)
            assert pwritev_offset_size_seq == [
                (0, SYSTEM_IOV_MAX),
                (SYSTEM_IOV_MAX, 1),
            ]
            # Input views not released:
            assert [view.tobytes() for view in input_views] == (written_size * [b'x'])

    def test_repeats_partial_write_across_batch_boundary(self, tmp_path, monkeypatch):
        def pwritev_with_short_first_write(fd, batch, offset):
            pwritev_offset_bytes_seq.append((
                offset,
                [view.tobytes() for view in batch],
            ))
            if len(pwritev_offset_bytes_seq) == 1:
                assert len(batch) == file_helpers.SYSTEM_IOV_MAX
                view1, view2, _ = batch
                with view2[:1] as view2_trunc:
                    return pwritev_orig(fd, [view1, view2_trunc], offset)
            return pwritev_orig(fd, batch, offset)
        chunks = [b'ab', b'CD', b'ef', b'GH', b'ij']
        pwritev_offset_bytes_seq = []
        pwritev_orig = os.pwritev
        monkeypatch.setattr(file_helpers, 'SYSTEM_IOV_MAX', 3)
        monkeypatch.setattr(os, 'pwritev', pwritev_with_short_first_write)
        path = tmp_path / 'data'
        with path.open('wb') as file, \
             contextlib.ExitStack() as exit_stack:
            input_views = [
                exit_stack.enter_context(memoryview(chunk))
                for chunk in chunks
            ]

            written_size = write_byte_views(file.fileno(), 0, input_views)

            assert written_size == 10
            assert path.read_bytes() == b'abCDefGHij'
            assert pwritev_offset_bytes_seq == [
                (0, [b'ab', b'CD', b'ef']),
                (3, [b'D', b'ef', b'GH']),
                (8, [b'ij']),
            ]
            # Input views not released:
            assert [view.tobytes() for view in input_views] == chunks

    def test_does_not_roll_back_bytes_written_before_pwritev_error(
        self, tmp_path, monkeypatch,
    ):
        def pwritev_with_partial_write_then_error(fd, views, offset):
            nonlocal pwritev_calls
            pwritev_calls += 1
            if pwritev_calls == 1:
                assert len(views) == 1
                with views[0][:1] as view_trunc:
                    return pwritev_orig(fd, [view_trunc], offset)
            raise error
        pwritev_calls = 0
        pwritev_orig = os.pwritev
        error = OSError('pwritev failed after a partial write')
        monkeypatch.setattr(os, 'pwritev', pwritev_with_partial_write_then_error)
        path = tmp_path / 'data'
        path.write_bytes(b'......')
        with path.open('r+b') as file, \
             memoryview(b'abcd') as input_view:
            with pytest.raises(OSError) as einfo:

                write_byte_views(file, 1, [input_view])

            assert einfo.value is error
            assert pwritev_calls == 2
            assert path.read_bytes() == b'.a....'
            # Input view not released:
            assert input_view.tobytes() == b'abcd'

    def test_changes_to_mutable_storage_are_visible_during_write(
        self, monkeypatch,
    ):
        data = bytearray(b'abc')
        with memoryview(data) as input_view:
            def fake_pwritev_mutating_data(fd, buffers, offset):
                assert fd == 42
                assert offset == 123
                assert len(buffers) == 1
                assert input_view is buffers[0]
                assert input_view.tobytes() == b'abc'
                data[1:2] = b'*'
                assert input_view.tobytes() == b'a*c'
                return input_view.nbytes
            pwritev = MagicMock(side_effect=fake_pwritev_mutating_data)
            monkeypatch.setattr(os, 'pwritev', pwritev)

            written_size = write_byte_views(
                42,
                offset=123,
                byte_views=[input_view],
            )

            assert written_size == 3
            assert pwritev.call_count == 1
            assert input_view.tobytes() == b'a*c'

    def test_does_not_release_input_views(self, tmp_path, monkeypatch):
        data1 = bytearray(b'first')
        data2 = bytearray(b'second')
        expected_content = bytes(data1 + data2)
        expected_size = len(expected_content)
        path = tmp_path / 'data'
        with path.open('wb') as file, \
             memoryview(data1) as input_view_1, \
             memoryview(data2) as input_view_2:

            written_size = write_byte_views(
                file, 0, [input_view_1, input_view_2],
            )

            assert written_size == expected_size
            assert path.read_bytes() == expected_content
            assert input_view_1.tobytes() == b'first'
            assert input_view_2.tobytes() == b'second'
            for data in (data1, data2):
                with pytest.raises(BufferError):
                    data.extend(b'!')

    def test_does_not_release_input_views_also_if_write_fails(self, monkeypatch):
        data = bytearray(b'data')
        error = OSError('pwritev failed')
        pwritev = MagicMock(side_effect=error)
        monkeypatch.setattr(os, 'pwritev', pwritev)
        with memoryview(data) as input_view:

            with pytest.raises(OSError) as einfo:
                write_byte_views(42, 0, [input_view])

            assert einfo.value is error
            assert input_view.tobytes() == b'data'
            with pytest.raises(BufferError):
                data.extend(b'!')

    def test_never_writes_anything_if_iteration_over_views_fails(self, monkeypatch):
        failing_views = _failing_generator_func(memoryview(b'something'))
        pwritev = MagicMock()
        monkeypatch.setattr(os, 'pwritev', pwritev)

        with pytest.raises(RuntimeError, match='iteration failed'):
            write_byte_views(42, 0, failing_views())

        assert not pwritev.mock_calls

    def test_gets_file_descriptor_before_starting_iterating_over_views(self):
        def fileno_side_effect():
            assert not failing_views.started_iterating  # type: ignore
            return 42
        file = SimpleNamespace(fileno=MagicMock(side_effect=fileno_side_effect))
        failing_views = _failing_generator_func()
        assert not failing_views.started_iterating      # type: ignore

        with pytest.raises(RuntimeError, match='iteration failed'):
            write_byte_views(file, 0, failing_views())  # type: ignore

        assert file.fileno.mock_calls == [call()]
        assert failing_views.started_iterating          # type: ignore

    @pytest.mark.parametrize('chunks', [
        (b'', b''),
        (),
    ])
    def test_empty_or_no_views_do_not_write_but_still_get_file_descriptor(
        self, monkeypatch, chunks,
    ):
        file = SimpleNamespace(fileno=MagicMock(return_value=42))
        pwritev = MagicMock()
        monkeypatch.setattr(os, 'pwritev', pwritev)

        written_size = write_byte_views(
            file, 0, [               # type: ignore
                memoryview(chunk)    # type: ignore
                for chunk in chunks
            ],
        )

        assert file.fileno.mock_calls == [call()]
        assert written_size == 0
        assert not pwritev.mock_calls

    def test_rejects_negative_offset_without_dealing_with_file_or_iterating_over_views(
        self, monkeypatch,
    ):
        file = SimpleNamespace(fileno=MagicMock())
        failing_views = _failing_generator_func(memoryview(b'something'))
        assert not failing_views.started_iterating       # type: ignore
        pwritev = MagicMock()
        monkeypatch.setattr(os, 'pwritev', pwritev)

        with pytest.raises(ValueError, match='negative offset'):
            write_byte_views(file, -1, failing_views())  # type: ignore

        assert not file.fileno.mock_calls
        assert not failing_views.started_iterating       # type: ignore
        assert not pwritev.mock_calls

    @pytest.mark.parametrize('chunks', [
        (b'abc',),
        (),  # Even if the iterable is empty.
    ])
    def test_fileno_errors_propagate(self, chunks):
        error = OSError('fileno failed')
        file = SimpleNamespace(fileno=MagicMock(side_effect=error))

        with pytest.raises(OSError) as einfo:
            write_byte_views(
                file, 0, [               # type: ignore
                    memoryview(chunk)    # type: ignore
                    for chunk in chunks
                ],
            )

        assert einfo.value is error

    def test_pwritev_errors_propagate(self, monkeypatch):
        error = OSError('pwritev failed')
        pwritev = MagicMock(side_effect=error)
        monkeypatch.setattr(os, 'pwritev', pwritev)

        with pytest.raises(OSError) as einfo:
            write_byte_views(42, 0, [memoryview(b'data')])

        assert einfo.value is error

    def test_zero_pwritev_result_is_rejected(self, monkeypatch):
        monkeypatch.setattr(os, 'pwritev', MagicMock(return_value=0))

        with pytest.raises(AssertionError, match='wrote 0 bytes'):
            write_byte_views(42, 0, [memoryview(b'data')])


class TestAsByteView:

    # * Class-local fixtures:

    @pytest.fixture
    def prepare_tracking_memoryview(self, monkeypatch):
        def prepare_tracking_memoryview_impl(
            data, *, c_contiguity_check_error=None,
        ):
            tracking_view = _TrackingMemoryView(
                data,
                c_contiguity_check_error=c_contiguity_check_error,
                assert_at_most_one_release=True,
            )

            def memoryview_factory(obj):
                if obj is data:
                    return tracking_view
                return memoryview(obj)

            monkeypatch.setattr(
                file_helpers, 'memoryview', memoryview_factory, raising=False,
            )
            return tracking_view
        return prepare_tracking_memoryview_impl

    # * Actual tests:

    def test_bytes_share_storage_without_copying(self):
        data = b'\x00\x01\xfe\xff'

        with as_byte_view(data) as view:
            assert _is_contiguous_1d_byte_view(view)
            assert view.obj is data
            assert view.tobytes() == data

    def test_bytes_backed_byte_view_shares_storage_without_copying(self):
        data = b'\x00\x01\xfe\xff'
        input_view = memoryview(data)

        with as_byte_view(input_view) as view:
            assert _is_contiguous_1d_byte_view(view)
            assert view.obj is data
            assert view.tobytes() == data

    def test_bytes_backed_non_byte_view_is_cast_without_copying(self):
        data = b'\x00\x01\xfe\xff'
        input_view = memoryview(data).cast('H')

        with as_byte_view(input_view) as view:
            assert _is_contiguous_1d_byte_view(view)
            assert view.obj is data
            assert view.tobytes() == data

    def test_mutable_data_is_copied_by_default(self):
        data = bytearray(b'abc')

        with as_byte_view(data) as view:
            assert _is_contiguous_1d_byte_view(view)
            assert view.obj is not data
            assert view.tobytes() == b'abc'
            data[0] = ord('*')
            assert view.tobytes() == b'abc'

    def test_mutable_data_can_share_storage_without_copying_when_allowed(self):
        data = bytearray(b'abc')

        with as_byte_view(data, use_uncopied_mutable=True) as view:
            assert _is_contiguous_1d_byte_view(view)
            assert view.obj is data
            assert view.tobytes() == b'abc'
            data[0] = ord('*')
            assert view.tobytes() == b'*bc'

    def test_readonly_view_of_mutable_data_is_copied_by_default(self):
        data = bytearray(b'abc')
        input_view = memoryview(data).toreadonly()

        with as_byte_view(input_view) as view:
            assert _is_contiguous_1d_byte_view(view)
            assert view.obj is not data
            assert view.tobytes() == b'abc'
            data[0] = ord('*')
            assert view.tobytes() == b'abc'

    def test_readonly_view_of_mutable_data_can_share_storage_without_copying_when_allowed(self):
        data = bytearray(b'abc')
        input_view = memoryview(data).toreadonly()

        with as_byte_view(
            input_view,
            use_uncopied_mutable=True,
        ) as view:
            assert _is_contiguous_1d_byte_view(view)
            assert view.readonly
            assert view.obj is data
            assert view.tobytes() == b'abc'
            data[0] = ord('*')
            assert view.tobytes() == b'*bc'

    def test_non_byte_format_is_cast_without_copying_when_allowed(self):
        data = array.array('H', b'qwertyui')
        expected = memoryview(data).cast('B').tobytes()

        with as_byte_view(data, use_uncopied_mutable=True) as view:
            assert _is_contiguous_1d_byte_view(view)
            assert view.obj is data
            assert view.tobytes() == expected

    @pytest.mark.parametrize('use_uncopied_mutable', [False, True])
    def test_non_contiguous_data_is_copied(self, use_uncopied_mutable):
        data = bytearray(b'abcdef')
        input_view = memoryview(data)[::2]

        with as_byte_view(
            input_view,
            use_uncopied_mutable=use_uncopied_mutable,
        ) as view:
            assert _is_contiguous_1d_byte_view(view)
            assert view.tobytes() == b'ace'
            data[0] = ord('*')
            assert view.tobytes() == b'ace'

    @pytest.mark.parametrize('use_uncopied_mutable', [False, True])
    def test_multidimensional_and_non_byte_data_is_flattened_to_bytes(
        self, use_uncopied_mutable,
    ):
        data = array.array('H', [0x0102, 0x0304, 0x0506, 0x0708])
        input_view = memoryview(data).cast('B').cast('H', shape=[2, 2])
        expected = input_view.tobytes()

        with as_byte_view(
            input_view,
            use_uncopied_mutable=use_uncopied_mutable,
        ) as view:
            assert _is_contiguous_1d_byte_view(view)
            assert view.tobytes() == expected
            if use_uncopied_mutable:
                assert view.obj is data
            else:
                assert type(view.obj) is bytes
                assert view.obj is not data

    @pytest.mark.parametrize('via_view', [False, True])
    def test_instance_of_bytes_subclass_is_copied_by_default(self, via_view):
        class CustomBytes(bytes): pass
        data = CustomBytes(b'abc')
        inp = memoryview(data) if via_view else data

        with as_byte_view(inp) as view:
            assert _is_contiguous_1d_byte_view(view)
            assert view.obj is not data
            assert type(view.obj) is bytes
            assert view.tobytes() == b'abc'

    @pytest.mark.parametrize('via_view', [False, True])
    def test_instance_of_bytes_subclass_can_share_storage_without_copying_when_allowed(
        self, via_view,
    ):
        class CustomBytes(bytes): pass
        data = CustomBytes(b'abc')
        inp = memoryview(data) if via_view else data

        with as_byte_view(inp, use_uncopied_mutable=True) as view:
            assert _is_contiguous_1d_byte_view(view)
            assert view.obj is data
            assert view.tobytes() == b'abc'

    def test_releases_created_data_view_after_casting_to_byte_format(
        self, prepare_tracking_memoryview,
    ):
        data = array.array('H', b'qwertyui')
        data_view = prepare_tracking_memoryview(data)
        assert not data_view.has_been_released()

        with as_byte_view(data, use_uncopied_mutable=True) as view:
            assert _is_contiguous_1d_byte_view(view)
            assert view.obj is data
            assert view.tobytes() == data.tobytes()
            assert data_view.has_been_released()
            with pytest.raises(ValueError, match='released memoryview'):
                data_view.tobytes()

    def test_releases_created_data_view_after_copying(
        self, prepare_tracking_memoryview,
    ):
        data = array.array('H', b'qwertyui')
        data_view = prepare_tracking_memoryview(data)
        assert not data_view.has_been_released()

        with as_byte_view(data) as view:
            assert _is_contiguous_1d_byte_view(view)
            assert view.obj is not data
            assert view.tobytes() == data.tobytes()
            assert data_view.has_been_released()
            with pytest.raises(ValueError, match='released memoryview'):
                data_view.tobytes()

    @pytest.mark.parametrize('use_uncopied_mutable', [False, True])
    def test_releases_created_data_view_when_an_exception_occurs(
        self, prepare_tracking_memoryview, use_uncopied_mutable,
    ):
        data = array.array('H', b'qwertyui')
        error = RuntimeError('contiguity check failed')
        data_view = prepare_tracking_memoryview(
            data,
            c_contiguity_check_error=error,
        )
        assert not data_view.has_been_released()

        with pytest.raises(RuntimeError) as einfo:
            as_byte_view(data, use_uncopied_mutable=use_uncopied_mutable)
        assert einfo.value is error
        assert data_view.has_been_released()
        with pytest.raises(ValueError, match='released memoryview'):
            data_view.tobytes()

    def test_rejects_object_not_supporting_buffer_protocol(self):
        with pytest.raises(TypeError):
            as_byte_view('abc')  # type: ignore


#
# Module-local helpers


class _TrackingMemoryView:

    def __init__(
        self,
        data,
        *,
        c_contiguity_check_error=None,
        assert_at_most_one_release=False,
    ):
        self.__view = memoryview(data)
        self.__c_contiguity_check_error = c_contiguity_check_error
        self.__assert_at_most_one_release = assert_at_most_one_release
        self.__subviews = []
        self.__released = False

    # * Methods specific to this wrapper class:

    @property
    def actual_memoryview(self):
        return self.__view

    @property
    def created_subviews(self):
        return self.__subviews

    def has_been_released(self):
        return self.__released

    # * Relevant parts of `memoryview` interface:

    @property
    def c_contiguous(self):
        error = self.__c_contiguity_check_error
        if error is None:
            return self.__view.c_contiguous
        raise error

    def __getattr__(self, name):
        return getattr(self.__view, name)

    def __getitem__(self, idx):
        got = self.__view[idx]
        if isinstance(idx, slice):
            subview = type(self)(got)
            self.__subviews.append(subview)
            return subview
        return got

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.release()

    def release(self):
        if self.__assert_at_most_one_release:
            assert not self.__released
        self.__view.release()
        self.__released = True


def _failing_generator_func(*initial_successful_items):
    def generator_func():
        generator_func.started_iterating = True
        yield from initial_successful_items
        raise RuntimeError('iteration failed')

    generator_func.started_iterating = False
    return generator_func


def _is_contiguous_1d_byte_view(obj):
    return (
        isinstance(obj, memoryview)
        and obj.c_contiguous
        and obj.ndim == 1
        and obj.format == 'B'
    )
