# Copyright (c) 2013-2026 NASK. All rights reserved.

import unittest

from n6datasources.parsers.base import BaseParser
from n6datasources.parsers.zoneh import ZonehRssParser
from n6datasources.tests.parsers._parser_test_mixin import ParserTestMixin


class TestZonehRssParser(ParserTestMixin, unittest.TestCase):

    PARSER_SOURCE = 'zoneh.rss'
    PARSER_CLASS = ZonehRssParser
    PARSER_BASE_CLASS = BaseParser
    PARSER_CONSTANT_ITEMS = {
        'restriction': 'public',
        'confidence': 'low',
        'category': 'deface',
    }

    def cases(cls):
        yield (
            # 1st case, valid: UTC offset: 00:00
            b'[["http://example1.com/whatever.txt", "http://example1.com/abc.txt '
            b'notified by AbcdGuy", "Tue, 19 Jul 2016 14:48:17 +0000"],'

            # 2nd case, valid: UTC offset: +10:00
            b'["http://example2.com/abc.txt", "http://example2.com/'
            b'abc.txt notified by AbcdGuy", "Tue, 19 Jul 2016 14:51:14 +1000"],'

            # 3rd case, valid: UTC offset: -12:30
            b'["http://example3.com/?options=content&amp;amp;id=18",'
            b'"http://example3.com/?options=content&amp;amp;id=18 notified by '
            b'Example Imagined Cyber Army", "Sun, 15 Feb 2015 21:03:51 -1230"],'

            # 4th case, valid: missing field 'pubDate' in RSS stream
            b'["http://example4.com", "http://example4.com notified by '
            b'example_guy",""],'

            # 5th case, invalid: empty 'title' field
            b'["", "http://something-wrong1.com notified by '
            b'Another Guy", "Mon, 16 Feb 2015 13:01:58 +0000"],'

            # 6th case, valid: ftp protocol
            b'["ftp://example5.com/example.txt", "ftp://example5.com/example.txt'
            b' notified by SampleExampleGuy", "Tue, 10 Feb 2015 23:50:59 +0000"],'

            # 7th case, invalid: no protocol (aka scheme)
            b'["example6.com", "example6.com/'
            b'example-example/index.html notified by ExampleGuy]", "Fri, 13 Feb 2015 18:54:23 -0400"],'

            # 8th case, valid: https protocol
            b'["https://example7.com", "https://example7.com '
            b'notified by ex-am-pl-eR", "Sun, 01 Feb 2015 22:42:01 +0500"]]',

            [
                dict(
                    url="http://example1.com/whatever.txt",
                    time="2016-07-19 14:48:17",
                ),
                dict(
                    url="http://example2.com/abc.txt",
                    time="2016-07-19 04:51:14",
                ),
                dict(
                    url="http://example3.com/?options=content&amp;amp;id=18",
                    time="2015-02-16 09:33:51",
                ),
                dict(
                    url="http://example4.com",
                    time=cls.message_created,
                ),
                dict(
                    url="ftp://example5.com/example.txt",
                    time="2015-02-10 23:50:59",
                ),
                dict(
                    url="https://example7.com",
                    time="2015-02-01 17:42:01",
                ),
            ]
        )
