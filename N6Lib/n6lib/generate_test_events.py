# Copyright (c) 2013-2026 NASK. All rights reserved.

from __future__ import annotations

import copy
import datetime as dt
import functools
import hashlib
import random
import urllib.parse
from collections.abc import (
    Container,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from typing import (
    Any,
    Literal,
)

from n6lib.class_helpers import attr_required
from n6lib.common_helpers import (
    DOMAIN_ASCII_LOWERCASE_STRICT_REGEX,
    ascii_str,
    ip_network_tuple_to_min_max_ip,
    ip_int_to_str,
    ip_str_to_int,
)
from n6lib.config import (
    ConfigError,
    ConfigMixin,
    ConfigSection,
    combined_config_spec,
)
from n6lib.const import (
    CATEGORY_ENUMS,
    CONFIDENCE_ENUMS,
    LACK_OF_IPv4_PLACEHOLDER_AS_INT,
    ORIGIN_ENUMS,
    PROTO_ENUMS,
    STATUS_ENUMS,
)
from n6lib.data_spec.fields import ASNFieldForN6
from n6lib.data_spec.typing_helpers import (
    ParamsDict,
    ResultDict,
)
from n6lib.datetime_helpers import (
    TIME_DELTA_ONE_MICROSECOND,
    DateTimeRange,
    datetime_utc_normalize,
)
from n6lib.log_helpers import get_logger
from n6lib.typing_helpers import (
    AccessZone,
    T,
)


LOGGER = get_logger(__name__)


class NoEventForTheseParamsError(Exception):
    """
    Exception raised when no event matching the request parameters
    can be created.
    """


class AttributeCreationError(Exception):
    """
    Exception raised when no way of creating an attribute could
    be found.
    """


class RandomEventGeneratorConfigMixin(ConfigMixin):

    # This attribute *must* be set in concrete
    # subclasses to a config section name.
    generator_config_section: str

    # This attribute *may* (but does not need to)
    # be extended in subclasses by overriding it
    # with another `combined_config_spec(...)`.
    config_spec_pattern: str = combined_config_spec('''
        [{generator_config_section}]

        possible_event_attributes :: list_of_str
        required_event_attributes :: list_of_str
        dip_categories :: list_of_str
        port_attributes :: list_of_str
        md5_attributes :: list_of_str

        possible_cc_in_address :: list_of_str
        possible_client :: list_of_str
        possible_fqdn :: list_of_str
        possible_url :: list_of_str
        possible_name :: list_of_str
        possible_source :: list_of_str
        possible_restriction :: list_of_str
        possible_target :: list_of_str

        seconds_max = 180000 :: int
        expires_days_max = 8 :: int
        random_ips_max = 5 :: int
    ''')

    @attr_required('generator_config_section', 'config_spec_pattern')
    def obtain_config(self, settings: Mapping | None = None) -> ConfigSection:
        return self.get_config_section(
            settings,
            generator_config_section=self.generator_config_section)


class RandomEvent(RandomEventGeneratorConfigMixin):

    """
    A class used to generate random events.

    An instance contains one generated event. There is a class method,
    `generate_multiple_event_data()`, that helps to create many events.

    To create a new event attribute, first its name should be added
    to the 'possible_event_attributes' list in config. Next step can
    be done in several ways:

    * By creating a method, named like the new event attribute with
    the prefix same as it is set in `_GETTER_PREFIX`, individually
    handling the generation of the attribute.

    * By adding a new instance (or a class) attribute, named like the
    new event attribute, with the prefix set in
    `_POSSIBLE_VALS_PREFIX`, containing a list of possible values.
    Event will include randomly chosen value from the list.

    * By adding the attribute's name to the `port_attributes` list in
     the config, if it is a port number, or the `md5_attributes` list,
     if it is an MD5 hash value. A proper value will be returned
     for this kind of attribute.

    In last two cases, values in `_params`, if available, have
    always a priority.

    If there is no method to handle the attribute, but its name
    is in `possible_event_attributes`, attribute's value still
    will be searched for in the `_params` attribute.

    By default, it is randomly decided whether an attribute will be
    included in an event. To force the inclusion of the attribute,
    add it to the `required_event_attributes` list in the config.
    """

    generator_config_section = 'generator_rest_api'

    _GETTER_PREFIX = '_get_'
    _POSSIBLE_VALS_PREFIX = '_possible_'

    @classmethod
    def generate_multiple_event_data(cls,
                                     num_of_events: int,
                                     *,
                                     settings: Mapping | None = None,
                                     ready_config: ConfigSection | None = None,
                                     access_zone: AccessZone | None = None,
                                     client_id: str | None = None,
                                     params: ParamsDict | None = None,
                                     **kwargs) -> Iterator[ResultDict]:
        """
        Generate a given number of random events.

        Args/kwargs:
            `num_of_events` (obligatory):
                A number of random events to (try to) generate. The
                actual number of generated events may be smaller, even
                zero, if the creation of (some) events fails with an
                `NoEventForTheseParamsError` (which is always swallowed
                by this method).

        Kwargs (keyword-only. optional):
            See the keyword-only arguments to the main constructor...

        Yields:
            Generated random events (as dicts).
        """
        inst = cls(
            settings=settings,
            ready_config=ready_config,
            access_zone=access_zone,
            client_id=client_id,
            params=params,
            _create_and_set_actual_random_event=False,
            **kwargs,
        )
        for datetime in cls._generate_time_attr_values(
            num_of_events,
            inst.config,
            params,
        ):
            try:
                inst._create_and_set_event(force_time_attr=datetime)
            except NoEventForTheseParamsError as exc:
                LOGGER.debug(exc)
            else:
                yield copy.deepcopy(inst.event)

    @classmethod
    def _generate_time_attr_values(
        cls,
        num_of_events: int,
        config: ConfigSection,
        params: Mapping[str, Sequence[Any]] | None = None,
    ) -> Iterator[dt.datetime]:
        time_attr_range = cls._datetime_range_from_params(
            'time',
            params=_ParamsMapping(params or {}),
            hint_for_min=dt.timedelta(
                seconds=random.uniform(0, config['seconds_max']),
            ),
        )
        return reversed(sorted(
            time_attr_range.pick_datetime()
            for _ in range(num_of_events)
        ))

    def __init__(self, *,
                 settings: Mapping | None = None,
                 ready_config: ConfigSection | None = None,
                 access_zone: AccessZone | None = None,
                 client_id: str | None = None,
                 params: ParamsDict | None = None,
                 **kwargs):
        """
        Kwargs (keyword-only, optional):
            `settings`:
                If not `None`, it should be a mapping (dict) containing
                Pyramid-like settings (see the `n6lib.config.Config`'s
                description of the `settings` argument...).
            `ready_config`:
                If not `None`, it should be a `n6lib.config.ConfigSection`
                instance; then `settings` must be omitted or `None`.
            `access_zone`:
                Access zone of a user making the request.
            `client_id`:
                Name of a client making the request.
            `params`:
                Parameters from the request.
            Any extra keyword arguments:
                To be passed (together with most of the above arguments)
                to the superclass. Note that the `RandomEvent`'s one does
                *not* accept any extra keyword arguments (yet hypothetical
                subclasses/mixins may add support for some).

        Raises:
            `NoEventForTheseParamsError`:
                if no event could be created that would satisfy
                all conditions represented by `params`, together
                with all configured requirements concerning the
                presence of particular attributes.
        """
        # Internal interface providing the possibility
        # to refrain from generating the actual event.
        create_and_set_event = kwargs.pop(
            '_create_and_set_actual_random_event', True,
        )

        # (note that in the case of the `RandomEvent` class itself, the
        # `kwargs` dict needs to be empty, yet subclasses might include
        # in their `__mro__` hypothetical mixins supporting additional
        # keyword arguments...)
        super().__init__(**kwargs)

        self._min_ip = 1           # 0.0.0.1
        assert self._min_ip > LACK_OF_IPv4_PLACEHOLDER_AS_INT
        self._max_ip = 0xfffffffe  # 255.255.255.254
        self._min_asn = ASNFieldForN6.min_value
        self._max_asn = ASNFieldForN6.max_value
        self._current_datetime = dt.datetime.utcnow()

        self._access_zone = access_zone
        self._client_id = client_id
        self._params = _ParamsMapping(params or {})

        self.config = self._get_config(ready_config, settings)

        (self._possible_attrs,
         self._required_attrs,
        ) = self._determine_possible_and_required_attrs()

        self._dip_categories = frozenset(self.config['dip_categories'])
        self._port_attributes = frozenset(self.config['port_attributes'])
        self._md5_attributes = frozenset(self.config['md5_attributes'])

        self._possible_category = CATEGORY_ENUMS
        self._possible_confidence = CONFIDENCE_ENUMS
        self._possible_origin = ORIGIN_ENUMS
        self._possible_proto = PROTO_ENUMS
        self._possible_status = STATUS_ENUMS
        self._possible_cc_in_address = tuple(self.config['possible_cc_in_address'])
        self._possible_client = tuple(self.config['possible_client'])
        self._possible_fqdn = tuple(self.config['possible_fqdn'])
        self._possible_url = tuple(self.config['possible_url'])
        self._possible_name = tuple(self.config['possible_name'])
        self._possible_source = tuple(self.config['possible_source'])
        self._possible_restriction = tuple(self.config['possible_restriction'])
        self._possible_target = tuple(self.config['possible_target'])

        self._seconds_max = self.config['seconds_max']
        self._expires_days_max = self.config['expires_days_max']
        self._random_ips_max = self.config['random_ips_max']

        if create_and_set_event:
            self._create_and_set_event()
            assert isinstance(self.event, dict)

    def _get_config(self,
                    ready_config: ConfigSection | None,
                    settings: Mapping | None) -> ConfigSection:

        if ready_config is not None:
            if settings is not None:
                raise TypeError(
                    'specifying both `ready_config` '
                    'and `settings` is illegal'
                )
            return ready_config
        return self.obtain_config(settings)

    def _determine_possible_and_required_attrs(self):
        possible_attrs = set(self.config['possible_event_attributes'])
        required_attrs = set(self.config['required_event_attributes'])
        if illegal := (required_attrs - possible_attrs):
            listing = ', '.join(sorted(map(ascii, illegal)))
            raise ConfigError(
                f'`required_event_attributes` should be a subset of '
                f'`possible_event_attributes` (found items present '
                f'in the former but not in the latter: {listing})'
            )
        for name, values in self._params.items():
            if name.startswith(('active.', 'opt.')) or name.endswith('.not'):
                continue
            attr = name.split('.', 1)[0]
            if attr in ('ip', 'asn', 'cc'):
                attr = 'address'
            possible_attrs.add(attr)
            required_attrs.add(attr)
        # Let `enriched` be *always* present (note that the *data spec*,
        # after using it, will exclude it from the actual results anyway).
        possible_attrs.add('enriched')
        required_attrs.add('enriched')
        return (
            tuple(sorted(possible_attrs, key=self._possible_attrs_sort_key)),
            frozenset(required_attrs),
        )

    def _possible_attrs_sort_key(self, attr):
        if attr in ('category', 'time', 'url'):
            # Make sure these attributes are always set first (as
            # some other attribute creators need to inspect them).
            return 0, attr
        if attr != 'enriched':
            # Make sure `enriched` is always set last (as its
            # creator needs to inspect some other attributes).
            return 2, attr
        return 1, attr

    def _create_and_set_event(
        self,
        force_time_attr: dt.datetime | None = None,
    ) -> None:
        self.event = event = dict()
        for attr in self._possible_attrs:
            if force_time_attr is not None and attr == 'time':
                event[attr] = force_time_attr
                continue
            output_attribute = None
            try:
                output_attribute = self._create_attribute(attr)
            except AttributeCreationError:
                LOGGER.warning(
                    'No method of value generation could be found '
                    'for attribute %a and no values were provided '
                    'for it in request params (if any).', attr,
                )
            if output_attribute is not None:
                event[attr] = output_attribute
        if missing_attrs := self._required_attrs - event.keys():
            listing = ', '.join(sorted(map(ascii, missing_attrs)))
            raise NoEventForTheseParamsError(
                f'event being created for params={self._params!a} '
                f'would *not* include the following attributes '
                f'(which *should* be included): {listing}'
            )

    def _create_attribute(self, attr):
        """
        Create an attribute in one of four ways:

        * using an available specific creator method,
        * based on the request param's values,
        * using a general creator method,
        * using the default method by randomly choosing value from
          the possible values.

        Args:
           `attr` (str): an attribute name.

        Returns:
            Value of the attribute or None if it could not be created.

        Raises:
            An `AttributeCreationError` if no specific method,
            associated request params or possible values for
            the attribute could be found.
        """
        attribute_getter = getattr(self, self._GETTER_PREFIX + attr, None)
        if attribute_getter:
            return attribute_getter()

        # determine whether the attribute should be created if not
        # handled by a specific method and not found in the params
        shall_create_if_not_in_params = self._include_in_event(attr)
        if shall_create_if_not_in_params:
            fallback_values = getattr(
                self, self._POSSIBLE_VALS_PREFIX + attr, [],
            )
            if not fallback_values:
                if attr in self._port_attributes:
                    fallback_values = [self._get_value_for_port_attr()]
                elif attr in self._md5_attributes:
                    fallback_values = [self._get_value_for_md5_attr()]
        else:
            fallback_values = []

        if self._params.include(attr):
            return self._params.pick_one_value_accounting_not(
                attr, fallback_values,
            )

        if shall_create_if_not_in_params:
            if fallback_values:
                return random.choice(fallback_values)
            raise AttributeCreationError
        return None

    # Maybe TODO later: perhaps worth refactoring, considering that this
    #            method is similar to `RecordDict.iter_db_items()`?
    def generate_database_rows(self):
        event = copy.deepcopy(self.event)
        event['custom'] = {'enriched': event.pop('enriched')}
        if client := event.get('client'):
            event['custom']['client'] = sorted(client)
        event["ip"] = None
        event["cc"] = None
        event["asn"] = None
        if not event["address"]:
            event["address"] = None
            yield event
        else:
            for addr in event["address"]:
                result = copy.deepcopy(event)
                result.update(addr)
                yield result

    # general attribute creator methods

    def _get_value_for_md5_attr(self):
        return hashlib.md5(random.randbytes(64)).hexdigest()

    def _get_value_for_port_attr(self):
        return random.randint(1, 2**16 - 1)

    # specific attribute creator methods

    def _get_address(self):
        as_min_max_pair = functools.partial(
            ip_network_tuple_to_min_max_ip,
            force_min_ip_greater_than_zero=True,
        )
        ip_ranges: Sequence[tuple[int, int]] = [
            as_min_max_pair(ip_net)
            for ip_net in self._params.get(f'ip.net')
        ]
        ip_ranges_not: Sequence[tuple[int, int]] = [
            as_min_max_pair(ip_net_not)
            for ip_net_not in self._params.get(f'ip.net.not')
        ]
        base_ip_choices: Sequence[int] = [
            ip for min_max_ip in ip_ranges for ip in min_max_ip
        ]

        result: list[dict] = []
        attempted_num_ips = self._determine_attempted_num_ips()
        for _ in range(attempted_num_ips):
            ip_str = self._pick_ip_str(ip_ranges, ip_ranges_not, base_ip_choices)
            if ip_str is None:
                continue
            address_item = {'ip': ip_str}

            if self._should_include_asn_cc():
                if asn := self._pick_asn():
                    address_item['asn'] = asn
                if cc := self._pick_cc():
                    address_item['cc'] = cc

            result.append(address_item)
        return result or None

    def _get_client(self):
        # in case of the 'inside' access zone, client should get events
        # assigned only to him
        attr = 'client'
        if self._access_zone == 'inside':
            if self._client_id is None:
                raise ValueError(
                    f'access zone is {self._access_zone!a} '
                    f'and client id is *not* specified'
                )
            return [self._client_id]
        fallback_values = (
            self._possible_client if self._include_in_event(attr) else []
        )
        if self._params.include(attr):
            return self._params.get_accounting_not(attr, fallback_values) or None
        if fallback_values:
            return [random.choice(fallback_values)]
        return None

    def _get_ignored(self):
        attr = 'ignored'
        if li := self._params.get(attr):
            return li[0]
        return random.randint(1, 16) == 1  # (mostly 'False`, only sometimes `True`)

    def _get_dip(self):
        attr = 'dip'
        if self.event.get('category') in self._dip_categories:
            fallback_val = (
                ip_int_to_str(random.randint(self._min_ip, self._max_ip))
                if self._include_in_event(attr) else None
            )
            if self._params.include(attr):
                return self._params.pick_one_value_accounting_not(
                    attr, fallback_values=[fallback_val],
                )
            return fallback_val
        return None

    def _get_enriched(self):
        return [[], {}]

    # FIXME: it seems `active.{min,max,until` should be taken into consideration...
    def _get_expires(self):
        # FIXME: it seems it should be set only for *bl* events
        #        (obligatorily!), and then (**only then**) also
        #        `status` + optionally `replaces` would be set...
        max_expires = self._current_datetime + dt.timedelta(days=self._expires_days_max)
        if self._include_in_event('expires'):
            datetime_range = DateTimeRange(self._current_datetime, max_expires)
            return datetime_range.pick_datetime()
        return None

    def _get_fqdn(self):
        if self.event.get('category') not in self._dip_categories:
            fallback_values: Sequence[str]
            if self._include_in_event('fqdn'):
                url = self.event.get('url')
                fqdn_from_url: str | None = self._url_to_domain_or_none(url)
                if fqdn_from_url is not None:
                    fallback_values = [fqdn_from_url]
                else:
                    fallback_values = self._possible_fqdn
            else:
                fallback_values = []
            if choices := self._determine_choices_accounting_sub('fqdn', fallback_values):
                return random.choice(choices)
        return None

    def _get_modified(self):
        if self._include_in_event('modified'):
            datetime_range = self._datetime_range_from_params(
                'modified',
                self._params,
                hint_for_min=self.event.get('time'),
                hint_for_max=self._current_datetime,
            )
            return datetime_range.pick_datetime()
        return None

    def _get_name(self):
        fallback_values: Sequence[str] = (
            self._possible_name if self._include_in_event('name') else []
        )
        if choices := self._determine_choices_accounting_sub('name', fallback_values):
            return random.choice(choices)
        return None

    def _get_proto(self):
        attr = 'proto'
        if self.event.get('category') in self._dip_categories:
            fallback_values = (
                self._possible_proto if self._include_in_event(attr) else []
            )
            if self._params.include(attr):
                return self._params.pick_one_value_accounting_not(
                    attr, fallback_values,
                )
            if fallback_values:
                return random.choice(fallback_values)
        return None

    # FIXME: it seems `active.{min,max,until` should be taken into consideration...
    def _get_time(self):
        if self._include_in_event('time'):
            datetime_range = self._datetime_range_from_params(
                'time',
                self._params,
                hint_for_min=dt.timedelta(
                    seconds=random.uniform(0, self._seconds_max),
                ),
                hint_for_max=self._current_datetime,
            )
            return datetime_range.pick_datetime()
        return None

    def _get_url(self):
        if self.event.get('category') not in self._dip_categories:
            fallback_values: Sequence[str] = (
                self._possible_url if self._include_in_event('url') else []
            )
            if choices := self._determine_choices_accounting_sub('url', fallback_values):
                return random.choice(choices)
        return None

    def _get_sha1(self):
        attr = 'sha1'
        fallback_val = (
            hashlib.sha1(random.randbytes(64)).hexdigest()
            if self._include_in_event(attr) else None
        )
        if self._params.include(attr):
            return self._params.pick_one_value_accounting_not(
                attr, fallback_values=[fallback_val],
            )
        return fallback_val

    def _get_sha256(self):
        attr = 'sha256'
        fallback_val = (
            hashlib.sha256(random.randbytes(64)).hexdigest()
            if self._include_in_event(attr) else None
        )
        if self._params.include(attr):
            return self._params.pick_one_value_accounting_not(
                attr, fallback_values=[fallback_val],
            )
        return fallback_val

    def _determine_attempted_num_ips(self) -> int:
        if self.event.get('category') in self._dip_categories:
            return 1
        related_param_count = (
            len(self._params.get('ip'))
            or len(self._params.get('ip.net'))
        )
        if related_param_count > 0:
            return random.randint(1, related_param_count)
        return random.randint(0, self._random_ips_max)

    def _pick_ip_str(self, ip_ranges, ip_ranges_not, base_ip_choices):
        initial_ip_choices: Sequence[int] = [
            *base_ip_choices,
            *(random.randint(self._min_ip, self._max_ip) for _ in range(10))
        ]
        ip_str_choices: Sequence[str] = [
            ip_int_to_str(ip) for ip in initial_ip_choices
        ]
        if self._params.include('ip'):
            ip_str_choices = self._params.get_accounting_not(
                'ip', fallback_values=ip_str_choices,
            )
        if self._params.include(f'ip.net'):
            ip_str_choices = [
                ip_int_to_str(ip) for ip in map(ip_str_to_int, ip_str_choices)
                if ((self._within_any(ip, ip_ranges) or not ip_ranges)
                    and not self._within_any(ip, ip_ranges_not))
            ]
        if ip_str_choices:
            return random.choice(ip_str_choices)
        if self._params.get('ip') or self._params.get('ip.net'):
            raise self._params.prepare_error_for_unsatisfiable_params([
                'ip',
                'ip.not',
                'ip.net',
                'ip.net.not',
            ])
        return None

    def _within_any(self, val: T, min_max_pairs: Sequence[tuple[T, T]]) -> bool:
        return any(
            min_val <= val <= max_val
            for min_val, max_val in min_max_pairs
        )

    def _should_include_asn_cc(self):
        if self._params.get('asn') or self._params.get('cc'):
            return True
        return random.choice([True, False])

    def _pick_asn(self):
        _min = self._min_asn
        _max = 2**16 if random.randint(1, 4) > 1 else self._max_asn
        asn = random.randint(_min, _max)
        if self._params.include('asn'):
            return self._params.pick_one_value_accounting_not(
                'asn', fallback_values=[asn],
            )
        if random.randint(1, 4) > 1:
            return asn
        return None

    def _pick_cc(self):
        cc = random.choice(self._possible_cc_in_address)
        if self._params.include('cc'):
            return self._params.pick_one_value_accounting_not(
                'cc', fallback_values=[cc],
            )
        if random.randint(1, 4) > 1:
            return cc
        return None

    def _url_to_domain_or_none(self, url):
        if url is None:
            return None
        try:
            parsed_url = urllib.parse.urlparse(url)
            domain = parsed_url.hostname
            if not DOMAIN_ASCII_LOWERCASE_STRICT_REGEX.search(domain):
                return None
        except Exception:  # noqa
            return None
        return domain

    def _determine_choices_accounting_sub(
        self,
        attr: str,
        fallback_values: Sequence[str],
    ) -> Sequence[str]:
        choices: Sequence[str] = fallback_values
        if self._params.include(attr):
            choices = self._params.get_accounting_not(
                attr, fallback_values=choices,
            )
        if self._params.include(f'{attr}.sub'):
            sub = self._params.get(f'{attr}.sub')
            sub_not = self._params.get(f'{attr}.sub.not')
            choices = [
                val for val in choices
                if ((self._contains_any(val, sub) or not sub)
                    and not self._contains_any(val, sub_not))
            ]
        if choices:
            return choices
        if self._params.get(attr) or self._params.get(f'{attr}.sub'):
            raise self._params.prepare_error_for_unsatisfiable_params([
                attr,
                f'{attr}.not',
                f'{attr}.sub',
                f'{attr}.sub.not',
            ])
        return []

    def _contains_any(self, c: Container[T], values: Sequence[T]) -> bool:
        return any(v in c for v in values)

    def _include_in_event(self, attr):
        """
        Randomly choose whether to include an attribute in the event,
        based on the specified choice criterion.

        Args:
            `attr` (str): an attribute's name.

        Returns:
            True if the attribute should be included, False otherwise.
        """
        if attr in self._required_attrs:
            return True
        return random.choice([True, False])

    @classmethod
    def _datetime_range_from_params(
        cls,
        param_base_name: str,
        params: _ParamsMapping,
        hint_for_min: dt.datetime | dt.timedelta | None = None,
        hint_for_max: dt.datetime | dt.timedelta | None = None,
    ) -> DateTimeRange:
        got_suffix_min: Literal['.min'] | None
        got_suffix_max: Literal['.max', '.until'] | None
        datetime_min: dt.datetime
        datetime_max: dt.datetime

        if li := params.get(f'{param_base_name}.until'):
            got_suffix_max = '.until'
            datetime_max = li[0] - TIME_DELTA_ONE_MICROSECOND
        elif li := params.get(f'{param_base_name}.max'):
            got_suffix_max = '.max'
            datetime_max = li[0]
        else:
            got_suffix_max = None
            if hint_for_max is None:
                datetime_max = dt.datetime.utcnow()
            elif isinstance(hint_for_max, dt.timedelta):
                datetime_max = dt.datetime.utcnow() - abs(hint_for_max)
            else:
                datetime_max = hint_for_max

        if li := params.get(f'{param_base_name}.min'):
            got_suffix_min = '.min'
            datetime_min = li[0]
        else:
            got_suffix_min = None
            if hint_for_min is None:
                datetime_min = datetime_max - dt.timedelta(days=2)
            elif isinstance(hint_for_min, dt.timedelta):
                datetime_min = datetime_max - abs(hint_for_min)
            else:
                datetime_min = min(datetime_max, hint_for_min)

        if (got_suffix_min and got_suffix_max and datetime_min > datetime_max):
            raise params.prepare_error_for_unsatisfiable_params([
                f'{param_base_name}{got_suffix_min}',
                f'{param_base_name}{got_suffix_max}',
            ])
        assert datetime_min <= datetime_max
        return DateTimeRange(datetime_min, datetime_max)


class _ParamsMapping(Mapping[str, Sequence[Any]]):

    def __init__(self, cleaned_params: Mapping[str, Sequence[Any | None]]):
        self._params_map: Mapping[str, Sequence[Any]] = {
            name: [v for v in value if v is not None]
            for name, value in cleaned_params.items()
            if value
        }

    def __len__(self) -> int:
        return len(self._params_map)

    def __iter__(self) -> Iterator[str]:
        return iter(self._params_map)

    def __contains__(self, name) -> bool:
        return name in self._params_map

    def __getitem__(self, name) -> Sequence[Any]:
        return self._params_map[name]

    def get(
        self, name: str,
        fallback_values: Sequence[Any | None] | None = None,
    ) -> Sequence[Any]:
        if values := self._params_map.get(name):
            return values
        if fallback_values:
            return [v for v in fallback_values if v is not None]
        return []

    def includes(self, name: str) -> bool:
        """
        Check whether the parameters include the specified name --
        possibly with `.not` added -- with any parameter values.
        """
        return bool(
            self.get(name)
            or self.get(f'{name}.not')
        )

    include = includes  # convenience alias

    def get_accounting_not(
        self, name: str,
        fallback_values: Sequence[Any | None] | None = None,
    ) -> Sequence[Any]:
        values_not = frozenset[Any](self.get(f'{name}.not'))
        if values := frozenset[Any](self.get(name)):
            if values_filtered := sorted(values - values_not):
                return values_filtered
            raise self.prepare_error_for_unsatisfiable_params([
                name,
                f'{name}.not'
            ])
        if fallback_values:
            fallback = frozenset[Any](
                v for v in fallback_values if v is not None
            )
            return sorted(fallback - values_not)
        return []

    def pick_one_value_accounting_not(
        self, name: str,
        fallback_values: Sequence[Any | None] | None = None
    ) -> Any | None:
        if values := self.get_accounting_not(name, fallback_values):
            return random.choice(values)
        return None

    def prepare_error_for_unsatisfiable_params(
        self,
        relevant_param_names: Iterable[str],
    ) -> NoEventForTheseParamsError:
        if conditions := '&'.join(
            f'{name}={",".join(map(str, values))}'
            for name in relevant_param_names
            if (values := self.get(name))
        ):
            # (note: we do *return* the exception, *not* raise it)
            msg = f'no event could satisfy {ascii_str(conditions)}'
            return NoEventForTheseParamsError(msg)
        raise AssertionError(
            f'params={self!a} do not include any values '
            f'for: {", ".join(relevant_param_names)}'
        )
