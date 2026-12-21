from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from scholarradar.daily import EmptyRelease, PendingRelease, _ArxivConnection, add_atom, collect, download, main, read_rss


DAY = "Wed, 09 Dec 2026 00:00:00 -0500"


def feed(category, day=DAY):
    return f'''<rss xmlns:arxiv="http://arxiv.org/schemas/atom"
               xmlns:dc="http://purl.org/dc/elements/1.1/"><channel>
      <title>{category} updates on arXiv.org</title>
      <lastBuildDate>Thu, 10 Dec 2026 05:21:54 +0000</lastBuildDate><pubDate>{day}</pubDate>
      <item><guid>oai:arXiv.org:2612.00123v1</guid><title>New paper</title>
        <pubDate>{day}</pubDate><category>{category}</category><category>cs.LG</category>
        <arxiv:announce_type>new</arxiv:announce_type><dc:creator>A. Doe, J. Chen</dc:creator>
        <description>arXiv:2612.00123v1 Announce Type: new\n Abstract: New study.</description>
      </item>
      <item><guid>oai:arXiv.org:2501.00123v1</guid><pubDate>{day}</pubDate>
        <arxiv:announce_type>cross</arxiv:announce_type></item>
    </channel></rss>'''


class DailyTests(TestCase):
    @patch("scholarradar.daily.time.sleep")
    @patch.dict("os.environ", SCHOLARRADAR_ARXIV_PROXY="proxy.test:7897")
    def test_direct_and_single_connect_fallback(self, sleep):
        url = "https://rss.arxiv.org/rss/cs"
        with patch("scholarradar.daily.HTTPSConnection.connect", side_effect=TimeoutError) as connect:
            with self.assertRaises(URLError):
                download(url)
            self.assertEqual(connect.call_count, 2)
        with patch("scholarradar.daily.HTTPSConnection.connect"):
            connection = _ArxivConnection("rss.arxiv.org")
            connection.sock = Mock()
            connection.connect()
            connection.sock.settimeout.assert_called_once_with(30)
        with patch("scholarradar.daily.build_opener") as build:
            start = build.return_value.open
            start.return_value.read.return_value = b"ok"
            self.assertEqual(download(url), b"ok")
            self.assertEqual(start.call_args.kwargs["timeout"], 5)
            self.assertEqual(start.call_args.args[0].host, "rss.arxiv.org")
            for error in (TimeoutError(), HTTPError(url, 429, "", {}, None), HTTPError(url, 503, "", {}, None)):
                start.reset_mock()
                start.side_effect = error
                with self.assertRaises(type(error)):
                    download(url)
                start.assert_called_once()

    @patch("scholarradar.daily.datetime")
    def test_empty_weekday_can_precede_real_items(self, clock):
        clock.now.return_value = datetime.fromisoformat("2026-12-09T13:20+08:00")
        empty = feed("cs.DS").split("<item>")[0] + "</channel></rss>"
        with patch("scholarradar.daily.download", side_effect=[empty, feed("cs.DS"), empty]):
            with self.assertRaisesRegex(PendingRelease, "等待发布"):
                collect(["cs.DS"])
            self.assertEqual(len(collect(["cs.DS"])["papers"]), 1)
            clock.now.return_value = datetime.fromisoformat("2026-12-12T13:20+08:00")
            with self.assertRaises(EmptyRelease):
                collect(["cs.DS"])

    def test_first_release_and_submission_are_separate(self):
        day, _, counts, papers = read_rss(feed("cs.DS"), "cs.DS")
        self.assertEqual((day, counts["new"], counts["cross"]), ("2026-12-09", 1, 1))
        paper, = papers
        self.assertIsNone(paper["submitted_at"])
        self.assertEqual(paper["primary_category"], "cs.DS")
        self.assertEqual(paper["authors"], [{"name": "A. Doe"}, {"name": "J. Chen"}])
        atom = '''<feed xmlns="http://www.w3.org/2005/Atom"
                        xmlns:arxiv="http://arxiv.org/schemas/atom">
          <entry><id>https://arxiv.org/abs/2612.00123v2</id>
            <published>2026-11-30T12:28:00Z</published><author><name>Wrong version</name></author>
          </entry>
          <entry><id>https://arxiv.org/abs/2612.00123v1</id>
            <published>2026-12-08T15:28:00Z</published><arxiv:primary_category term="cs.DS"/>
            <author><name>J. Chen</name><arxiv:affiliation>Inria</arxiv:affiliation></author>
          </entry></feed>'''
        add_atom(papers, [atom])
        self.assertEqual(paper["submitted_at"], "2026-12-08T15:28:00Z")
        self.assertEqual(paper["authors"], [{"name": "J. Chen", "affiliations": ["Inria"]}])
        self.assertEqual(paper["abstract"], "New study.")

    def test_mixed_feed_dates_fail(self):
        with TemporaryDirectory() as directory:
            saved = Path(directory)
            (saved / "cs.DS.xml").write_text(feed("cs.DS"))
            (saved / "cs.LG.xml").write_text(feed("cs.LG", "Tue, 08 Dec 2026 00:00:00 -0500"))
            with self.assertRaisesRegex(ValueError, "cs.LG returned 2026-12-08"):
                collect(["cs.DS", "cs.LG"], rss_dir=saved)

    def test_cli_fails_when_requested_atom_metadata_is_missing(self):
        day = {"papers": [{"paper_id": "2612.00123", "submitted_at": None}]}
        with patch("scholarradar.daily.collect", return_value=day), \
                patch("scholarradar.daily.fetch_atom", return_value=[]), \
                patch("sys.argv", ["daily", "--atom"]):
            with self.assertRaises(SystemExit) as error:
                main()
        self.assertEqual(error.exception.code, 2)
