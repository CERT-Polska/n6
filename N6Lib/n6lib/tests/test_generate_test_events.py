# Copyright (c) 2016-2026 NASK. All rights reserved.

import copy
import datetime as dt

import pytest

from n6lib.config import ConfigSection
from n6lib.generate_test_events import (
    NoEventForTheseParamsError,
    RandomEvent,
)
from n6lib.typing_helpers import AccessZone
from n6sdk.addr_helpers import IPv4Container


# TODO: more comprehensive tests...


#
# Auxiliary constants and fixtures
#


_SIMPLE_CONFIG = {
    "possible_event_attributes": ["name", "source", "restriction", "confidence", "category",
                                  "time", "url", "fqdn", "address", "proto", "sport", "dport",
                                  "dip", "id", "rid", "client", "replaces", "status", "md5",
                                  "origin", "sha1", "sha256", "target", "modified", "expires",
                                  "ignored"],
    "required_event_attributes": ["id", "rid", "source", "restriction", "confidence", "category",
                                  "time"],
    "dip_categories": ["bots", "cnc", "dos-attacker", "scanning", "other"],
    "port_attributes": ["sport", "dport"],
    "md5_attributes": ["id", "rid", "replaces", "md5"],
    "possible_cc_in_address": ["PL", "US", "DE", "CA", "FR", "UK"],
    "possible_fqdn": ["www.example.com", "example.net"],
    "possible_url": ["http://example.com/index.html", "http://www.example.io/home.html"],
    "possible_name": ["test event"],
    "possible_source": ["source.one", "another.source", "yet.another-source"],
    "possible_restriction": ["public", "need-to-know"],
    "possible_target": ["Example Ltd.", "Random Co"],
    "possible_client": ["test.client1", "test.client2"],
    "seconds_max": 180000,
    "expires_days_max": 8,
    "random_ips_max": 5,
}
_FQDN_FROM_POSSIBLE_URL = ["example.com", "www.example.io"]


@pytest.fixture
def config():
    return ConfigSection(
        'some_config_section',
        copy.deepcopy(_SIMPLE_CONFIG),
    )


@pytest.fixture(autouse=True)
def _patch_config_mixin(monkeypatch, config):
    monkeypatch.setattr(
        'n6lib.generate_test_events.ConfigMixin.get_config_section',
        lambda *_, **__: config,
    )


#
# Actual tests
#


class TestConfigAndEventAttributes:

    def test_with_config_loading(self, config):
        instance = RandomEvent()
        for attr in config['required_event_attributes']:
            assert attr in instance.event

    def test_with_ready_config(self, config):
        instance = RandomEvent(ready_config=config)
        for attr in config['required_event_attributes']:
            assert attr in instance.event


class TestParamsAndEventAttributes:

    # * Class-local auxiliary constants:

    _STANDARD_PARAMS = {
        'name': ['Testing name', 'Testing name2'],
        'source': ['testevents.testchannel', 'testevents.testchannel2'],
        'restriction': ['public', 'internal'],
        'confidence': ['medium', 'high'],
        'sport': [8353, 8354],
        'dport': [6362, 6463],
        'id': ['d41d8cd98f00b204e9800998ecf8427e', 'bd155b858cc3e76131e3a580480f66cb'],
        'rid': ['48c3b7df32017d7ba6b00c7ae1d33ee6', '4290b1ed5b6fcceef044a3444e1af155'],
        'client': ['testclient', 'testclient2'],
        'ignored': ['False'],
        'replaces': ['eb81460b901a9358df8dd2897fc862a4', '19e342ca7281b2ae296fb868ad17d8c9'],
        'status': ['active', 'expired'],
        'md5': ['6aef738be9d369031b054ebc5235e735', '30d2a232918bc77e21010998b5501e05'],
        'origin': ['darknet', 'honeypot'],
        'sha1': ['02346807a6013599e62044978131068d893fc36e',
                 '8826c5a01fd04759431004ef30c755c280949e8e'],
        'sha256': ['9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08',
                   '60303ae22b998861bce3b28f33eec1be758a213c86c93c076dbe9f558c11c752'],
        'target': ['test target1', 'test target2'],
    }

    _NON_DIP_PARAMS = {
        'url': ['http://www.testdomain.io/test.html', 'http://www.testdomain.io/test2.html'],
        'fqdn': ['www.testdomain.io', 'www.testdomain2.io'],
    }

    _DIP_PARAMS = {
        'proto': ['tcp', 'udp'],
    }

    _SPECIAL_PARAMS = {
        'time.min': [dt.datetime(2016, 1, 2, 0, 20, 11, 111234)],
        'time.max': [dt.datetime(2016, 6, 10, 14, 15, 11, 230530)],
        'modified.min': [dt.datetime(2016, 1, 2, 0, 20, 11, 111234)],
        'modified.until': [dt.datetime(2016, 7, 1, 1, 1, 1, 230530)],
        'ip': [
            '1.0.0.1',
            '64.0.0.1',
            '127.0.0.1',
            '127.0.0.2',
            '127.0.0.3',
        ],
        'ip.not': ['127.0.0.3'],
        'ip.net': [('64.0.0.0', 2), ('128.0.0.0', 2)],
        'ip.net.not': [('64.0.0.0', 3)],
        'cc': ['PL', 'EN'],
        'asn': [1234, 4321],
    }


    # * Actual tests:

    @pytest.mark.parametrize(
        ('category_values', 'category_specific_params'),
        [
            (['flow', 'scam'], _NON_DIP_PARAMS),
            (['bots', 'cnc'], _DIP_PARAMS),
        ],
    )
    def test_many_params(
        self, category_values, category_specific_params,
    ):
        params = {
            **self._STANDARD_PARAMS,
            **self._SPECIAL_PARAMS,
            'category': category_values,
            **category_specific_params,
        }

        event = RandomEvent(params=params).event

        assert isinstance(event, dict)
        self._assert_requested_attributes(event, params)
        self._assert_time_and_modified(event, params)


    @pytest.mark.parametrize(
        'specific_params',
        [
            {'asn': [1234, 7654321, 3333]},
            {'cc': ['DE', 'UK']},
            {'asn': [4321, 1234567], 'cc': ['PL', 'EN']},
        ],
    )
    def test_ip_asn_cc_params_affect_address(self, specific_params):
        expected_addr_keys = {'ip'} | specific_params.keys()
        params = {
            'ip': ['127.0.0.1', '2.2.2.2'],
            **specific_params,
        }

        event = RandomEvent(params=params).event

        assert isinstance(event, dict)
        assert isinstance(event['address'], list)
        assert event['address']
        for addr in event['address']:
            assert isinstance(addr, dict)
            for key in expected_addr_keys:
                assert addr[key] in params[key]
        self._assert_requested_attributes(event, params)
        self._assert_time_and_modified(event, params)


    @pytest.mark.parametrize(
        ('attr', 'sub', 'possible_values'),
        [
            (
                'url',
                'index',
                _SIMPLE_CONFIG['possible_url'],
            ),
            (
                'fqdn',
                'ample',
                [
                    *_SIMPLE_CONFIG['possible_fqdn'],
                    *_FQDN_FROM_POSSIBLE_URL
                ],
            ),
        ],
    )
    def test_subs(self, attr, sub, possible_values):
        params = {
            f'{attr}.sub': [sub],
            'category': ['flow', 'scam'],
        }

        event = RandomEvent(params=params).event

        assert isinstance(event, dict)
        assert event[attr] in possible_values
        assert sub in event[attr]
        self._assert_requested_attributes(event, params)
        self._assert_time_and_modified(event, params)


    @pytest.mark.parametrize(
        'params',
        [
            {'fqdn.sub': ['__NON_MATCHING_SUBSTRING__']},
            {'url.sub': ['__NON_MATCHING_SUBSTRING__']},
            {'name.sub': ['__NON_MATCHING_SUBSTRING__']},
        ],
    )
    def test_non_matching_subs_raise(self, params):
        if params.keys() & {'fqdn.sub', 'url.sub'}:
            params['category'] = ['flow', 'scam']

        with pytest.raises(NoEventForTheseParamsError):
            RandomEvent(params=params)


    @pytest.mark.parametrize(
        'params',
        [
            {'ip': ['1.1.1.1'], 'ip.not': ['1.1.1.1']},
            {'ip': ['1.1.1.1'], 'ip.not': ['1.1.1.1', '2.2.2.2']},
            {'ip': ['1.1.1.1'], 'ip.net': [('2.2.2.0', 24)]},
            {'ip': ['1.1.1.1'], 'ip.net.not': [('1.1.1.0', 24)]},
            {'ip.net': [('1.1.1.0', 31)], 'ip.not': ['1.1.1.0', '1.1.1.1']},
            {'ip.net': [('1.1.1.0', 24)], 'ip.net.not': [('1.1.1.0', 24)]},
            {
                'ip': ['1.1.1.1', '2.2.2.2'],
                'ip.net.not': [('1.1.1.0', 31), ('2.2.2.2', 30)],
            },
            {
                'ip.net': [('1.1.1.0', 24), ('1.1.222.0', 24)],
                'ip.net.not': [('1.1.0.0', 16)],
            },
            {
                'ip': ['1.1.1.1', '3.3.3.3', '4.4.4.4'],
                'ip.not': ['1.1.1.1', '2.2.2.1', '2.2.2.2', '2.2.2.3', '2.2.2.4'],
                'ip.net': [('4.4.4.0', 24), ('2.2.2.2', 31)],
                'ip.net.not': [('4.4.0.0', 16), ('3.3.3.0', 24), ('2.2.2.4', 32)],
            },
            {'fqdn': ['www.example.com'], 'fqdn.sub': ['123']},
            {'url': ['http://www.example.com'], 'url.sub': ['123']},
            {'name': ['example', 'sample', 'ample'], 'name.sub': ['123']},
        ],
    )
    def test_contradictory_constraints_raise(self, params):
        if params.keys() & {'fqdn', 'fqdn.sub', 'url', 'url.sub'}:
            params['category'] = ['flow', 'scam']

        with pytest.raises(NoEventForTheseParamsError):
            RandomEvent(params=params)


    @pytest.mark.parametrize(
        'params',
        [
            {'category': ['bots'], 'fqdn': ['www.example.com']},
            {'category': ['flow'], 'proto': ['tcp']},
        ],
    )
    def test_unsatisfiable_category_constraints_raise(self, params):
        with pytest.raises(NoEventForTheseParamsError):
            RandomEvent(params=params)


    # * Class-local helpers:

    @staticmethod
    def _assert_requested_attributes(event, params):
        for name, values in params.items():
            if name.startswith('opt.'):
                pass
            elif name.endswith('.min'):
                attr = name.removesuffix('.min')
                [val] = values
                assert event[attr] >= val
            elif name.endswith('.max'):
                attr = name.removesuffix('.max')
                [val] = values
                assert event[attr] <= val
            elif name.endswith('.until'):
                attr = name.removesuffix('.until')
                [val] = values
                assert event[attr] < val
            elif name in ('ip', 'asn', 'cc'):
                key = name
                assert any(
                    addr[key] in values
                    for addr in event['address']
                )
            elif name in ('ip.not', 'asn.not', 'cc.not'):
                key = name.removesuffix('.not')
                assert not any(
                    addr[key] in values
                    for addr in event['address']
                )
            elif name == 'ip.net':
                ip_ranges = IPv4Container(*values)
                assert any(
                    addr['ip'] in ip_ranges
                    for addr in event['address']
                )
            elif name == 'ip.net.not':
                ip_ranges = IPv4Container(*values)
                assert not any(
                    addr['ip'] in ip_ranges
                    for addr in event['address']
                )
            elif name.endswith('.sub'):
                attr = name.removesuffix('.sub')
                assert any(
                    val in event[attr]
                    for val in values
                )
            elif name.endswith('.sub.not'):
                attr = name.removesuffix('.sub.not')
                assert not any(
                    val in event[attr]
                    for val in values
                )
            elif name.endswith('.not'):
                attr = name.removesuffix('.not')
                assert not attr.endswith(('.min', '.max', '.until'))
                attr_val = event[attr]
                if isinstance(attr_val, list):
                    assert not any(
                        val in attr_val
                        for val in values
                    )
                else:
                    assert not any(
                        val == attr_val
                        for val in values
                    )
            else:
                attr_val = event[name]
                if isinstance(attr_val, list):
                    assert any(
                        val in attr_val
                        for val in values
                    )
                else:
                    assert any(
                        val == attr_val
                        for val in values
                    )

    @staticmethod
    def _assert_time_and_modified(event, params):
        assert isinstance(event['time'], dt.datetime)
        if 'modified' in event:
            assert isinstance(event['modified'], dt.datetime)
            if all((name not in params) or params[name][0] >= event['time']
                   for name in ['modified.until', 'modified.max', 'modified.min']):
                assert event['modified'] >= event['time']


class TestClientAndAccessZone:

    # * Class-local auxiliary constant:

    _CLIENT_ID = 'test_client'


    # * Actual tests:

    def test_inside_zone(self):
        event = RandomEvent(
            access_zone='inside',
            client_id=self._CLIENT_ID,
        ).event

        assert 'client' in event
        assert event['client'] == [self._CLIENT_ID]


    @pytest.mark.parametrize('access_zone', ['inside', 'threats', 'search'])
    def test_client_from_params(self, access_zone: AccessZone):
        params = {'client': ['test_client1', 'test_client2']}

        event = RandomEvent(
            params=params,
            access_zone=access_zone,
            client_id=self._CLIENT_ID,
        ).event

        assert 'client' in event
        client_attr = event['client']
        if access_zone == 'inside':
            # In reality, `client` param should *never* be provided in
            # this case, but let us test the following behavior anyway.
            assert client_attr == [self._CLIENT_ID]
        else:
            assert all(client in params['client'] for client in client_attr)


class TestGenerateMultipleEventData:

    # * Class-local auxiliary constant:

    _NUM_OF_EVENTS = [0, 1, 2, 3, 20]


    # * Actual tests:

    @pytest.mark.parametrize('num_of_events', _NUM_OF_EVENTS)
    def test_full_success(self, num_of_events):
        yielded_events = list(
            RandomEvent.generate_multiple_event_data(num_of_events),
        )

        assert len(yielded_events) == num_of_events
        assert all(isinstance(event, dict) for event in yielded_events)
        yielded_event_times = [
            event['time'] for event in yielded_events
        ]
        assert yielded_event_times == sorted(yielded_event_times, reverse=True)


    # @pytest.mark.parametrize('num_of_events', _NUM_OF_EVENTS)
    # def test_some_events_not_matching_params(self, num_of_events, params):
    #     TODO
