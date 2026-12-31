# Copyright (c) 2020-2026 NASK. All rights reserved.

import pathlib
from unittest.mock import (
    ANY,
    call,
    sentinel,
)
from unittest_expander import (
    expand,
    foreach,
    param,
    paramseq,
)

from n6datasources.collectors.cert_pl import CertPlShieldCollector
from n6datasources.tests.collectors._collector_test_helpers import BaseCollectorTestCase
from n6lib.config import ConfigError


@expand
class TestCertPlShieldCollector(BaseCollectorTestCase):

    COLLECTOR_CLASS = CertPlShieldCollector

    EXAMPLE_ORIG_DATA = (
        b'invalid\trow\twhich\tshould\tbe\tskipped\n'
        b'6\texample_6.com\t2020-06-03T14:00:00+00:00\n'
        b'5\texample_5.com\t2020-06-03T13:00:00+00:00\n'
        b'4\texample_4.com\t2020-06-03T12:00:00+00:00\n'
        b'3\texample_3.com\t2020-06-02T13:00:00+00:00\n'
        b'2\texample_2.com\t2020-06-01T14:00:00+00:00\n'
        b'1\texample_1.com\t2020-06-01T13:00:00+00:00'
    ),

    EXPECTED_PROP_KWARGS = {
        'timestamp': ANY,
        'message_id': ANY,
        'type': 'file',
        'content_type': 'text/csv',
        'headers': {},
    }

    def _perform_test(self,
                      config_content,
                      initial_state,
                      orig_data,
                      expected_publish_output_calls,
                      expected_saved_state,
                      label,                # arg (added by @foreach) irrelevant here
                      context_targets,      # arg (added by @foreach) irrelevant here
                      expecting_config_error=False):

        def prepare_orig_data():
            return b"".join(orig_data)

        if expecting_config_error:
            with self.assertRaises(ConfigError):
                collector = self.prepare_collector(self.COLLECTOR_CLASS,
                                                   config_content=config_content,
                                                   initial_state=initial_state)

        else:
            collector = self.prepare_collector(self.COLLECTOR_CLASS,
                                               config_content=config_content,
                                               initial_state=initial_state)
            collector.obtain_orig_data = prepare_orig_data
            collector.run_collection()

        self.assertEqual(self.publish_output_mock.mock_calls, expected_publish_output_calls)
        self.assertEqual(self.saved_state, expected_saved_state)

    @paramseq
    def cases(cls):
        yield param(
            config_content='''
                [CertPlShieldCollector]
                download_retries=3
            ''',
            initial_state={
                'newest_row_time': '2020-06-03 12:00:00',
                'newest_rows': {
                    '3\texample_3.com\t2020-06-03T12:00:00',
                },
            },
            orig_data=cls.EXAMPLE_ORIG_DATA,
            expected_publish_output_calls=[
                call(
                    # routing_key
                    'cert-pl.shield.202505',

                    # body
                    (
                        b'4\texample_4.com\t2020-06-03T12:00:00+00:00\n'
                        b'5\texample_5.com\t2020-06-03T13:00:00+00:00\n'
                        b'6\texample_6.com\t2020-06-03T14:00:00+00:00'
                    ),

                    # prop_kwargs
                    cls.EXPECTED_PROP_KWARGS,
                ),
            ],
            expected_saved_state={
                'newest_row_time': '2020-06-03 14:00:00',
                'newest_rows': {
                    '6\texample_6.com\t2020-06-03T14:00:00+00:00'
                },
                'rows_count': 6
            },
        )

        yield param(
            config_content='''
                [CertPlShieldCollector]
                download_retries=3
           ''',
            initial_state=sentinel.NO_STATE,
            orig_data=cls.EXAMPLE_ORIG_DATA,
            expected_publish_output_calls=[
                call(
                    # routing_key
                    'cert-pl.shield.202505',

                    # body
                    (
                        b'1\texample_1.com\t2020-06-01T13:00:00+00:00\n'
                        b'2\texample_2.com\t2020-06-01T14:00:00+00:00\n'
                        b'3\texample_3.com\t2020-06-02T13:00:00+00:00\n'
                        b'4\texample_4.com\t2020-06-03T12:00:00+00:00\n'
                        b'5\texample_5.com\t2020-06-03T13:00:00+00:00\n'
                        b'6\texample_6.com\t2020-06-03T14:00:00+00:00'
                    ),

                    # prop_kwargs
                    cls.EXPECTED_PROP_KWARGS,
                ),
            ],
            expected_saved_state={
                'newest_row_time': '2020-06-03 14:00:00',
                'newest_rows': {
                    '6\texample_6.com\t2020-06-03T14:00:00+00:00'
                },
                'rows_count': 6
            },
        )

        # The `url` option is set,
        # we expect a `ConfigError` to be raised
        # - this option should not be used
        yield param(
            config_content='''
                [CertPlShieldCollector]
                url='https://example.org'
                download_retries=3
           ''',
            initial_state=sentinel.NO_STATE,
            orig_data=cls.EXAMPLE_ORIG_DATA,
            expected_publish_output_calls=[],
            expected_saved_state=sentinel.NO_STATE,
            expecting_config_error=True,
        )

        # The `row_count_mismatch_is_fatal` option is set,
        # we expect a `ConfigError` to be raised
        # - this option should not be used
        yield param(
            config_content='''
                [CertPlShieldCollector]
                row_count_mismatch_is_fatal = True
                download_retries=3
           ''',
            initial_state=sentinel.NO_STATE,
            orig_data=cls.EXAMPLE_ORIG_DATA,
            expected_publish_output_calls=[],
            expected_saved_state=sentinel.NO_STATE,
            expecting_config_error=True,
        )

    @foreach(cases)
    def test(self, **kwargs):
        self._perform_test(**kwargs)


    @foreach(
        param(
            # No customizations.
            config_content='''
                [CertPlShieldCollector]
            ''',
            expected_effective_config={
                'base_request_headers': {},
                'download_retries': 3,
                'download_timeout': (12.1, 25),
                'heartbeat_interval': 60,
                'state_dir': pathlib.Path('~/.n6state').expanduser(),
                'custom_url': '',
                'url': 'https://hole.cert.pl/domains/v2/domains.csv',
                'row_count_mismatch_is_fatal': False,
            },
        ),
        param(
            # No customizations, except for `custom_url`.
            config_content='''
                [CertPlShieldCollector]
                custom_url = http://localhost:12345/here/but/what
            ''',
            expected_effective_config={
                'base_request_headers': {},
                'download_retries': 3,
                'download_timeout': (12.1, 25),
                'heartbeat_interval': 60,
                'state_dir': pathlib.Path('~/.n6state').expanduser(),
                'custom_url': 'http://localhost:12345/here/but/what',
                'url': 'http://localhost:12345/here/but/what',  # <- Note this
                'row_count_mismatch_is_fatal': False,
            },
        ),
        param(
            # Full customization.
            config_content='''
                [CertPlShieldCollector]
                base_request_headers = {'X-Foo': 'Bar'}
                download_retries = 42
                download_timeout = 3.14
                heartbeat_interval = 44
                state_dir = /home/dataman/.my-fancy-state-dir
                custom_url = http://localhost:12345/here/but/what
            ''',
            expected_effective_config={
                'base_request_headers': {'X-Foo': 'Bar'},
                'download_retries': 42,
                'download_timeout': 3.14,
                'heartbeat_interval': 44,
                'state_dir': pathlib.Path('/home/dataman/.my-fancy-state-dir'),
                'custom_url': 'http://localhost:12345/here/but/what',
                'url': 'http://localhost:12345/here/but/what',  # <- Note this
                'row_count_mismatch_is_fatal': False,
            },
        ),
    )
    def test_effective_config(self, config_content, expected_effective_config):
        collector = self.prepare_collector(self.COLLECTOR_CLASS,
                                           config_content=config_content)
        assert collector.config == expected_effective_config
