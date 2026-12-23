"""Checks on what Clearstream will and won't load. No internet needed.

Run from the repository folder:  python -m unittest discover tests
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from clearstream import config, netutil, sources  # noqa: E402


def row(channel, url, **extra):
    return {"channel": channel, "url": url, "feed": "SD", "labels": [], "referrer": None,
            "user_agent": None, **extra}


def load(streams, blocklist=()):
    data = {"streams": streams, "blocklist": list(blocklist)}
    with mock.patch.object(sources, "_iptv_org", lambda name, force: data[name]):
        return sources.load_free_channels()


AJE = "https://live-hls-apps-aje-fa.getaj.net/AJE/index.m3u8"
AJA = "https://live-hls-apps-aja-fa.getaj.net/AJA/index.m3u8"


class BuiltInChannels(unittest.TestCase):
    def test_official_stream_is_loaded(self):
        chs = load([row("AlJazeera.qa", AJE, feed="English")])
        self.assertEqual([(c.name, c.streams[0].url) for c in chs], [("Al Jazeera English", AJE)])

    def test_languages_stay_separate(self):
        chs = load([row("AlJazeera.qa", AJE, feed="English"), row("AlJazeera.qa", AJA, feed="Arabic")])
        self.assertEqual({c.name: [s.url for s in c.streams] for c in chs},
                         {"Al Jazeera English": [AJE], "Al Jazeera Arabic": [AJA]})

    def test_unlisted_channels_are_ignored(self):
        self.assertEqual(load([
            row("beINSports1.qa", "https://edge.example.net/bein1/index.m3u8"),
            row("beINSports1.qa", "https://live-hls-apps-aje-fa.getaj.net/bein1/index.m3u8"),
            row("beINSPORTSXTRA.us", "https://bein-xtra-bein.amagi.tv/playlist.m3u8"),
            row("SkySportsF1.uk", "https://cdn.example.akamaized.net/f1/index.m3u8")]), [])

    def test_other_hosts_are_ignored(self):
        for url in ("https://restream.example.com/AJE/index.m3u8",
                    "https://getaj.net.example.com/AJE/index.m3u8",
                    "https://notgetaj.net/AJE/index.m3u8",
                    "https://example.akamaized.net/AJE/index.m3u8",
                    "http://live-hls-apps-aje-fa.getaj.net/AJE/index.m3u8",
                    "https://203.0.113.5/AJE/index.m3u8"):
            with self.subTest(url):
                self.assertEqual(load([row("AlJazeera.qa", url, feed="English")]), [])

    def test_streams_needing_a_disguise_are_ignored(self):
        self.assertEqual(load([row("AlJazeera.qa", AJE, feed="English", referrer="https://example.com/"),
                               row("AlJazeera.qa", AJE, feed="English", user_agent="Mozilla/5.0")]), [])

    def test_blocklisted_channel_is_dropped(self):
        self.assertEqual(load([row("AlJazeera.qa", AJE, feed="English")], [{"channel": "AlJazeera.qa"}]), [])

    def test_best_quality_first(self):
        base = "https://live.france24.com/hls/live/1/F24_EN_HI_HLS/master"
        urls = [base + "_500.m3u8", base + ".m3u8", base + "_2300.m3u8"]
        chs = load([row("France24.fr", u, feed="English") for u in urls])
        self.assertEqual([s.url for s in chs[0].streams], [base + ".m3u8", base + "_2300.m3u8", base + "_500.m3u8"])

    def test_list_is_well_formed(self):
        self.assertEqual(len({v.key for v in sources.VETTED}), len(sources.VETTED))
        shared = {"akamaized.net", "akamaihd.net", "cloudfront.net", "amazonaws.com", "amagi.tv", "wurl.com"}
        for v in sources.VETTED:
            with self.subTest(v.name):
                self.assertTrue(v.official.startswith("https://"))
                self.assertIn(v.country, config.COUNTRY_NAMES)
                self.assertFalse(shared & set(v.hosts), "whole shared hosting services aren't allowed")


class UserPlaylists(unittest.TestCase):
    def test_public_collections_are_recognised(self):
        for url in ("https://iptv-org.github.io/iptv/index.m3u",
                    "https://raw.githubusercontent.com/iptv-org/iptv/master/streams/qa.m3u",
                    "https://IPTV-ORG.GITHUB.IO/iptv/categories/sports.m3u",
                    "http://i.mjh.nz/all/raw-tv.m3u8"):
            with self.subTest(url):
                self.assertTrue(sources.is_public_playlist(url))

    def test_providers_are_not(self):
        for url in ("https://tv.example.com/get.php?username=a&password=b&type=m3u",
                    "http://provider.example.net:8080/playlist.m3u", "https://notgithub.io/list.m3u"):
            with self.subTest(url):
                self.assertFalse(sources.is_public_playlist(url))

    def test_saved_public_collection_is_refused_without_a_download(self):
        with mock.patch.object(netutil, "fetch") as fetch, self.assertRaises(netutil.FetchError):
            sources._load_m3u_url({"id": "x", "name": "x"}, {"url": "https://iptv-org.github.io/iptv/index.m3u"})
        fetch.assert_not_called()

    def test_provider_playlist_still_loads(self):
        text = '#EXTM3U\n#EXTINF:-1 group-title="Sport",Example Tennis HD\nhttps://tv.example.com/1.m3u8\n'
        with mock.patch.object(netutil, "fetch", return_value=text.encode()):
            chs, _, secure = sources._load_m3u_url({"id": "x", "name": "Mine"}, {"url": "https://tv.example.com/a.m3u"})
        self.assertTrue(secure)
        self.assertEqual([(c.name, c.groups, c.free) for c in chs], [("Example Tennis HD", {"Tennis"}, False)])


if __name__ == "__main__":
    unittest.main()
