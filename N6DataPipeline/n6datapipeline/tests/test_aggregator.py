# Copyright (c) 2013-2026 NASK. All rights reserved.

import copy
import datetime
import json
import os
import pickle
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import (
    MagicMock,
    call,
    patch,
    sentinel,
)

from pika.exceptions import AMQPError
from unittest_expander import (
    expand,
    foreach,
    param,
    paramseq,
)

from n6datapipeline.base import (
    n6AMQPCommunicationError,
    n6QueueProcessingException,
)
from n6datapipeline.aggregator import (
    Aggregator,
    AggregatorData,
    AggregatorDataManager,
    AggregationGroup,
    PayloadStorage,
    SourceData,
    aggregator_config_cv,
)
from n6lib.config import ConfigSection
from n6lib.common_helpers import iter_deduplicated
from n6lib.file_helpers import (
    FileAccessor,
    FilesystemExclusiveFlag,
    HardenedBinaryWriter,
)
from n6lib.unit_test_helpers import TestCaseMixin


class _InstrumentedAggregationGroup(AggregationGroup):

    __slots__ = ('_initial_payload',)

    def __init__(self, payload: dict):
        super().__init__(payload)
        self._initial_payload = copy.deepcopy(payload)

    def __getstate__(self):
        return super().__getstate__(), self._initial_payload

    def __setstate__(self, state):
        parent_state, self._initial_payload = state
        super().__setstate__(parent_state)

_InstrumentedAggregationGroup.__doc__ = AggregationGroup.__doc__.replace(
    """
    >>> payload_storage ="""
    ,
    """
    >>> import datetime as dt
    >>> from n6datapipeline.aggregator import (
    ...     AggregationGroup, PayloadStorage, PayloadHandle
    ... )
    >>> payload_storage ="""
).replace(
    'aggr_group = AggregationGroup(payload)',
    'aggr_group = _InstrumentedAggregationGroup(payload)',
).replace(
    """
    >>> aggr_group_unpickled.as_suppressed_event() == expected_dict
    True
    """
    ,
    """
    >>> aggr_group_unpickled.as_suppressed_event() == expected_dict
    True
    >>> aggr_group_unpickled._initial_payload == payload
    True
    >>> aggr_group._initial_payload == payload
    True
    """
)


_tmp_dir = tempfile.TemporaryDirectory(prefix=__name__)


@expand
class TestAggregator(TestCaseMixin, unittest.TestCase):

    sample_dbpath = f"{_tmp_dir.name}/sample_dbfile"
    sample_time_tolerance = 600
    sample_time_tolerance_per_source = {
        'anotherprovider.andchannel': 1200,
    }

    input_callback_proper_msg = (
        b'{'
        b'"source": "testprovider.testchannel",'
        b'"_group": "group1",'
        b'"id": "d41d8cd98f00b204e9800998ecf8427b",'
        b'"time": "2017-06-01 10:00:00"'
        b'}'
    )
    input_callback_msg_no__group = (
        b'{'
        b'"source": "testprovider.testchannel",'
        b'"id": "d41d8cd98f00b204e9800998ecf8427b",'
        b'"time": "2017-06-01 10:00:00"'
        b'}'
    )

    mocked_config = {
        "aggregator": {
            "dbpath": sample_dbpath,
            "time_tolerance": str(sample_time_tolerance),
            "time_tolerance_per_source": repr(sample_time_tolerance_per_source),
        }
    }
    resultant_config = ConfigSection("aggregator", {
        "dbpath": sample_dbpath,
        "time_tolerance": sample_time_tolerance,
        "time_tolerance_per_source": sample_time_tolerance_per_source,  # (<- *non*-default value)
        'dispensable_payloads_count_triggering_clean_stop': 10_000_000,  # (<- default value)
        'run_in_loop': False,
    })


    @paramseq
    def _expected_exc_from_super_run():
        for c in [KeyboardInterrupt, AMQPError, n6AMQPCommunicationError]:  # (expected excs)
            yield c()
            yield c('blabla')
            try:
                raise SystemExit from c
            except SystemExit as exc:
                yield exc
            try:
                raise SystemExit(1) from c('blabla')
            except SystemExit as exc:
                yield exc
            try:
                try:
                    raise c()
                except c:
                    sys.exit(1)
            except SystemExit as exc:
                yield exc
                try:
                    raise SystemExit(1) from exc
                except SystemExit as e:
                    yield e
                try:
                    raise SystemExit(1)
                except SystemExit as e:
                    yield e
            try:
                try:
                    raise c()
                except c:
                    raise SystemExit(1) from None
            except SystemExit as exc:
                yield exc

    @paramseq
    def _unexpected_exc_from_super_run():
        for c in [SystemExit, ValueError, n6QueueProcessingException]:  # (arbitrary example excs)
            yield c()
            yield c('blabla')
            try:
                raise SystemExit from c
            except SystemExit as exc:
                yield exc
            try:
                raise SystemExit(1) from c('blabla')
            except SystemExit as exc:
                yield exc
            try:
                try:
                    raise c()
                except c:
                    sys.exit(1)
            except SystemExit as exc:
                yield exc
                try:
                    raise SystemExit(1) from exc
                except SystemExit as e:
                    yield e
                try:
                    raise SystemExit(1)
                except SystemExit as e:
                    yield e
        yield SystemExit(1)


    def setUp(self):
        _bind_aggregation_config(self)
        self._payload_storage = PayloadStorage._make_for_tests()
        self.addCleanup(self._payload_storage.close)
        self._aggregator = Aggregator.__new__(Aggregator)
        self._aggregator.config = {"dispensable_payloads_count_triggering_clean_stop": 0}
        aggr_data_manager = AggregatorDataManager.__new__(AggregatorDataManager)
        aggr_data_manager.aggr_data = AggregatorData()
        aggr_data_manager.payload_storage = self._payload_storage
        aggr_data_manager.dirty = FilesystemExclusiveFlag(
            Path(self._payload_storage._writer.name).with_suffix('.dirty-flag'),
        )
        self.addCleanup(aggr_data_manager.dirty.close)
        aggr_data_manager._events_per_batch = 0
        self._mocked_datetime_counter = 0
        self._aggregator.db = aggr_data_manager


    def test_run__with_no_exc(self):
        m = MagicMock()
        m.store_and_maintain_state.return_value = None
        aggregator = self._aggregator
        aggregator.db.only_store_state = m.only_store_state
        aggregator.db.store_and_maintain_state = m.store_and_maintain_state
        self.patch('n6datapipeline.base.LegacyQueuedBase.run', m.super_run)
        self.patch('n6datapipeline.base.LegacyQueuedBase.stop', m.super_stop)

        aggregator.run()

        self.assertEqual(m.mock_calls, [
            call.super_run(),
            call.store_and_maintain_state(),
        ])
        self._assert_run_resources_released(expected_dirty=False)


    def test_run__with_method_store_and_maintain_state_indicating_clean_interrupt(self):
        m = MagicMock()
        m.store_and_maintain_state.side_effect = KeyboardInterrupt()
        aggregator = self._aggregator
        aggregator.db.only_store_state = m.only_store_state
        aggregator.db.store_and_maintain_state = m.store_and_maintain_state
        self.patch('n6datapipeline.base.LegacyQueuedBase.run', m.super_run)
        self.patch('n6datapipeline.base.LegacyQueuedBase.stop', m.super_stop)

        with self.assertRaises(KeyboardInterrupt):
            aggregator.run()

        self.assertEqual(m.mock_calls, [
            call.super_run(),
            call.store_and_maintain_state(),
            call.only_store_state(),
        ])
        self._assert_run_resources_released(expected_dirty=False)


    @foreach(_expected_exc_from_super_run)
    @foreach([True, False])  # <- Shall *raise exception from `stop()`*?
    def test_run__with_expected_exc_from_super_run(self, raise_exception_from_stop, exc):
        assert isinstance(raise_exception_from_stop, bool)
        m = MagicMock()
        m.super_run.side_effect = exc
        m.store_and_maintain_state.return_value = None
        if raise_exception_from_stop:
            m.super_stop.side_effect = Exception('<whatever>')
            m.super_stop.__qualname__ = '<name irrelevant here>'
        aggregator = self._aggregator
        aggregator.db.only_store_state = m.only_store_state
        aggregator.db.store_and_maintain_state = m.store_and_maintain_state
        self.patch('n6datapipeline.base.LegacyQueuedBase.run', m.super_run)
        self.patch('n6datapipeline.base.LegacyQueuedBase.stop', m.super_stop)

        with self.assertRaises(type(exc)):
            aggregator.run()

        self.assertEqual(m.mock_calls, [
            call.super_run(),
            # Before propagating `exc`, first stored the state...
            call.only_store_state(),
            # ...and attempted to stop the IO loop (suppressing
            # an `Exception`-derived error from `stop()`, if any)
            call.super_stop(),
        ])
        self._assert_run_resources_released(expected_dirty=False)


    @foreach(_unexpected_exc_from_super_run)
    def test_run__with_unexpected_exc_from_super_run(self, exc):
        m = MagicMock()
        m.super_run.side_effect = exc
        m.store_and_maintain_state.return_value = None
        aggregator = self._aggregator
        aggregator.db.only_store_state = m.only_store_state
        aggregator.db.store_and_maintain_state = m.store_and_maintain_state
        self.patch('n6datapipeline.base.LegacyQueuedBase.run', m.super_run)
        self.patch('n6datapipeline.base.LegacyQueuedBase.stop', m.super_stop)

        with self.assertRaises(type(exc)):
            aggregator.run()

        self.assertEqual(m.mock_calls, [
            call.super_run(),
            call.only_store_state(),
        ])
        self._assert_run_resources_released(expected_dirty=False)

    def _assert_run_resources_released(self, *, expected_dirty):
        db = self._aggregator.db
        self.assertTrue(db.dirty.closed)
        self.assertIs(db.dirty.get_close_info().state_when_closing, expected_dirty)
        self.assertTrue(self._payload_storage._writer.closed)
        self.assertIsNone(db.aggr_data)
        self.assertIsNone(db.payload_storage)


    @foreach([
        param(
            count=123,
            expected_body_content={
                "source": "ham.spam",
                "type": "foobar",
                "count": 123,
            },
        ).label("quite small count"),
        param(
            count=32768,
            expected_body_content={
                "source": "ham.spam",
                "type": "foobar",
                "count": 32768,
            },
        ).label("count over the old limit"),  # (old limit was `32767`)
        param(
            count=2 ** 32 - 1,
            expected_body_content={
                "source": "ham.spam",
                "type": "foobar",
                "count": 2 ** 32 - 1,
            },
        ).label("maximum count (unrealistically big...)"),
    ])
    def test_publish_event(self, count, expected_body_content):
        event_type = "foobar"
        payload = {
            "source": "ham.spam",
            "_group": "something",
            "count": count,
        }
        expected_routing_key = "foobar.aggregated.ham.spam"
        self._aggregator.publish_output = MagicMock()

        self._aggregator.publish_event(event_type, payload)

        self.assertEqual(len(self._aggregator.publish_output.mock_calls), 1)
        publish_output_kwargs = self._aggregator.publish_output.mock_calls[0][-1]
        self.assertEqual(set(publish_output_kwargs.keys()), {"routing_key", "body"})
        self.assertEqual(publish_output_kwargs["routing_key"], expected_routing_key)
        self.assertJsonEqual(publish_output_kwargs["body"], expected_body_content)


    @foreach([
        param(
            dispensable_payloads_count=0,
            expected_graceful_shutdown_method_calls=[],
            expected_resultant_dispensable_payloads_count=0,
        ),
        param(
            dispensable_payloads_count=41,
            expected_graceful_shutdown_method_calls=[],
            expected_resultant_dispensable_payloads_count=41,
        ),
        param(
            dispensable_payloads_count=42,
            expected_graceful_shutdown_method_calls=[call()],
            expected_resultant_dispensable_payloads_count=0,
        ),
    ])
    def test_input_callback(self,
                            dispensable_payloads_count,
                            expected_graceful_shutdown_method_calls,
                            expected_resultant_dispensable_payloads_count):
        expected_process_event_calls = [call(json.loads(self.input_callback_proper_msg))]
        self._aggregator.process_event = process_event_mock = MagicMock()
        self._aggregator.trigger_inner_stop_trying_gracefully_shutting_input_then_output = \
            graceful_shutdown_method_mock = MagicMock()
        self._aggregator.config = ConfigSection("<name irrelevant here>", {
            "dispensable_payloads_count_triggering_clean_stop": 42,
        })
        self._aggregator.db.aggr_data.dispensable_payloads_count = dispensable_payloads_count

        self._aggregator.input_callback("testprovider.testchannel",
                                        self.input_callback_proper_msg,
                                        sentinel.Properties)

        self.assertEqual(
            process_event_mock.mock_calls,
            expected_process_event_calls,
        )
        self.assertEqual(
            graceful_shutdown_method_mock.mock_calls,
            expected_graceful_shutdown_method_calls,
        )
        self.assertEqual(
            self._aggregator.db.aggr_data.dispensable_payloads_count,
            expected_resultant_dispensable_payloads_count,
        )


    def test_input_callback_with__group_missing(self):
        with self.assertRaisesRegex(n6QueueProcessingException, r"\bmissing '_group' field\b"):
            with patch.object(Aggregator, "process_event"):
                self._aggregator.input_callback("testprovider.testchannel",
                                                self.input_callback_msg_no__group,
                                                sentinel.Properties)


    @patch("n6datapipeline.base.LegacyQueuedBase.__init__", autospec=True)
    @patch("n6datapipeline.aggregator.AggregatorDataManager", return_value=sentinel.db)
    @patch("n6lib.config.Config._load_n6_config_files", return_value=mocked_config)
    def test_init(self, config_mock, db_constructor_mock, super__init__mock):
        fp = None
        try:
            with tempfile.NamedTemporaryFile(delete=False) as fp:
                pickle.dump('whatever', fp)
            expected_config = self.resultant_config.copy()
            config_mock.return_value["aggregator"]["dbpath"] = expected_config["dbpath"] = fp.name
            expected_config["time_tolerance"] = datetime.timedelta(
                seconds=expected_config["time_tolerance"],
            )
            expected_config["time_tolerance_per_source"] = {
                source: datetime.timedelta(seconds=seconds)
                for source, seconds in expected_config["time_tolerance_per_source"].items()
            }
            expected_config["aggregation_period"] = datetime.timedelta(hours=12)
            expected_config["aggregation_period_per_source"] = {}
            expected_config["events_per_batch"] = 5_000
            expected_config["pause_between_batches"] = 0.02
            expected_config["max_source_held_groups"] = 0

            self._aggregator.__init__()

            self.assertEqual(super__init__mock.mock_calls, [
                call(self._aggregator),
            ])

            self.assertTrue(hasattr(self._aggregator, "config"))
            self.assertIsInstance(self._aggregator.config, ConfigSection)
            self.assertEqual(self._aggregator.config, expected_config)

            self.assertTrue(hasattr(self._aggregator, "db"))
            self.assertIs(self._aggregator.db, sentinel.db)
            self.assertEqual(db_constructor_mock.mock_calls, [
                call(
                    dbpath=expected_config["dbpath"],
                    events_per_batch=expected_config["events_per_batch"],
                ),
            ])
        finally:
            if fp is not None:
                os.remove(fp.name)

        # state directory does not exist
        with tempfile.NamedTemporaryFile() as fp, \
                self.assertRaisesRegex(Exception, r"state directory does not exist"):
            config_mock.return_value["aggregator"]["dbpath"] = os.path.join(fp.name,
                                                                            "nonexistent_file")
            self._aggregator.__init__()

        # state directory exists, but we have no write access to it
        with tempfile.NamedTemporaryFile() as fp, \
                patch("os.access", return_value=None), \
                self.assertRaisesRegex(Exception, r"write access to the state directory needed"):
            config_mock.return_value["aggregator"]["dbpath"] = fp.name
            self._aggregator.__init__()




@expand
class TestAggregatorDataManager(TestCaseMixin, unittest.TestCase):

    tested_source = "testprovider.testchannel"
    other_source = "otherprovider.otherchannel"
    sample_aggr_data_path = Path(_tmp_dir.name, "example.pickle")

    def setUp(self):
        _bind_aggregation_config(self)
        self._adw = AggregatorDataManager.__new__(AggregatorDataManager)
        self._adw.aggr_data_fac = FileAccessor(self.sample_aggr_data_path)
        self._adw.aggr_data_fac.path.unlink(missing_ok=True)
        self._adw.payload_storage_path = (
            self._adw.aggr_data_fac.path.with_suffix('.payload-storage')
        )
        HardenedBinaryWriter.discard_everything(self._adw.payload_storage_path)
        self._adw.dirty = FilesystemExclusiveFlag(
            self._adw.aggr_data_fac.path.with_suffix('.dirty-flag'),
        )
        self.addCleanup(self._adw.dirty.close)
        self._adw.aggr_data = AggregatorData()
        self._adw.payload_storage = PayloadStorage(
            self._adw.payload_storage_path,
            self._adw.aggr_data,
            existing=False,
        )
        self.addCleanup(
            lambda: self._adw.payload_storage.close()
            if self._adw.payload_storage is not None else None
        )
        self._adw._events_per_batch = 0

    def _store_state(self, method):
        with self._adw.ensuring_finally_freeing_resources():
            self._adw.dirty.set()
            method(self._adw)
            self._adw.dirty.unset()

    def _live_payload_handles(self):
        return sorted(
            iter_deduplicated(
                group.payload_handle
                for source in self._adw.aggr_data.sources.values()
                for group in source.iter_all_aggregation_groups()
            ),
            key=lambda handle: handle.offset,
        )

    def _get_group(self, source, group_key):
        return next(
            group for group in self._adw.aggr_data.sources[source].iter_all_aggregation_groups()
            if group._group_key == group_key
        )

    def _remove_group(self, source, group_key):
        source_data = self._adw.aggr_data.sources[source]
        source_data._aggregation_groups._discard(self._get_group(source, group_key))

    @foreach(
        param(state_storing_method=AggregatorDataManager.store_and_maintain_state),
        param(state_storing_method=AggregatorDataManager.only_store_state),
    )
    def test_store_and_restore_state_focusing_on_aggregator_data_file(
        self, state_storing_method,
    ):
        self.patch(
            'n6datapipeline.aggregator.AggregationGroup',
            _InstrumentedAggregationGroup,
        )
        message = {
            "id": "c4ca4238a0b923820dcc509a6f75852b",
            "source": self.tested_source,
            "_group": "group1",
            "time": "2017-06-01 22:10:00",
        }
        expected_stored_message = message.copy()

        self._adw.process_new_message(message)
        self.assertFalse(self.sample_aggr_data_path.exists())

        self._store_state(state_storing_method)

        self.assertTrue(self.sample_aggr_data_path.is_file())
        self.assertIsNone(self._adw.aggr_data)
        self.assertIsNone(self._adw.payload_storage)
        self._adw.restore_state()
        self.assertIsInstance(self._adw.aggr_data, AggregatorData)
        self.assertIsInstance(self._adw.payload_storage, PayloadStorage)
        [group] = self._adw.aggr_data.sources[self.tested_source].iter_all_aggregation_groups()
        self.assertEqual(group.count, 1)
        self.assertEqual(group._initial_payload, expected_stored_message)
        self.assertEqual(group.payload_handle.load(), expected_stored_message)

        # assert the exception is being raised when trying
        # to store the state, but cannot write to the path
        self.sample_aggr_data_path.unlink()
        self.sample_aggr_data_path.mkdir()
        with self.assertRaises(IsADirectoryError):
            self._store_state(state_storing_method)

        self._adw.aggr_data = None
        self._adw.payload_storage = None

        # assert the warning is being logged when trying
        # to restore the state from a non-existent file
        self.sample_aggr_data_path.rmdir()
        with self.assertLogs(level='WARNING') as patched_logger:
            self._adw.restore_state()
        self.assertEqual(patched_logger.output, [
            f"WARNING:n6datapipeline.aggregator:Some of the aggregator state files "
            f"do not exist (FileNotFoundError: [Errno 2] No such "
            f"file or directory: {str(self.sample_aggr_data_path)!a}). "
            f"Discarding everything and initializing a new empty state..."
        ])

    def test_store_maintain_and_restore_state_compacts_only_dead_payloads_across_sources(self):
        self.patch(
            'n6datapipeline.aggregator.AggregationGroup',
            _InstrumentedAggregationGroup,
        )
        messages = [
            {
                "id": f"{event_id:032x}",
                "source": source,
                "_group": group_key,
                "time": event_time,
            }
            for event_id, (source, group_key, event_time) in enumerate([
                (self.tested_source, 'group_1', '2025-07-14 03:16:11'),
                (self.tested_source, 'group_1', '2025-07-14 03:16:21'),
                (self.tested_source, 'group_2', '2025-07-14 03:17:11'),
                (self.tested_source, 'group_3', '2025-07-14 03:18:11'),
                (self.tested_source, 'group_4', '2025-07-14 03:19:11'),
                (self.tested_source, 'group_5', '2025-07-14 03:20:11'),
                (self.other_source, 'other_group_1', '2025-07-14 04:16:11'),
                (self.other_source, 'other_group_2', '2025-07-14 04:17:11'),
            ], start=1)
        ]
        for message in messages:
            self._adw.process_new_message(message)

        self.assertEqual(len(self._live_payload_handles()), 7)
        self._store_state(AggregatorDataManager.store_and_maintain_state)
        self._adw.restore_state()
        self.assertEqual(len(self._live_payload_handles()), 7)
        self.assertEqual(self._get_group(self.tested_source, 'group_1').count, 2)
        for handle, message in zip(self._live_payload_handles(), [
            messages[0], messages[2], messages[3], messages[4], messages[5],
            messages[6], messages[7],
        ]):
            self.assertEqual(handle.load(), message)

        discarded_handle = self._get_group(self.tested_source, 'group_4').payload_handle
        self._remove_group(self.tested_source, 'group_4')
        self._remove_group(self.other_source, 'other_group_1')
        self.assertEqual(len(self._live_payload_handles()), 5)
        self.assertEqual(discarded_handle.load(), messages[4])
        self._store_state(AggregatorDataManager.store_and_maintain_state)
        self._adw.restore_state()
        self.assertEqual(len(self._live_payload_handles()), 5)
        self.assertEqual(
            [handle.load() for handle in self._live_payload_handles()],
            [messages[0], messages[2], messages[3], messages[5], messages[7]],
        )

        self._remove_group(self.tested_source, 'group_2')
        self._remove_group(self.tested_source, 'group_3')
        self._store_state(AggregatorDataManager.store_and_maintain_state)
        self._adw.restore_state()
        self.assertEqual(len(self._live_payload_handles()), 3)
        self.assertEqual(
            [handle.load() for handle in self._live_payload_handles()],
            [messages[0], messages[5], messages[7]],
        )

        self._remove_group(self.tested_source, 'group_1')
        self._store_state(AggregatorDataManager.only_store_state)
        self._adw.restore_state()
        remaining_handles = self._live_payload_handles()
        self.assertEqual(
            [handle.load() for handle in remaining_handles],
            [messages[5], messages[7]],
        )
        self.assertGreater(remaining_handles[0].offset, 0)
        self.assertGreater(remaining_handles[1].offset, remaining_handles[0].offset)
        self._store_state(AggregatorDataManager.store_and_maintain_state)
        self._adw.restore_state()
        remaining_handles = self._live_payload_handles()
        self.assertEqual(
            [handle.load() for handle in remaining_handles],
            [messages[5], messages[7]],
        )
        self.assertEqual(remaining_handles[0].offset, 0)
        self.assertGreater(remaining_handles[1].offset, 0)

        self._remove_group(self.tested_source, 'group_5')
        self._store_state(AggregatorDataManager.only_store_state)
        self._adw.restore_state()
        [remaining_handle] = self._live_payload_handles()
        self.assertEqual(remaining_handle.load(), messages[7])
        self.assertGreater(remaining_handle.offset, 0)
        self._remove_group(self.other_source, 'other_group_2')
        self._store_state(AggregatorDataManager.only_store_state)
        self._adw.restore_state()
        self.assertFalse(self._live_payload_handles())
        self.assertGreater(self._adw.payload_storage_path.stat().st_size, 0)
        self._store_state(AggregatorDataManager.store_and_maintain_state)
        self._adw.restore_state()
        self.assertFalse(self._live_payload_handles())
        self.assertEqual(self._adw.payload_storage_path.stat().st_size, 0)

    def test_manager_flushes_only_inactive_sources_after_timeout(self):
        inactive = self._adw.aggr_data.get_or_create_sourcedata(self.tested_source)
        inactive.process_event(_event(
            1, 'A', '2026-01-01 00:00:00', self.tested_source,
        ))
        inactive.process_event(_event(
            2, 'A', '2026-01-01 00:00:01', self.tested_source,
        ))
        inactive._last_active = datetime.datetime.utcnow() - datetime.timedelta(days=2)
        inactive_deadline_before_flush = inactive.get_inactivity_deadline()

        active = self._adw.aggr_data.get_or_create_sourcedata(self.other_source)
        active.process_event(_event(
            3, 'B', '2026-01-02 00:00:00', self.other_source,
        ))
        active.process_event(_event(
            4, 'B', '2026-01-02 00:00:01', self.other_source,
        ))
        active._last_active = datetime.datetime.utcnow()

        generated = list(self._adw.generate_suppressed_events_after_timeout())

        self.assertEqual([(event['id'], event['count']) for event in generated], [
            ('00000000000000000000000000000001', 2),
        ])
        self.assertEqual(self._adw.aggr_data.dispensable_payloads_count, 1)
        self.assertEqual(list(inactive.iter_all_aggregation_groups()), [])
        self.assertIsNone(inactive._tracked_time)
        self.assertGreater(inactive.get_inactivity_deadline(), inactive_deadline_before_flush)
        [retained] = active.iter_all_aggregation_groups()
        self.assertEqual((retained._group_key, retained.count), ('B', 2))
        self.assertEqual(retained.first, datetime.datetime(2026, 1, 2))
        self.assertEqual(active._tracked_time, datetime.datetime(2026, 1, 2, 0, 0, 1))
        self.assertGreater(active.get_inactivity_deadline(), datetime.datetime.utcnow())

    def test_manager_uses_source_specific_out_of_order_tolerance(self):
        config = aggregator_config_cv.get()
        config['time_tolerance_per_source'] = {
            self.tested_source: datetime.timedelta(minutes=20),
        }

        self.assertTrue(self._adw.process_new_message(_event(
            1, 'A', '2026-01-01 10:00:00', self.tested_source,
        )))
        self.assertTrue(self._adw.process_new_message(_event(
            2, 'B', '2026-01-01 09:40:00', self.tested_source,
        )))
        with self.assertRaisesRegex(n6QueueProcessingException, 'Event too old'):
            self._adw.process_new_message(_event(
                3, 'B', '2026-01-01 09:39:59', self.tested_source,
            ))

        groups = list(
            self._adw.aggr_data.sources[self.tested_source]
            .iter_all_aggregation_groups()
        )
        self.assertEqual(
            [(group._group_key, group.count) for group in groups],
            [('B', 1), ('A', 1)],
        )


class TestAggregatorData(unittest.TestCase):

    sample_source = "testprovider.testchannel"
    sample_other_source = "otherprovider.otherchannel"
    sample_group_key = "group1"

    def setUp(self):
        _bind_aggregation_config(self)
        self._payload_storage = PayloadStorage._make_for_tests()
        self.addCleanup(self._payload_storage.close)
        self._aggregator_data = AggregatorData()
        self._sample_source_data = self._aggregator_data.get_or_create_sourcedata(
            self.sample_source,
        )
        self._sample_source_data.process_event(_event(
            1, self.sample_group_key, '2017-06-02 12:00:00', self.sample_source,
        ))

    def test_create_new_source_data(self):
        source_data = self._aggregator_data.get_or_create_sourcedata(
            self.sample_other_source,
        )

        self.assertIsInstance(source_data, SourceData)
        self.assertIsNone(source_data._tracked_time)
        self.assertIsNone(source_data._last_active)
        self.assertEqual(list(source_data.iter_all_aggregation_groups()), [])
        self.assertIs(source_data, self._aggregator_data.sources[self.sample_other_source])

    def test_get_existing_source_data(self):
        source_data = self._aggregator_data.get_or_create_sourcedata(self.sample_source)

        self.assertIsInstance(source_data, SourceData)
        self.assertEqual(source_data._tracked_time, datetime.datetime(2017, 6, 2, 12))
        self.assertIsNone(source_data._last_active)
        [group] = source_data.iter_all_aggregation_groups()
        self.assertEqual(group._group_key, self.sample_group_key)
        self.assertEqual(group.count, 1)
        self.assertIs(source_data, self._aggregator_data.sources[self.sample_source])


def _event(event_id, group_key, time, source):
    return {
        'id': f'{event_id:032x}',
        'source': source,
        '_group': group_key,
        'time': time,
    }

def _bind_aggregation_config(test_case):
    sample_time_tolerance = getattr(test_case, 'sample_time_tolerance', 600)
    sample_time_tolerance_per_source = getattr(
        test_case, 'sample_time_tolerance_per_source', {},
    )
    config_token = aggregator_config_cv.set(ConfigSection(
        "aggregator",
        {
            "time_tolerance": datetime.timedelta(seconds=sample_time_tolerance),
            "aggregation_period_per_source": {},
            "time_tolerance_per_source": {
                source: datetime.timedelta(seconds=seconds)
                for source, seconds in sample_time_tolerance_per_source.items()
            },
            "aggregation_period": datetime.timedelta(hours=12),
            "max_source_held_groups": 0,
        },
    ))
    test_case.addCleanup(aggregator_config_cv.reset, config_token)
