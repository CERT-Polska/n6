# Copyright (c) 2013-2026 NASK. All rights reserved.

from __future__ import annotations

import datetime as _dt
import enum
import random
from dataclasses import dataclass
from typing import (
    Final,
    overload,
)

from dateutil.tz import (
    datetime_ambiguous,
    datetime_exists,
    gettz,
)
from typing_extensions import Self

from n6lib.unit_test_helpers import run_module_doctests
from n6sdk.datetime_helpers import *   # <- for convenience and backward-compatibility


__all__ = [
    # defined in `n6sdk.datetime_helpers`:
    'FixedOffsetTimezone',
    'int_timestamp_from_datetime',
    'timestamp_from_datetime',
    'datetime_utc_normalize',
    'parse_iso_date',
    'parse_iso_time',
    'parse_iso_datetime',
    'parse_iso_datetime_to_utc',
    'parse_python_formatted_datetime',
    'is_datetime_format_normalized',
    'date_by_ordinalday',
    'date_by_isoweekday',

    # defined here:
    'TIME_DELTA_ZERO',
    'TIME_DELTA_ONE_DAY',
    'TIME_DELTA_ONE_HOUR',
    'TIME_DELTA_ONE_MINUTE',
    'TIME_DELTA_ONE_SECOND',
    'TIME_DELTA_ONE_MILLISECOND',
    'TIME_DELTA_ONE_MICROSECOND',
    'DateTimeRange',
    'ProblematicTimeValueError',
    'ReactionToProblematicTime',
    'datetime_with_tz_to_utc',
    'date_to_datetime',
    'parse_iso_date_to_datetime',
]


TIME_DELTA_ZERO = _dt.timedelta()

TIME_DELTA_ONE_DAY = _dt.timedelta(days=1)
TIME_DELTA_ONE_HOUR = _dt.timedelta(hours=1)
TIME_DELTA_ONE_MINUTE = _dt.timedelta(minutes=1)
TIME_DELTA_ONE_SECOND = _dt.timedelta(seconds=1)
TIME_DELTA_ONE_MILLISECOND = _dt.timedelta(milliseconds=1)
TIME_DELTA_ONE_MICROSECOND = _dt.timedelta(microseconds=1)


class ProblematicTimeValueError(ValueError):
    """
    To be raised by `datetime_with_tz_to_utc()` in the cases
    related to `ReactionToProblematicTime.RAISE_ERROR`.
    """


class ReactionToProblematicTime(enum.Enum):
    PICK_THE_LATER = 1
    PICK_THE_EARLIER = 2
    RELY_ON_OBJECTS = 3
    RAISE_ERROR = 4


def datetime_with_tz_to_utc(
    dt: _dt.datetime | str,
    tz: _dt.tzinfo | str | None = None,
    on_ambiguous_time: ReactionToProblematicTime = (
        ReactionToProblematicTime.PICK_THE_LATER
    ),
    on_non_existent_time: ReactionToProblematicTime = (
        ReactionToProblematicTime.RAISE_ERROR
    ),
) -> _dt.datetime:
    """
    Convert a date+time, interpreted in the context of a certain time
    zone (obligatorily specified), to the UTC time zone. The result of
    the conversion is represented by a *naive* `datetime.datetime`
    instance.

    This function (*contrary* to `datetime_utc_normalize()`) makes it
    possible to customize behavior for the corner cases related to
    transitions to/from *daylight saving time* (aka DST, aka "summer
    time").

    Terminological note: by a *naive* `datetime.datetime` instance we
    mean such one that does *not* include any time zone information
    (i.e., that has `tzinfo=None`) -- in contrast to an *aware* one
    (i.e., with `tzinfo` set to a *time zone info* object); see:
    https://docs.python.org/3/library/datetime.html#aware-and-naive-objects

    ***

    Args/kwargs:

        `dt`:
            The date+time to be converted.

            **If** the `tz` argument (see below) is also specified (and
            is not `None`) `dt` must be a *naive* `datetime.datetime`;
            **otherwise** `dt` must be an *aware* `datetime.datetime`.

            Alternatively, `dt` can be a `str`; if so, then:

            * the string is required to represent a certain date+time,
              using the *ISO 8601* format (or, more precisely, the subset
              of that format accepted by the `parse_iso_datetime()`
              function);

            * the string *must* include the time zone (offset) part
              **if** the `tz` argument (see below) is left unspecified
              (or is `None`); **otherwise** the string *must not* include
              the time zone part.

        `tz`:
            Must be left unspecified (or set to `None`) **if** `dt` (see
            above) is either an *aware* `datetime.datetime` or a string
            being *ISO-8601*-compliant date+time representation that
            includes the time zone (offset) part.

            **Otherwise** -- that is, if `dt` does not include time zone
            information -- it is `tz` that must provide that information;
            if so, `tz` should be:

            * *either* an instance of any concrete subclass of the
              `datetime.tzinfo` abstract base class (e.g., an instance
              of `n6lib.datetime_helpers.FixedOffsetTimezone`, or an
              object obtained with the `dateutil.tz.gettz()` function);

            * *or* a `str` being a time zone name recognized by the
              `dateutil.tz.gettz()` function (including such names as
              `"Europe/Warsaw"` or `"UTC"`...); note that the exact
              sets of recognized names may vary across systems (see:
              https://dateutil.readthedocs.io/en/stable/tz.html#dateutil.tz.gettz).

        `on_ambiguous_time`:
            Specifies what to do if `dt` represents a date+time that is
            ambiguous because of daylight saving time (DST) intricacies
            (namely, of transition from "summer time" to "winter time").

            One of:

            * `ReactionToProblematicTime.PICK_THE_LATER` **(the default)**
              -- prescribes interpreting such an ambiguity in favor of
              the *later* of the two possible (equally appropriate)
              variants of a corresponding date+time in UTC;

            * `ReactionToProblematicTime.PICK_THE_EARLIER`
              -- prescribes interpreting such an ambiguity in favor of
              the *earlier* of the two possible (equally appropriate)
              variants of a corresponding date+time in UTC;

            * `ReactionToProblematicTime.RELY_ON_OBJECTS`
              -- prescribes relying on the behavior of the
              `datetime.datetime` and `datetime.tzinfo` instances
              being used (in particular, of their `utcoffset()`);
              this will be helpful, especially, if you want to make
              the `dt`'s `fold` attribute be taken into account (see:
              https://docs.python.org/3/library/datetime.html#datetime.datetime.fold
              as well as some of the examples below...);

            * `ReactionToProblematicTime.RAISE_ERROR`
              -- prescribes raising `ProblematicTimeValueError` in the
              face of such an ambiguity (*not* a recommended reaction
              because an *ambiguous* date+time is still a valid datum).

        `on_non_existent_time`:
            Specifies what to do if `dt` represents a date+time that
            *does not exist* in the specified time zone because of
            daylight saving time (DST) intricacies (namely, of
            transition from "winter time" to "summer time").

            One of:

            * `ReactionToProblematicTime.PICK_THE_LATER`
              -- prescribes replacing such a non-existent date+time with
              the *later* of the two candidates for the substitute
              date+time in UTC (see below...);

            * `ReactionToProblematicTime.PICK_THE_EARLIER`
              -- prescribes replacing such a non-existent date+time with
              the *earlier* of the two candidates for the substitute
              date+time in UTC (see below...);

            * `ReactionToProblematicTime.RELY_ON_OBJECTS`
              -- prescribes relying on the behavior of the
              `datetime.datetime` and `datetime.tzinfo` instances
              being used (in particular, of their `utcoffset()`);
              note that in the case of `on_non_existent_time` the
              `dt`'s `fold` attribute is *not* relevant;

            * `ReactionToProblematicTime.RAISE_ERROR` **(the default)**
              -- prescribes raising `ProblematicTimeValueError` if such
              a non-existent date+time is given (this is a *correct*
              reaction because, in fact, such a *non-existent* date+time
              is *not* a valid datum; however, for practical reasons,
              choosing another reaction may also be justified -- it
              depends on what the particular use case is).

            The two aforementioned *candidates for the substitute
            date+time in UTC* are calculated by subtracting the
            time-zone-specific UTC offset from the naive date+time that
            is being converted -- *with* and *without* (respectively)
            daylight-saving-time-specific adjustment.

    Returns:

        A *naive* `datetime.datetime` instance that represents the
        resultant UTC date+time.

    Raises:

        `ValueError`:

            * if `dt` does not include the time zone information *and*
              `tz` is not given (or is `None`);

            * if `dt` includes the time zone information *and* `tz` is
              given (and is not `None`);

            * if `dt` is a string that cannot be parsed by the
              `parse_iso_datetime()` function.

        `ProblematicTimeValueError` (a subclass of `ValueError`):

            * if `on_ambiguous_time` is `ReactionToProblematicTime.RAISE_ERROR`
              *and* `dt` specifies a date+time which is ambiguous in the
              specified time zone (because of DST intricacies);

            * if `on_non_existent_time` is `ReactionToProblematicTime.RAISE_ERROR`
              (the default value of the argument) *and* `dt` specifies a
              date+time which does not exist in the specified time zone
              (because of DST intricacies).

        `LookupError`:

            * if `tz` is a string for whom `dateutil.tz.gettz()` returns
              `None`.

    ***

    Let the examples speak...

    >>> import datetime
    >>> from dateutil.tz import gettz
    >>> mk_dt = datetime.datetime
    >>> datetime_with_tz_to_utc(mk_dt(2020, 9, 20, 6, 5),                     # CEST (*with* DST)
    ...                         'Europe/Warsaw')
    datetime.datetime(2020, 9, 20, 4, 5)
    >>> datetime_with_tz_to_utc(mk_dt(2020, 9, 20, 6, 5),                     # (equivalent)
    ...                         gettz('Europe/Warsaw'))
    datetime.datetime(2020, 9, 20, 4, 5)
    >>> datetime_with_tz_to_utc(mk_dt(2020, 9, 20, 6, 5,                      # (equivalent)
    ...                               tzinfo=gettz('Europe/Warsaw')))
    datetime.datetime(2020, 9, 20, 4, 5)

    >>> datetime_with_tz_to_utc(mk_dt(2020, 11, 20, 6, 5),                    # CET (*without* DST)
    ...                         'Europe/Warsaw')
    datetime.datetime(2020, 11, 20, 5, 5)
    >>> datetime_with_tz_to_utc(mk_dt(2020, 11, 20, 6, 5),                    # (equivalent)
    ...                         gettz('Europe/Warsaw'))
    datetime.datetime(2020, 11, 20, 5, 5)
    >>> datetime_with_tz_to_utc(mk_dt(2020, 11, 20, 6, 5,                     # (equivalent)
    ...                               tzinfo=gettz('Europe/Warsaw')))
    datetime.datetime(2020, 11, 20, 5, 5)

    >>> datetime_with_tz_to_utc('2020-10-25 01:38', 'Europe/Warsaw')          # CEST (*with* DST)
    datetime.datetime(2020, 10, 24, 23, 38)
    >>> datetime_with_tz_to_utc('2020-10-25 01:38', gettz('Europe/Warsaw'))   # (equivalent)
    datetime.datetime(2020, 10, 24, 23, 38)

    >>> datetime_with_tz_to_utc('2020-10-25 03:38', 'Europe/Warsaw')          # CET (*without* DST)
    datetime.datetime(2020, 10, 25, 2, 38)
    >>> datetime_with_tz_to_utc('2020-10-25 03:38', gettz('Europe/Warsaw'))   # (equivalent)
    datetime.datetime(2020, 10, 25, 2, 38)

    >>> datetime_with_tz_to_utc('2020-03-29 03:45', 'Europe/Warsaw')          # CEST (*with* DST)
    datetime.datetime(2020, 3, 29, 1, 45)
    >>> datetime_with_tz_to_utc('2020-03-29 03:45', gettz('Europe/Warsaw'))   # (equivalent)
    datetime.datetime(2020, 3, 29, 1, 45)

    >>> datetime_with_tz_to_utc('2020-03-29 01:45', 'Europe/Warsaw')          # CET (*without* DST)
    datetime.datetime(2020, 3, 29, 0, 45)
    >>> datetime_with_tz_to_utc('2020-03-29 01:45', gettz('Europe/Warsaw'))   # (equivalent)
    datetime.datetime(2020, 3, 29, 0, 45)

    >>> tz90 = FixedOffsetTimezone(90)
    >>> datetime_with_tz_to_utc(mk_dt(2020, 11, 20, 6, 5), tz90)          # fixed UTC offset: +1.5h
    datetime.datetime(2020, 11, 20, 4, 35)
    >>> datetime_with_tz_to_utc(mk_dt(2020, 11, 20, 6, 5, tzinfo=tz90))   # (equivalent)
    datetime.datetime(2020, 11, 20, 4, 35)
    >>> datetime_with_tz_to_utc('2020-11-20 06:05+01:30')                 # (equivalent)
    datetime.datetime(2020, 11, 20, 4, 35)

    ***

    A few examples of handling ambiguous date+time (the corner case
    related to transition from "summer time" to "winter time"):

    >>> datetime_with_tz_to_utc(
    ...     mk_dt(2020, 10, 25, 2, 38), 'Europe/Warsaw',
    ...     on_ambiguous_time=ReactionToProblematicTime.PICK_THE_LATER)
    datetime.datetime(2020, 10, 25, 1, 38)
    >>> datetime_with_tz_to_utc(
    ...     mk_dt(2020, 10, 25, 2, 38), 'Europe/Warsaw',
    ...     on_ambiguous_time=ReactionToProblematicTime.PICK_THE_EARLIER)
    datetime.datetime(2020, 10, 25, 0, 38)
    >>> datetime_with_tz_to_utc(
    ...     mk_dt(2020, 10, 25, 2, 38), 'Europe/Warsaw',
    ...     on_ambiguous_time=ReactionToProblematicTime.RELY_ON_OBJECTS)
    datetime.datetime(2020, 10, 25, 0, 38)
    >>> datetime_with_tz_to_utc(
    ...     mk_dt(2020, 10, 25, 2, 38), 'Europe/Warsaw',
    ...     on_ambiguous_time=ReactionToProblematicTime.RAISE_ERROR)           # doctest: +ELLIPSIS
    Traceback (most recent call last):
      ...
    n6lib.datetime_helpers.ProblematicTimeValueError: ... 2, 38) is ambiguous in time zone...

    As mentioned above, the default value of the `on_ambiguous_time`
    argument is `ReactionToProblematicTime.PICK_THE_LATER` (unlike the
    default value of the `on_non_existent_time` argument!):

    >>> datetime_with_tz_to_utc(mk_dt(2020, 10, 25, 2, 38), 'Europe/Warsaw')
    datetime.datetime(2020, 10, 25, 1, 38)

    ***

    Note that, when dealing with *ambiguous* times, if `dt`
    (the given `datetime.datetime` object) has the attribute
    `fold=1` it can be taken into account in computation of
    the result -- but *only* if the `on_ambiguous_time` argument
    is set to `ReactionToProblematicTime.RELY_ON_OBJECTS`:

    >>> datetime_with_tz_to_utc(                                  # first look at the results
    ...     mk_dt(2020, 10, 25, 2, 38), 'Europe/Warsaw',          # for dt *without* fold=1...
    ...     on_ambiguous_time=ReactionToProblematicTime.RELY_ON_OBJECTS)
    datetime.datetime(2020, 10, 25, 0, 38)
    >>> datetime_with_tz_to_utc(
    ...     mk_dt(2020, 10, 25, 2, 38, tzinfo=gettz('Europe/Warsaw')),
    ...     on_ambiguous_time=ReactionToProblematicTime.RELY_ON_OBJECTS)
    datetime.datetime(2020, 10, 25, 0, 38)
    >>> mk_folded_dt = lambda *a, **kw: mk_dt(*a, fold=1, **kw)
    >>> datetime_with_tz_to_utc(                                  # ...and now note the *different*
    ...     mk_folded_dt(2020, 10, 25, 2, 38), 'Europe/Warsaw',   # results for dt *with* fold=1
    ...     on_ambiguous_time=ReactionToProblematicTime.RELY_ON_OBJECTS)
    datetime.datetime(2020, 10, 25, 1, 38)
    >>> datetime_with_tz_to_utc(
    ...     mk_folded_dt(2020, 10, 25, 2, 38, tzinfo=gettz('Europe/Warsaw')),
    ...     on_ambiguous_time=ReactionToProblematicTime.RELY_ON_OBJECTS)
    datetime.datetime(2020, 10, 25, 1, 38)

    Let us emphasize it: `dt`'s `fold=1` is *not* relevant if
    the `on_ambiguous_time` argument is set to anything but
    `ReactionToProblematicTime.RELY_ON_OBJECTS`:

    >>> datetime_with_tz_to_utc(
    ...     mk_folded_dt(2020, 10, 25, 2, 38), 'Europe/Warsaw',
    ...     on_ambiguous_time=ReactionToProblematicTime.PICK_THE_LATER)
    datetime.datetime(2020, 10, 25, 1, 38)
    >>> datetime_with_tz_to_utc(
    ...     mk_folded_dt(2020, 10, 25, 2, 38), 'Europe/Warsaw',
    ...     on_ambiguous_time=ReactionToProblematicTime.PICK_THE_EARLIER)
    datetime.datetime(2020, 10, 25, 0, 38)
    >>> datetime_with_tz_to_utc(
    ...     mk_folded_dt(2020, 10, 25, 2, 38), 'Europe/Warsaw',
    ...     on_ambiguous_time=ReactionToProblematicTime.RAISE_ERROR)           # doctest: +ELLIPSIS
    Traceback (most recent call last):
      ...
    n6lib.datetime_helpers.ProblematicTimeValueError: ... 38, fold=1) is ambiguous in time zone...

    Note that `fold=1` is *never* preserved in the resultant
    `datetime.datetime` object; even if the resultant date+time
    is equal to the given `dt`:

    >>> datetime_with_tz_to_utc(
    ...     mk_folded_dt(2020, 10, 25, 2, 38), 'UTC',
    ...     on_ambiguous_time=ReactionToProblematicTime.RELY_ON_OBJECTS)
    datetime.datetime(2020, 10, 25, 2, 38)
    >>> datetime_with_tz_to_utc(
    ...     mk_folded_dt(2020, 10, 25, 2, 38), 'UTC',
    ...     on_ambiguous_time=ReactionToProblematicTime.PICK_THE_LATER)
    datetime.datetime(2020, 10, 25, 2, 38)

    ***

    A few examples of handling non-existent date+time (the corner case
    related to transition from "winter time" to "summer time"):

    >>> datetime_with_tz_to_utc(
    ...     mk_dt(2020, 3, 29, 2, 45), 'Europe/Warsaw',
    ...     on_non_existent_time=ReactionToProblematicTime.PICK_THE_LATER)
    datetime.datetime(2020, 3, 29, 1, 45)
    >>> datetime_with_tz_to_utc(
    ...     mk_dt(2020, 3, 29, 2, 45), 'Europe/Warsaw',
    ...     on_non_existent_time=ReactionToProblematicTime.PICK_THE_EARLIER)
    datetime.datetime(2020, 3, 29, 0, 45)
    >>> datetime_with_tz_to_utc(
    ...     mk_dt(2020, 3, 29, 2, 45), 'Europe/Warsaw',
    ...     on_non_existent_time=ReactionToProblematicTime.RELY_ON_OBJECTS)
    datetime.datetime(2020, 3, 29, 0, 45)
    >>> datetime_with_tz_to_utc(
    ...     mk_dt(2020, 3, 29, 2, 45), 'Europe/Warsaw',
    ...     on_non_existent_time=ReactionToProblematicTime.RAISE_ERROR)        # doctest: +ELLIPSIS
    Traceback (most recent call last):
      ...
    n6lib.datetime_helpers.ProblematicTimeValueError: ... 2, 45) does not exist in time zone...

    As mentioned above, the default value of the `on_non_existent_time`
    argument is `ReactionToProblematicTime.RAISE_ERROR` (unlike the
    default value of the `on_ambiguous_time` argument!):

    >>> datetime_with_tz_to_utc(mk_dt(2020, 3, 29, 2, 45), 'Europe/Warsaw')    # doctest: +ELLIPSIS
    Traceback (most recent call last):
      ...
    n6lib.datetime_helpers.ProblematicTimeValueError: ... 2, 45) does not exist in time zone...

    ***

    Also, note that `dt`'s `fold=1` (see above...) should *never*
    be relevant when dealing with *non-existent* times -- even if
    the `on_non_existent_time` argument is set to
    `ReactionToProblematicTime.RELY_ON_OBJECTS`:

    >>> datetime_with_tz_to_utc(                                             # (first, passing dt
    ...     mk_dt(2020, 3, 29, 2, 45), 'Europe/Warsaw',                      # *without* fold=1 --
    ...     on_ambiguous_time=ReactionToProblematicTime.RELY_ON_OBJECTS,     # just for comparison)
    ...     on_non_existent_time=ReactionToProblematicTime.RELY_ON_OBJECTS)
    ...
    datetime.datetime(2020, 3, 29, 0, 45)
    >>> datetime_with_tz_to_utc(                                             # the result for dt
    ...     mk_folded_dt(2020, 3, 29, 2, 45), 'Europe/Warsaw',               # *with* fold=1 is
    ...     on_ambiguous_time=ReactionToProblematicTime.RELY_ON_OBJECTS,     # the same as for dt
    ...     on_non_existent_time=ReactionToProblematicTime.RELY_ON_OBJECTS)  # *without* fold=1
    ...
    datetime.datetime(2020, 3, 29, 0, 45)

    ***

    As mentioned above, if the `tz` argument is `None` (or is not
    specified at all) then the given `datetime.datetime` instance (`dt`)
    must be *aware* (not *naive*); otherwise `ValueError` is raised:

    >>> datetime_with_tz_to_utc(mk_dt(2020, 9, 20, 6, 5))                      # doctest: +ELLIPSIS
    Traceback (most recent call last):
      ...
    ValueError: no time zone information given...

    >>> datetime_with_tz_to_utc('2020-09-20 06:05')                            # doctest: +ELLIPSIS
    Traceback (most recent call last):
      ...
    ValueError: no time zone information given...

    On the other hand, if `tz` is specified (and not `None`) then the
    given `datetime.datetime` instance (`dt`) must be *naive*; otherwise
    `ValueError` is raised:

    >>> datetime_with_tz_to_utc(mk_dt(2020, 9, 20, 6, 5, tzinfo=FixedOffsetTimezone(90)),
    ...                         'Europe/Warsaw')                               # doctest: +ELLIPSIS
    Traceback (most recent call last):
      ...
    ValueError: too much time zone information given...

    >>> datetime_with_tz_to_utc(mk_dt(2020, 9, 20, 6, 5, tzinfo=FixedOffsetTimezone(90)),
    ...                         FixedOffsetTimezone(90))                       # doctest: +ELLIPSIS
    Traceback (most recent call last):
      ...
    ValueError: too much time zone information given...

    >>> datetime_with_tz_to_utc('2020-09-20 06:05+01:30',
    ...                         FixedOffsetTimezone(90))                       # doctest: +ELLIPSIS
    Traceback (most recent call last):
      ...
    ValueError: too much time zone information given...

    ***

    If `dt` is a string that cannot be parsed by `parse_iso_datetime()`
    then `ValueError is raised:

    >>> datetime_with_tz_to_utc('Ala ma kota.')                                # doctest: +ELLIPSIS
    Traceback (most recent call last):
      ...
    ValueError: could not parse 'Ala ma kota.'...

    ***

    If `tz` is a string which is not a known time zone name (i.e.,
    `dateutil.tz.gettz()` returns `None` when applied to that string)
    then `LookupError` is raised:

    >>> datetime_with_tz_to_utc(mk_dt(2020, 9, 20, 6, 5), 'FooBar/Spam')       # doctest: +ELLIPSIS
    Traceback (most recent call last):
      ...
    LookupError: 'FooBar/Spam' is *not* a known time zone name
    """

    #
    # Adjustment and validation of function parameters

    if isinstance(dt, str):
        dt = parse_iso_datetime(dt)

    if tz is None:
        if dt.tzinfo is None:
            raise ValueError('no time zone information given: tz is None '
                             '*and* dt={!a} is a "naive" datetime object '
                             '(i.e., with tzinfo being None)'.format(dt))
        tz = dt.tzinfo
        dt = dt.replace(tzinfo=None)

    else:
        if dt.tzinfo is not None:
            raise ValueError('too much time zone information given: tz is not '
                             'None *and* dt={!a} is an "aware" datetime object '
                             '(i.e., with tzinfo *not* being None)'.format(dt))

        if isinstance(tz, str):
            got_tz = gettz(tz)
            if got_tz is None:
                raise LookupError('{!a} is *not* a known time zone name'.format(tz))
            tz = got_tz

    for reaction_arg_name, reaction_arg in [('on_ambiguous_time', on_ambiguous_time),
                                            ('on_non_existent_time', on_non_existent_time)]:
        if not isinstance(reaction_arg, ReactionToProblematicTime):
            raise TypeError('{}={!a} is not a {} enum instance'.format(
                reaction_arg_name,
                reaction_arg,
                ReactionToProblematicTime.__name__))

    assert (dt is not None and not isinstance(dt, str)
            and dt.tzinfo is None
            and tz is not None and not isinstance(tz, str)
            and isinstance(on_ambiguous_time, ReactionToProblematicTime)
            and isinstance(on_non_existent_time, ReactionToProblematicTime))

    #
    # Helper functions

    def get_actual_utc_offset():
        reaction = get_reaction_if_time_is_problematic()
        if reaction in (None,
                        ReactionToProblematicTime.RELY_ON_OBJECTS):
            return get_offset_for(dt)
        if reaction is ReactionToProblematicTime.RAISE_ERROR:
            raise get_problematic_time_value_error()
        assert reaction in (ReactionToProblematicTime.PICK_THE_EARLIER,
                            ReactionToProblematicTime.PICK_THE_LATER)
        offset_candidates = [
            get_offset_for(find_existing_unambiguous_dt(search_direction='earlier')),
            get_offset_for(find_existing_unambiguous_dt(search_direction='later')),
        ]
        if reaction is ReactionToProblematicTime.PICK_THE_EARLIER:
            return max(offset_candidates)
        return min(offset_candidates)

    def get_reaction_if_time_is_problematic():
        if datetime_ambiguous(dt, tz):
            return on_ambiguous_time
        if not datetime_exists(dt, tz):
            return on_non_existent_time
        return None

    def get_offset_for(some_dt):
        assert some_dt.tzinfo is None
        return some_dt.replace(tzinfo=tz).utcoffset()

    def get_problematic_time_value_error():
        if datetime_ambiguous(dt, tz):
            return ProblematicTimeValueError(
                '{!a} is ambiguous in time zone {!a} (because of '
                'daylight-saving-time intricacies...)'.format(dt, tz))
        else:
            assert not datetime_exists(dt, tz)
            return ProblematicTimeValueError(
                '{!a} does not exist in time zone {!a} (because of '
                'daylight-saving-time intricacies...)'.format(dt, tz))

    def find_existing_unambiguous_dt(search_direction):
        assert search_direction in ('earlier', 'later')
        MAX_ATTEMPTS = 32
        delta = TIME_DELTA_ONE_HOUR
        if search_direction == 'earlier':
            delta = (-delta)
        for i in range(MAX_ATTEMPTS):
            tried_dt = dt + i*delta
            if datetime_exists(tried_dt, tz) and not datetime_ambiguous(tried_dt, tz):
                return tried_dt
        raise RuntimeError('failed to find existing unambiguous datetime '
                           'that would be close enough to dt={!a} (maybe '
                           'class of tz={!a} is defective?)'.format(dt, tz))

    #
    # Actual conversion

    utc_offset = get_actual_utc_offset()
    return dt - utc_offset


def date_to_datetime(date: _dt.date) -> _dt.datetime:
    """
    Convert a `datetime.date` to a `datetime.datetime`, assuming time 00:00.

    Args:
        `date`: `datetime.date` instance

    Returns:
        A `datetime.datetime` instance (naive) with time 00:00.

    ***

    Usage examples:

    >>> import datetime

    >>> date_form = datetime.date
    >>> date_to_datetime(date_form(2020,11,24))
    datetime.datetime(2020, 11, 24, 0, 0)

    >>> date_to_datetime(date_form(year=2020, month=11, day=24))
    datetime.datetime(2020, 11, 24, 0, 0)

    ***

    Invalid inputs' type will raise a TypeError exception.
    >>> date_to_datetime('2020,11,24')  # type: ignore  # doctest: +IGNORE_EXCEPTION_DETAIL
    Traceback (most recent call last):
    ...
    TypeError: combine() argument 1 must be datetime.date, not ...

    >>> date_to_datetime(2020-11-24)    # type: ignore  # doctest: +IGNORE_EXCEPTION_DETAIL
    Traceback (most recent call last):
    ...
    TypeError: combine() argument 1 must be datetime.date, not ...

    ***

    A date that is out of range will also raise an exception (ValueError).
    >>> date_to_datetime(date_form(2020,14,24))         # doctest: +IGNORE_EXCEPTION_DETAIL
    Traceback (most recent call last):
    ...
    ValueError: ...
    """

    return _dt.datetime.combine(date, _dt.time(0, 0))


def parse_iso_date_to_datetime(
    s: str,
    prestrip: bool = True,
) -> _dt.datetime:
    """
    Parse an *ISO-8601*-formatted date and convert it to a
    `datetime.datetime` instance, assuming time 00:00.

    Args:
        `s`: *ISO-8601*-formatted date as a `str`.

    Kwargs:
        `prestrip` (default: True):
            Whether the `strip()` method should be called on the
            input string before performing the actual processing.

    Returns:
        A `datetime.datetime` instance (naive) with time 00:00.

    Raises:
        `ValueError` for invalid input.

    This function processes input by applying to its argument the
    'parse_iso_date()' and `date_to_datetime()` functions.

    Usage examples:

    >>> parse_iso_date_to_datetime('2020-11-25')
    datetime.datetime(2020, 11, 25, 0, 0)

    >>> parse_iso_date_to_datetime('2020-W48-3')
    datetime.datetime(2020, 11, 25, 0, 0)

    >>> parse_iso_date_to_datetime('2020-330')
    datetime.datetime(2020, 11, 25, 0, 0)

    >>> parse_iso_date_to_datetime(' 2020-11-25 ')
    datetime.datetime(2020, 11, 25, 0, 0)

    ***

    Prestrip argument.
    >>> parse_iso_date_to_datetime(' 2020-11-25 ', prestrip=False)          # doctest: +IGNORE_EXCEPTION_DETAIL
    Traceback (most recent call last):
    ...
    ValueError: could not parse ... as ISO date

    ***

    Input should be a full date covering a year, month, and day, otherwise
    it will raise an exception, even though it is a valid ISO-8601-formatted date.

    >>> parse_iso_date_to_datetime('2020-11')                               # doctest: +IGNORE_EXCEPTION_DETAIL
    Traceback (most recent call last):
    ...
    ValueError: could not parse ... as ISO date

    ***

    A full date is valid only in this order: a year, month, and day.
    >>> parse_iso_date_to_datetime('25-11-2020')                            # doctest: +IGNORE_EXCEPTION_DETAIL
    Traceback (most recent call last):
    ...
    ValueError:

    ***

    A date has to be provided correctly.
    >>> parse_iso_date_to_datetime('2020-6-01')                             # doctest: +IGNORE_EXCEPTION_DETAIL
    Traceback (most recent call last):
    ...
    ValueError: could not parse ... as ISO date

    ***

    A date that is out of range will also raise an exception (ValueError).
    >>> parse_iso_date_to_datetime('2020-12-33')                            # doctest: +IGNORE_EXCEPTION_DETAIL
    Traceback (most recent call last):
    ...
    ValueError:...
    """
    return date_to_datetime(parse_iso_date(s, prestrip=prestrip))


def midnight_datetime(dt: _dt.datetime) -> _dt.datetime:
    """
    Trim a `datetime.datetime`, so that the result's time is 00:00.

    Args:
        `dt`:
            A `datetime.datetime` instance (a naive or TZ-aware one).

    Returns:
        A `datetime.datetime` instance which:

        * denotes midnight (time 00:00) on the date taken from `dt`,
        * has the `fold` attribute set to 0,
        * has the `tzinfo` attribute taken from `dt`.

    ***

    Usage examples:

    >>> import datetime

    >>> dt1 = datetime.datetime(2022, 2, 2, 2, 2)
    >>> dt1
    datetime.datetime(2022, 2, 2, 2, 2)
    >>> midnight_datetime(dt1)
    datetime.datetime(2022, 2, 2, 0, 0)

    >>> dt2 = datetime.datetime(2022, 3, 28, 23, 29, fold=1, tzinfo=FixedOffsetTimezone(120))
    >>> dt2
    datetime.datetime(2022, 3, 28, 23, 29, fold=1, tzinfo=FixedOffsetTimezone(120))
    >>> midnight_datetime(dt2)
    datetime.datetime(2022, 3, 28, 0, 0, tzinfo=FixedOffsetTimezone(120))

    >>> dt3 = datetime.datetime(2022, 1, 28, 22, 34, 59, 279632, tzinfo=FixedOffsetTimezone(-60))
    >>> dt3
    datetime.datetime(2022, 1, 28, 22, 34, 59, 279632, tzinfo=FixedOffsetTimezone(-60))
    >>> midnight_datetime(dt3)
    datetime.datetime(2022, 1, 28, 0, 0, tzinfo=FixedOffsetTimezone(-60))
    """
    return _dt.datetime.combine(dt.date(), _dt.time(0, fold=0), dt.tzinfo)


def as_utc_datetime(
    value: _dt.datetime | str | float | int,
    prestrip: bool = True,
) -> _dt.datetime:
    """
    Convert/normalize a value to a naive `datetime.datetime` representing UTC.

    Args:
        `value`:
            Should be:
            * a `datetime.datetime` (either a *naive* one or with time
              zone information; in the former case UTC is assumed), or
            * a `str` being an *ISO-8601*-formatted *date+time* (if no
              time zone information is included, UTC is assumed), or
            * a `float`/`int` representing a POSIX *timestamp*.

    Kwargs:
        `prestrip` (default: True):
            Relevant only if `value` is a string: whether the `strip()`
            method should be called on the string before performing the
            actual processing.

    Returns:
        A `datetime.datetime` instance which is *naive* (without time
        zone information) representing the date+time in UTC.

    Raises:
        `ValueError` for invalid input.

    The input value is processed by applying to it:
    * 'parse_iso_datetime()' or `datetime.datetime.fromtimestamp()`
      (whichever is applicable, if any),
    * and then `datetime_utc_normalize()` (always).

    ***

    Usage examples:

    >>> import datetime
    >>> as_utc_datetime(
    ...     datetime.datetime(2013, 6, 6, 12, 13, 57, 751219),
    ... )
    datetime.datetime(2013, 6, 6, 12, 13, 57, 751219)
    >>> as_utc_datetime(
    ...     datetime.datetime(2013, 6, 6, 14, 13, 57, 751219, tzinfo=(
    ...         datetime.timezone(_dt.timedelta(hours=2))
    ...     )),
    ... )
    datetime.datetime(2013, 6, 6, 12, 13, 57, 751219)
    >>> parse_iso_datetime_to_utc('2013-06-06 12:13:57')
    datetime.datetime(2013, 6, 6, 12, 13, 57)
    >>> parse_iso_datetime_to_utc('2013-06-06 12:13:57.751219')
    datetime.datetime(2013, 6, 6, 12, 13, 57, 751219)
    >>> parse_iso_datetime_to_utc('2013-06-06 14:13:57.751219+02:00')
    datetime.datetime(2013, 6, 6, 12, 13, 57, 751219)
    >>> as_utc_datetime(1370520837)
    datetime.datetime(2013, 6, 6, 12, 13, 57)
    >>> as_utc_datetime(1370520837.751219)
    datetime.datetime(2013, 6, 6, 12, 13, 57, 751219)
    """
    if isinstance(value, str):
        dt = parse_iso_datetime(value, prestrip=prestrip)
    elif isinstance(value, (float, int)):
        dt = _dt.datetime.fromtimestamp(value, _dt.timezone.utc)
    else:
        dt = value
    dt = datetime_utc_normalize(dt)
    assert isinstance(dt, _dt.datetime)
    assert dt.tzinfo is None
    return dt


@dataclass(frozen=True)
class DateTimeRange:

    """
    A tool to conveniently test and generate `datetime.datetime` objects
    regarding a specified time range.

    The supported constructor invocation variants are:

    * `DateTimeRange(min=<date+time>, max=<date+time>)`
    * `DateTimeRange(<date+time>, <date+time>)` (same as above)
    * `DateTimeRange(min=<date+time>)` (then `max=datetime.datetime.max`)
    * `DateTimeRange(max=<date+time>)` (then `min=datetime.datetime.min`)
    * `DateTimeRange()` (same as passing `min=datetime.datetime.min` and
      `max=datetime.datetime.max`)

    -- where `<date+time>` is a value that could be passed to the
    `as_utc_datetime()` helper function (which is also provided by
    this module), i.e.:

    * a `datetime.datetime` (either a *naive* one or with time
      zone information; in the former case UTC is assumed), or
    * a `str` being an *ISO-8601*-formatted *date+time* (if no
      time zone information is included, UTC is assumed), or
    * a `float`/`int` representing a POSIX *timestamp*.

    Also, instead of `<date+time>`, `None` can be given -- which
    is then equivalent to,  respectively, `datetime.datetime.min`
    or `datetime.datetime.max` (just like omitting the argument).

    The supported operations on `DateTimeRange` instances are:

    * `instance == other` → `bool`
    * `instance != other` → `bool`
    * `some_dict[instance]` (and any other uses as a dict key or set element)
    * `instance.min` → `datetime.datetime` (*naive*, representing UTC)
    * `instance.max` → `datetime.datetime` (*naive*, representing UTC)
    * `<date+time> in instance` → `bool`
    * `<date+time> not in instance` → `bool`
    * `instance1 in instance2` → `bool`
    * `instance1 not in instance2` → `bool`
    * `instance1.overlaps(instance2)` → `bool`
    * `instance.pick_datetime()` → `datetime.datetime` (*naive*, repr. UTC)
    * `instance.replace(min=<date+time>)` → `DateTimeRange` (with a new `min`)
    * `instance.replace(max=<date+time>)` → `DateTimeRange` (with a new `max`)
    * `instance.replace()` → `DateTimeRange` (equal to the original)
    * `instance.replace(min=<date+time>, max=<date+time>)` → `DateTimeRange`

    (note that the `replace()` method creates a completely new instance,
    *never* modifying the original one).

    A bunch of examples follow...

    ***

    Instantiation, attributes and `repr()`:

    >>> dtr = DateTimeRange(
    ...     '2013-04-11 16:06:12.123',
    ...     '2026-07-20 12:14:59.456789',
    ... )
    >>> dtr.min
    datetime.datetime(2013, 4, 11, 16, 6, 12, 123000)
    >>> dtr.max
    datetime.datetime(2026, 7, 20, 12, 14, 59, 456789)
    >>> dtr                              # doctest: +NORMALIZE_WHITESPACE
    DateTimeRange(min=datetime.datetime(2013, 4, 11, 16, 6, 12, 123000),
                  max=datetime.datetime(2026, 7, 20, 12, 14, 59, 456789))
    >>> min_only = DateTimeRange(min='2013-04-11 16:06:12.123')
    >>> min_only                         # doctest: +NORMALIZE_WHITESPACE
    DateTimeRange(min=datetime.datetime(2013, 4, 11, 16, 6, 12, 123000),
                  max=datetime.datetime(9999, 12, 31, 23, 59, 59, 999999))
    >>> max_only = DateTimeRange(max='2026-07-20 12:14:59.456789')
    >>> max_only                         # doctest: +NORMALIZE_WHITESPACE
    DateTimeRange(min=datetime.datetime(1, 1, 1, 0, 0),
                  max=datetime.datetime(2026, 7, 20, 12, 14, 59, 456789))
    >>> no_min_max = DateTimeRange()
    >>> no_min_max                       # doctest: +NORMALIZE_WHITESPACE
    DateTimeRange(min=datetime.datetime(1, 1, 1, 0, 0),
                  max=datetime.datetime(9999, 12, 31, 23, 59, 59, 999999))
    >>> DateTimeRange(                               # doctest: +ELLIPSIS
    ...     '2026-07-20 12:14:59.456789',
    ...     '2013-04-11 16:06:12.123',
    ... )
    Traceback (most recent call last):
      ...
    ValueError: min=... greater than max=...

    ***

    Testing for (in)equality:

    >>> import datetime
    >>> dtr_equiv = DateTimeRange(
    ...     min=datetime.datetime(2013, 4, 11, 16, 6, 12, 123000),
    ...     max=timestamp_from_datetime(
    ...         datetime.datetime(2026, 7, 20, 12, 14, 59, 456789)))
    >>> dtr == dtr_equiv
    True
    >>> dtr != dtr_equiv
    False
    >>> dtr == DateTimeRange(
    ...     min=datetime.datetime(2013, 4, 11, 16, 6, 12, 123001),
    ...     max=timestamp_from_datetime(     # (just one digit ^ differs)
    ...         datetime.datetime(2026, 7, 20, 12, 14, 59, 456789)))
    False
    >>> dtr == min_only
    False
    >>> dtr != min_only != max_only != no_min_max != dtr
    True
    >>> all(inst == inst
    ...     for inst in [dtr, min_only, max_only, no_min_max])
    True
    >>> not any(inst != inst
    ...         for inst in [dtr, min_only, max_only, no_min_max])
    True

    ***

    Using as a key in a dictionary:

    >>> di = {dtr: 1, min_only: 'spam', max_only: 3}
    >>> di[dtr], di[min_only], di[max_only]
    (1, 'spam', 3)
    >>> di[no_min_max] = 'bar'
    >>> di[min_only] = 'foo'
    >>> di[dtr_equiv] = 42
    >>> di[dtr], di[min_only], di[max_only]
    (42, 'foo', 3)
    >>> list(di.values())
    [42, 'foo', 3, 'bar']

    ***

    Testing *a date+time within the range* containment:

    >>> '2018-06-22 23:21:33' in dtr
    True
    >>> '2018-06-22 23:21:33' in min_only
    True
    >>> '2018-06-22 23:21:33' in max_only
    True
    >>> '2018-06-22 23:21:33' in no_min_max
    True

    >>> '1999-01-01 01:01:01.12346' in dtr
    False
    >>> '1999-01-01 01:01:01.12346' in min_only
    False
    >>> '1999-01-01 01:01:01.12346' in max_only
    True
    >>> '1999-01-01 01:01:01.12346' in no_min_max
    True

    >>> '2029-02-03T04:05:06.789' in dtr
    False
    >>> '2029-02-03T04:05:06.789' in min_only
    True
    >>> '2029-02-03T04:05:06.789' in max_only
    False
    >>> '2029-02-03T04:05:06.789' in no_min_max
    True

    >>> dtr.min in dtr
    True
    >>> (dtr.min + TIME_DELTA_ONE_MICROSECOND) in dtr
    True
    >>> (dtr.min - TIME_DELTA_ONE_MICROSECOND) in dtr
    False

    >>> timestamp_from_datetime(dtr.max) in dtr
    True
    >>> timestamp_from_datetime(dtr.max + TIME_DELTA_ONE_MICROSECOND) in dtr
    False
    >>> timestamp_from_datetime(dtr.max - TIME_DELTA_ONE_MICROSECOND) in dtr
    True

    ***

    Testing *a range within the range* containment:

    >>> DateTimeRange(dtr.min, dtr.max) in dtr
    True
    >>> DateTimeRange(dtr.min + TIME_DELTA_ONE_MICROSECOND, dtr.max) in dtr
    True
    >>> DateTimeRange(dtr.min - TIME_DELTA_ONE_MICROSECOND, dtr.max) in dtr
    False
    >>> DateTimeRange(dtr.min, dtr.max + TIME_DELTA_ONE_MICROSECOND) in dtr
    False
    >>> DateTimeRange(dtr.min, dtr.max - TIME_DELTA_ONE_MICROSECOND) in dtr
    True
    >>> dtr in no_min_max
    True
    >>> no_min_max in dtr
    False
    >>> all(inst in inst
    ...     for inst in [dtr, min_only, max_only, no_min_max])
    True

    >>> dtr25 = DateTimeRange(2, 5)  # (back in January 1970...) :)
    >>> dtr25.min
    datetime.datetime(1970, 1, 1, 0, 0, 2)
    >>> dtr25.max
    datetime.datetime(1970, 1, 1, 0, 0, 5)
    >>> all(DateTimeRange(mi, ma) in dtr25
    ...     for mi, ma in [
    ...         (2, 5),                  # equal to `dr25`
    ...         (2, 4), (3, 4), (3, 5),  # contained in `dr25`
    ...     ])
    True
    >>> not any(DateTimeRange(mi, ma) in dtr25
    ...         for mi, ma in [
    ...             (0, 1), (6, 7),      # not overlapping with `dr25`
    ...             (0, 2), (5, 7),      # overlapping with `dr25` at edge
    ...             (0, 3), (4, 7),      # overlapping with `dr25` in some area
    ...             (0, 5), (2, 7), (0, 7)  # containing entire `dr25` and more
    ...         ])
    True

    >>> (dtr in dtr25) or (dtr25 in dtr)
    False
    >>> dtr25 in no_min_max
    True
    >>> no_min_max in dtr25
    False

    ***

    Testing for overlapping ranges (using `overlaps()`):

    >>> all(dtr25.overlaps(DateTimeRange(mi, ma))
    ...     and DateTimeRange(mi, ma).overlaps(dtr25)
    ...     for mi, ma in [
    ...         (2, 5),                  # equal to `dr25`
    ...         (2, 4), (3, 4), (3, 5),  # contained in `dr25`
    ...         (0, 2), (5, 7),          # overlapping with `dr25` at edge
    ...         (0, 3), (4, 7),          # overlapping with `dr25` in some area
    ...         (0, 5), (2, 7), (0, 7)   # containing entire `dr25` and more
    ...     ])
    True
    >>> not any(DateTimeRange(mi, ma).overlaps(dtr25)
    ...         or dtr25.overlaps(DateTimeRange(mi, ma))
    ...         for mi, ma in [(0, 1), (6, 7)])  # not overlapping with `dr25`
    True
    >>> dtr.overlaps(dtr25) or dtr25.overlaps(dtr)
    False
    >>> dtr.overlaps(no_min_max)
    True
    >>> no_min_max.overlaps(dtr)
    True
    >>> all(inst.overlaps(inst)
    ...     for inst in [dtr, dtr25, min_only, max_only, no_min_max])
    True

    ***

    Generating a random *date+time* within the range (using
    `pick_datetime()`):

    >>> isinstance(dtr.pick_datetime(), datetime.datetime)
    True
    >>> random_dt_collection = [dtr.pick_datetime() for _ in range(100)]
    >>> len(set(random_dt_collection)) >= 95  # (almost certainly: 100)
    True
    >>> all(dtr.min <= dt <= dtr.max for dt in random_dt_collection)
    True

    ***

    Creating a more or less similar instance (using `replace()`):

    >>> dtr.replace(min='2025-05-25 05:25:25')  # doctest: +NORMALIZE_WHITESPACE
    DateTimeRange(min=datetime.datetime(2025, 5, 25, 5, 25, 25),
                  max=datetime.datetime(2026, 7, 20, 12, 14, 59, 456789))
    >>> dtr.replace(max='2027-07-27 07:27:27')  # doctest: +NORMALIZE_WHITESPACE
    DateTimeRange(min=datetime.datetime(2013, 4, 11, 16, 6, 12, 123000),
                  max=datetime.datetime(2027, 7, 27, 7, 27, 27))
    >>> dtr.replace()                           # doctest: +NORMALIZE_WHITESPACE
    DateTimeRange(min=datetime.datetime(2013, 4, 11, 16, 6, 12, 123000),
                  max=datetime.datetime(2026, 7, 20, 12, 14, 59, 456789))
    >>> dtr.replace(min='2025-05-25 05:25:25',  # doctest: +NORMALIZE_WHITESPACE
    ...             max='2027-07-27 07:27:27')
    DateTimeRange(min=datetime.datetime(2025, 5, 25, 5, 25, 25),
                  max=datetime.datetime(2027, 7, 27, 7, 27, 27))
    >>> dtr  # <- Has *never* been modified     # doctest: +NORMALIZE_WHITESPACE
    DateTimeRange(min=datetime.datetime(2013, 4, 11, 16, 6, 12, 123000),
                  max=datetime.datetime(2026, 7, 20, 12, 14, 59, 456789))
    """

    #
    # Public interface

    min: Final[_dt.datetime]
    max: Final[_dt.datetime]

    @overload
    def __init__(
        self,
        min: _dt.datetime | str | float | int | None,
        max: _dt.datetime | str | float | int | None,
        /,
    ): ...

    @overload
    def __init__(
        self,
        *,
        min: _dt.datetime | str | float | int | None = None,
        max: _dt.datetime | str | float | int | None = None,
    ): ...

    def __init__(
        self,
        min: _dt.datetime | str | float | int | None = None,
        max: _dt.datetime | str | float | int | None = None,
    ):
        min = self._as_normalized_datetime(min, if_none=_dt.datetime.min)
        max = self._as_normalized_datetime(max, if_none=_dt.datetime.max)
        if min > max:
            raise ValueError(f'{min=!a} greater than {max=!a}')
        # Need to circumvent dataclass's `frozen=True`
        _setattr = super().__setattr__
        _setattr('min', min)
        _setattr('max', max)

    def __contains__(
        self,
        val: DateTimeRange | _dt.datetime | str | float | int,
    ) -> bool:
        """Check whether a *date+time* or range falls within this range."""
        if isinstance(val, DateTimeRange):
            utc = datetime_utc_normalize   # Just in case (if a subclass...)
            return self.min <= utc(val.min) and utc(val.max) <= self.max
        return self.min <= as_utc_datetime(val) <= self.max

    def overlaps(self, other: DateTimeRange) -> bool:
        """Check whether a range has any common part with this range."""
        utc = datetime_utc_normalize   # Just in case (if a subclass...)
        return self.min <= utc(other.max) and utc(other.min) <= self.max

    def pick_datetime(self) -> _dt.datetime:
        """Get a random *date+time* within this range."""
        offset_max = (self.max - self.min).total_seconds()
        offset_random = random.uniform(0, offset_max)
        dt = self.min + _dt.timedelta(seconds=offset_random)
        assert self.min <= dt <= self.max
        assert dt.tzinfo is None
        return dt

    def replace(
        self,
        *,
        min: _dt.datetime | str | float | int | None = None,
        max: _dt.datetime | str | float | int | None = None,
    ) -> Self:
        """Get a new range based on this one, with some stuff replaced."""
        if min is None:
            min = self.min
        if max is None:
            max = self.max
        return self.__class__(min, max)

    #
    # Internals

    @staticmethod
    def _as_normalized_datetime(
        val: _dt.datetime | str | float | int | None,
        if_none: _dt.datetime,
    ) -> _dt.datetime:
        if val is None:
            val = if_none
        val = as_utc_datetime(val)
        assert isinstance(val, _dt.datetime)
        assert val.tzinfo is None
        return val


if __name__ == '__main__':
    run_module_doctests()
