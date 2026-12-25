"""Nyaa.si search on the stdlib (RSS over urllib), no network.

Guards: the nyaapy client it replaced had no timeout, so a stalled nyaa.si
hung SearchJob forever. Checks the request (URL quoting, User-Agent,
timeout), that network errors and timeouts (connecting or reading) become a
ConnectionError the GUI shows, and the RSS parsing: field mapping, counts
and flags, nyaapy's magnet format, the result limit and broken feeds.
"""

from __future__ import annotations

import io
import unittest
import urllib.error
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import helpers  # noqa: F401  (isolates HOME/TEMP)

from nyaatorrent.backend import search as nyaa
from nyaatorrent.backend.models import SearchResult

HASH_A = "a" * 40
HASH_B = "b" * 40


def _item(
    title: str,
    info_hash: str,
    seeders: str = "12",
    leechers: str = "3",
    trusted: str = "No",
    remake: str = "No",
    view: int = 1,
) -> str:
    return f"""
    <item>
      <title>{title}</title>
      <link>https://nyaa.si/download/{view}.torrent</link>
      <guid isPermaLink="true">https://nyaa.si/view/{view}</guid>
      <pubDate>Fri, 25 Dec 2026 10:00:00 -0000</pubDate>
      <nyaa:seeders>{seeders}</nyaa:seeders>
      <nyaa:leechers>{leechers}</nyaa:leechers>
      <nyaa:downloads>100</nyaa:downloads>
      <nyaa:infoHash>{info_hash}</nyaa:infoHash>
      <nyaa:categoryId>1_2</nyaa:categoryId>
      <nyaa:category>Anime - English-translated</nyaa:category>
      <nyaa:size>1.2 GiB</nyaa:size>
      <nyaa:comments>0</nyaa:comments>
      <nyaa:trusted>{trusted}</nyaa:trusted>
      <nyaa:remake>{remake}</nyaa:remake>
      <description><![CDATA[<a href="https://nyaa.si/view/{view}">#{view}</a>]]></description>
    </item>"""


def _feed(*items: str) -> bytes:
    return f"""<?xml version="1.0" encoding="utf-8"?>
<rss xmlns:atom="http://www.w3.org/2005/Atom"
     xmlns:nyaa="https://nyaa.si/xmlns/nyaa" version="2.0">
  <channel>
    <title>Nyaa - Home - Torrent File RSS</title>
    <link>https://nyaa.si/</link>
    {"".join(items)}
  </channel>
</rss>""".encode()


class Parse(unittest.TestCase):
    def test_fields(self):
        title = "[Group] Show & Friends - 01 [1080p].mkv"
        xml_title = title.replace("&", "&amp;")
        (r,) = nyaa.parse_rss(_feed(_item(xml_title, HASH_A, view=1234)))
        self.assertIsInstance(r, SearchResult)
        self.assertEqual(r.name, title)
        self.assertEqual(r.category, "1_2")  # nyaapy's categoryId
        self.assertEqual(r.size, "1.2 GiB")
        self.assertEqual(r.date, "Fri, 25 Dec 2026 10:00:00 -0000")
        self.assertEqual(r.download_url, "https://nyaa.si/download/1234.torrent")
        self.assertEqual(r.url, "https://nyaa.si/view/1234")
        self.assertEqual((r.seeders, r.leechers), (12, 3))
        self.assertIsInstance(r.seeders, int)
        self.assertFalse(r.trusted)
        self.assertFalse(r.remake)

    def test_counts_and_flags(self):
        # (seeders, leechers, trusted, remake) as Nyaa sends them -> fields
        cases = [
            (("", "?", "No", "No"), (0, 0, False, False)),
            (("5", "1", "Yes", "No"), (5, 1, True, False)),
            (("5", "1", "No", "Yes"), (5, 1, False, True)),
            (("5", "1", "Yes", "Yes"), (5, 1, False, True)),  # a remake isn't trusted
        ]
        for (seeders, leechers, trusted, remake), expected in cases:
            with self.subTest(expected):
                (r,) = nyaa.parse_rss(
                    _feed(_item("x", HASH_A, seeders, leechers, trusted, remake))
                )
                self.assertEqual((r.seeders, r.leechers, r.trusted, r.remake), expected)

    def test_magnet(self):
        # the exact string nyaapy's magnet_builder made (%20, not +)
        expected = (
            f"magnet:?xt=urn:btih:{HASH_A}&dn=Show%20-%2001"
            "&tr=http%3A%2F%2Fnyaa.tracker.wf%3A7777%2Fannounce"
            "&tr=udp%3A%2F%2Fopen.stealth.si%3A80%2Fannounce"
            "&tr=udp%3A%2F%2Ftracker.opentrackr.org%3A1337%2Fannounce"
            "&tr=udp%3A%2F%2Fexodus.desync.com%3A6969%2Fannounce"
            "&tr=udp%3A%2F%2Ftracker.torrent.eu.org%3A451%2Fannounce"
        )
        self.assertEqual(nyaa.magnet_link(HASH_A, "Show - 01"), expected)
        (r,) = nyaa.parse_rss(_feed(_item("[G] A B &amp; C #1", HASH_A)))
        query = parse_qs(r.magnet.split("?", 1)[1])
        self.assertEqual(query["dn"], ["[G] A B & C #1"])  # "&", "#" can't cut it

    def test_limit_and_items_without_a_hash(self):
        feed = _feed(*(_item(f"n{i}", HASH_A, view=i) for i in range(5)))
        self.assertEqual([r.name for r in nyaa.parse_rss(feed, 2)], ["n0", "n1"])
        self.assertEqual(len(nyaa.parse_rss(feed)), 5)
        results = nyaa.parse_rss(_feed(_item("no hash", ""), _item("ok", HASH_B)))
        self.assertEqual([r.name for r in results], ["ok"])
        self.assertEqual(nyaa.parse_rss(_feed()), [])

    def test_broken_feed(self):
        for data in (b"", b"<html><body>502 Bad Gateway", b"<rss><channel><item>"):
            with self.subTest(data=data), self.assertRaises(ValueError) as ctx:
                nyaa.parse_rss(data)
            self.assertIn("Nyaa.si", str(ctx.exception))


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class Request(unittest.TestCase):
    def test_url(self):
        url = nyaa.search_url(1, 2, "Show & Co #1 100%", filters=2)
        parts = urlsplit(url)
        self.assertEqual(
            (parts.scheme, parts.netloc, parts.path), ("https", "nyaa.si", "/")
        )
        self.assertEqual(
            parse_qs(parts.query, keep_blank_values=True),
            {
                "f": ["2"],
                "c": ["1_2"],
                "q": ["Show & Co #1 100%"],
                "s": ["id"],
                "o": ["desc"],
                "page": ["rss"],
            },
        )
        self.assertNotIn("#", url)

    def test_search_sends_timeout_and_user_agent(self):
        feed = _feed(*(_item(f"n{i}", HASH_A, view=i) for i in range(4)))
        with mock.patch.object(
            nyaa.urllib.request, "urlopen", return_value=_Response(feed)
        ) as urlopen:
            results = nyaa.search(1, 2, "show", limit=3, filters=1)
        self.assertEqual(len(results), 3)
        (request,), kwargs = urlopen.call_args
        self.assertEqual(kwargs["timeout"], nyaa.TIMEOUT)
        self.assertEqual(request.full_url, nyaa.search_url(1, 2, "show", 1))
        self.assertEqual(request.get_header("User-agent"), nyaa.USER_AGENT)

    def test_errors_become_connection_errors(self):
        reading_times_out = mock.MagicMock()
        reading_times_out.__enter__.return_value.read.side_effect = TimeoutError(
            "timed out"
        )
        # (text in the message, how urlopen fails)
        errors = [
            ("timed out", {"side_effect": TimeoutError("timed out")}),
            (
                "getaddrinfo",
                {"side_effect": urllib.error.URLError(OSError("getaddrinfo failed"))},
            ),
            (
                "503",
                {
                    "side_effect": urllib.error.HTTPError(
                        "https://nyaa.si/", 503, "Service Unavailable", {}, None
                    )
                },
            ),
            ("reset", {"side_effect": ConnectionResetError("reset by peer")}),
            ("timed out", {"return_value": reading_times_out}),
        ]
        for text, urlopen in errors:
            with (
                self.subTest(text, **urlopen),
                mock.patch.object(nyaa.urllib.request, "urlopen", **urlopen),
                self.assertRaises(ConnectionError) as ctx,
            ):
                nyaa.search(1, 2, "show")
            self.assertIn("Nyaa.si search failed", str(ctx.exception))
            self.assertIn(text, str(ctx.exception))


class SearchJobError(unittest.TestCase):
    """A failed search reaches the GUI as an error message (SearchJob)."""

    def test_error_message(self):
        from nyaatorrent.gui.task_manager import SearchJob

        job = SearchJob("id", 1, 2, "show", 10)
        errors = []
        job.emit_error = errors.append
        job.emit_result = lambda result: self.fail("no result expected")
        with mock.patch.object(
            nyaa.urllib.request, "urlopen", side_effect=TimeoutError("timed out")
        ):
            job.run()
        self.assertEqual(len(errors), 1)
        self.assertIn("timed out", errors[0])


if __name__ == "__main__":
    unittest.main()
