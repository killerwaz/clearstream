"""Channel sources: a short, hand-checked list of official free channels, and the user's own playlists.

Nothing in a playlist is ever executed. We read names, a few known attributes and http(s) stream
addresses; every other line (including player options that could write files) is ignored.
"""
import json
import logging
import os
import re
import time
import urllib.parse
from dataclasses import dataclass, field

from . import config, netutil

log = logging.getLogger(__name__)

IPTV_ORG_API = "https://iptv-org.github.io/api/"
FREE_CACHE_TTL = 24 * 3600
SPORT_GROUPS = ("Football", "Tennis", "Cricket")


@dataclass
class Stream:
    url: str
    user_agent: str = ""
    referrer: str = ""
    note: str = ""
    status: str = "unknown"          # unknown / ok / dead


@dataclass
class Channel:
    key: str
    name: str
    country: str
    groups: set
    source: str
    free: bool
    epg_id: str = ""
    streams: list = field(default_factory=list)

    @property
    def status(self):
        states = {s.status for s in self.streams}
        if "ok" in states:
            return "ok"
        if states == {"dead"}:
            return "dead"
        return "unknown"

    def ordered_streams(self):
        rank = {"ok": 0, "unknown": 1, "dead": 2}
        return sorted(self.streams, key=lambda s: rank[s.status])


# --- Grouping -------------------------------------------------------------------------------

_FOOTBALL = re.compile(r"football|soccer|f[uú]tbol|fifa|golazo|\bbein\b|la ?liga|premier league|\bepl\b|"
                       r"uefa|serie a|bundesliga|ligue 1|\bmls\b|\bmutv\b|\blfc\b|talksport|\bgoal", re.I)
_TENNIS = re.compile(r"tennis|\batp\b|\bwta\b|wimbledon|roland.?garros|\bus open\b", re.I)
_CRICKET = re.compile(r"cricket|willow|\bipl\b|\bpsl\b|\bbpl\b|\bicc\b|\bashes\b|\bt20\b", re.I)
_NEWS = re.compile(r"\bnews\b|\bcnn\b|al ?jazeera|al arabiya|\bndtv\b|\bwion\b|aaj tak|samachar|khabar|"
                   r"bloomberg|\bcnbc\b|c-?span|france ?24|euronews|\bdw\b", re.I)
_SPORT = re.compile(r"sport|\bespn\b|\bnfl\b|\bnba\b|\bnhl\b|\bmlb\b|golf|racing|\bf1\b|motor|boxing|"
                    r"\bufc\b|\bmma\b|\bwwe\b|\bdazn\b|\btnt\b|\bpga\b|rugby|kabaddi", re.I)
_SPECIFIC = (("Football", _FOOTBALL), ("Tennis", _TENNIS), ("Cricket", _CRICKET))

def classify(text):
    groups = {name for name, rx in (("News", _NEWS),) + _SPECIFIC if rx.search(text)}
    if _SPORT.search(text) and not groups.intersection(SPORT_GROUPS):
        groups.add("Sports")
    return groups or {"Other"}


# --- Built-in channels: a short, hand-checked list -------------------------------------------
#
# Every channel here was checked by hand against two rules:
#   1. the broadcaster itself streams the channel free on its own website (the "official" page);
#   2. the video comes from the broadcaster's own servers (the "hosts"), not a third party's.
# iptv-org is used only to look up the current addresses of these channels. Anything it lists that
# isn't here, or that is served from another host, is ignored. General-purpose hosting services that
# anyone can rent are never accepted as a whole; only a broadcaster's own named host on them is.
#
# To add a channel, check both rules first, then add it with its official page.

@dataclass(frozen=True)
class Vetted:
    key: str
    name: str
    country: str
    group: str
    channel: str             # iptv-org channel id
    hosts: tuple             # exact host names, or a domain the broadcaster owns
    official: str            # the broadcaster's own live page
    feed: str = ""           # iptv-org feed, where one id covers several languages


VETTED = (
    Vetted("abc-news-live", "ABC News Live", "US", "News", "ABCNewsLive1.us",
           ("abcnews-livestreams.akamaized.net", "abcnews-streams.akamaized.net"), "https://abcnews.go.com/Live"),
    Vetted("africanews", "Africanews English", "FR", "News", "AfricanewsEnglish.fr",
           ("cdn-euronews.akamaized.net",), "https://www.africanews.com/live/"),
    Vetted("al-arabiya", "Al Arabiya", "AE", "News", "Alarabiya.ae",
           ("alarabiya.net",), "https://www.alarabiya.net/live-stream"),
    Vetted("al-hadath", "Al Hadath", "SA", "News", "AlHadath.sa",
           ("alarabiya.net",), "https://www.alhadath.net/live-stream"),
    Vetted("al-jazeera-arabic", "Al Jazeera Arabic", "QA", "News", "AlJazeera.qa",
           ("getaj.net",), "https://www.aljazeera.net/video/live", "Arabic"),
    Vetted("al-jazeera-english", "Al Jazeera English", "QA", "News", "AlJazeera.qa",
           ("getaj.net",), "https://www.aljazeera.com/live", "English"),
    Vetted("al-jazeera-mubasher", "Al Jazeera Mubasher", "QA", "News", "AlJazeeraMubasher.qa",
           ("getaj.net",), "https://www.aljazeeramubasher.net/live"),
    Vetted("cbs-news", "CBS News 24/7", "US", "News", "CBSNews247.us",
           ("cbsnews.com",), "https://www.cbsnews.com/live/"),
    Vetted("dunya-news", "Dunya News", "PK", "News", "DunyaNews.pk",
           ("dunyanews.tv",), "https://dunyanews.tv/live/"),
    Vetted("dw-english", "DW English", "DE", "News", "DW.de",
           ("dwamdstream102.akamaized.net",), "https://www.dw.com/en/live-tv/channel-english", "English"),
    Vetted("euronews-english", "Euronews English", "FR", "News", "EuronewsEnglish.fr",
           ("cdn-euronews.akamaized.net",), "https://www.euronews.com/live"),
    Vetted("france-24-english", "France 24 English", "FR", "News", "France24.fr",
           ("france24.com",), "https://www.france24.com/en/live", "English"),
    Vetted("india-today", "India Today", "IN", "News", "IndiaToday.in",
           ("indiatodaylive.akamaized.net",), "https://www.indiatoday.in/livetv"),
    Vetted("nhk-world", "NHK World-Japan", "JP", "News", "NHKWorldJapan.jp",
           ("nhkworld.jp",), "https://www3.nhk.or.jp/nhkworld/en/live_tv/"),
    Vetted("sky-news-arabia", "Sky News Arabia", "AE", "News", "SkyNewsArabia.ae",
           ("skynewsarabia.com",), "https://www.skynewsarabia.com/livestream"),
)


def _host_matches(host, suffixes):
    return any(host == s or host.endswith("." + s) for s in suffixes)


def _official_stream(v, s):
    url = (s.get("url") or "").strip()
    return (s.get("channel") == v.channel and (not v.feed or s.get("feed") == v.feed)
            and url.lower().startswith("https://") and _host_matches(netutil.host_of(url), v.hosts)
            # A stream that only answers to a disguised player isn't being offered to this one.
            and not s.get("referrer") and not s.get("user_agent"))


# --- Current addresses for the built-in channels (iptv-org public API) -----------------------

def _iptv_org(name, force):
    path = os.path.join(config.CACHE_DIR, f"iptvorg_{name}.json")
    fresh = os.path.exists(path) and time.time() - os.path.getmtime(path) < FREE_CACHE_TTL
    if not force and fresh:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    try:
        data = netutil.fetch(IPTV_ORG_API + name + ".json", max_bytes=80 * 1024 * 1024)
        obj = json.loads(data)
        with open(path, "wb") as f:
            f.write(data)
        return obj
    except (netutil.FetchError, ValueError):
        if os.path.exists(path):
            log.warning("Using older cached copy of iptv-org %s", name)
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        raise


def _bitrate(url):
    """The bitrate in addresses such as master_2300.m3u8; the all-qualities address counts as highest."""
    m = re.search(r"_(\d+)\.m3u8", url)
    return int(m.group(1)) if m else 10 ** 9


def load_free_channels(force=False):
    streams = _iptv_org("streams", force)
    blocked = {b.get("channel") for b in _iptv_org("blocklist", force)}
    result = []
    for v in VETTED:
        if v.channel in blocked:     # the rights holder asked iptv-org to stop listing it
            continue
        ch = Channel(key="free:" + v.key, name=v.name, country=v.country, groups={v.group},
                     source="Free (official stream)", free=True, epg_id=v.channel)
        for s in streams:
            url = (s.get("url") or "").strip()
            if _official_stream(v, s) and not any(x.url == url for x in ch.streams):
                ch.streams.append(Stream(url=url, note=", ".join(s.get("labels") or [])))
        ch.streams.sort(key=lambda x: ("Geo-blocked" in x.note, -_bitrate(x.url)))
        if ch.streams:
            result.append(ch)
    return result


# --- The user's own playlists ----------------------------------------------------------------

# Public playlist collections and the free hosting they live on. They mix official channels with
# unlicensed copies of pay channels, and no TV provider issues its customers' playlists from here.
_PUBLIC_PLAYLIST_HOSTS = (
    "github.io", "github.com", "githubusercontent.com", "gitlab.io", "gitlab.com", "bitbucket.org",
    "pastebin.com", "mjh.nz", "jmp2.uk", "iptvcat.com", "freem3u.xyz",
)
PUBLIC_PLAYLIST_MESSAGE = ("this is a public playlist collection, not a TV provider. These lists include "
                           "unlicensed copies of pay channels, so Clearstream doesn't load them")


def is_public_playlist(url):
    return _host_matches(netutil.host_of(url), _PUBLIC_PLAYLIST_HOSTS)

_ATTR = re.compile(r'([\w-]+)="([^"]*)"')
_NOISE = re.compile(r"\(.*?\)|\[.*?\]|\b(f?hd|uhd|sd|4k|hevc|h\.?26[45]|\d{3,4}p|\d+fps|backup|alt|vip|raw)\b",
                    re.I)
_ALLOWED_VLC_OPTS = {"http-user-agent": "user_agent", "http-referrer": "referrer", "http-referer": "referrer"}


def _norm(name):
    s = _NOISE.sub(" ", name.casefold())
    s = re.sub(r"[^\w]+", " ", s)
    return " ".join(s.split()) or name.casefold()


def _split_extinf(line):
    body = line[len("#EXTINF:"):]
    quoted = False
    for i, ch in enumerate(body):
        if ch == '"':
            quoted = not quoted
        elif ch == "," and not quoted:
            return body[:i], body[i + 1:].strip()
    return body, ""


def _add_stream(channels, key, name, country, groups, source_name, epg_id, stream):
    ch = channels.get(key)
    if ch is None:
        ch = channels[key] = Channel(key=key, name=name, country=country, groups=groups,
                                     source=source_name, free=False, epg_id=epg_id)
    if not ch.epg_id and epg_id:
        ch.epg_id = epg_id
    if not any(x.url == stream.url for x in ch.streams):
        ch.streams.append(stream)


def parse_m3u(text, source_id, source_name):
    """Returns (channels, programme-guide addresses named in the playlist header)."""
    channels, epg_urls = {}, []
    pending, opts, extgrp = None, {}, ""
    for raw in text.splitlines():
        line = raw.strip().lstrip("﻿")
        if not line:
            continue
        if line.startswith("#EXTM3U"):
            for k, v in _ATTR.findall(line):
                if k.lower() in ("x-tvg-url", "url-tvg"):
                    epg_urls += [u.strip() for u in v.split(",") if netutil.is_web_url(u.strip())]
        elif line.startswith("#EXTINF"):
            head, name = _split_extinf(line)
            attrs = {k.lower(): v for k, v in _ATTR.findall(head)}
            pending, opts, extgrp = (name or attrs.get("tvg-name") or "Unnamed", attrs), {}, ""
        elif line.startswith("#EXTVLCOPT:"):
            k, _, v = line[len("#EXTVLCOPT:"):].partition("=")
            field_name = _ALLOWED_VLC_OPTS.get(k.strip().lower())
            if field_name:           # every other player option is ignored on purpose
                opts[field_name] = v.strip()
        elif line.startswith("#EXTGRP:"):
            extgrp = line[len("#EXTGRP:"):].strip()
        elif line.startswith("#"):
            continue
        else:
            if pending is None:
                continue
            name, attrs = pending
            pending = None
            if not netutil.is_web_url(line) or re.search(r"/(movie|series)/", line, re.I):
                continue
            group_title = attrs.get("group-title") or extgrp
            country = (attrs.get("tvg-country") or "")[:2].upper()
            _add_stream(channels, f"{source_id}:{_norm(name)}", name, country,
                        classify(f"{name} {group_title}"), source_name, attrs.get("tvg-id", "").strip(),
                        Stream(url=line, user_agent=opts.get("user_agent", ""),
                               referrer=opts.get("referrer", "")))
    return list(channels.values()), epg_urls


def _load_m3u_url(src, secret):
    if is_public_playlist(secret["url"]):     # also stops ones saved by earlier versions
        raise netutil.FetchError(PUBLIC_PLAYLIST_MESSAGE)
    last = None
    for url in netutil.https_first(secret["url"]):
        try:
            data = netutil.fetch(url, max_bytes=200 * 1024 * 1024, timeout=60, allow_http=True)
            channels, epg = parse_m3u(data.decode("utf-8", "replace"), src["id"], src["name"])
            return channels, epg, url.lower().startswith("https://")
        except netutil.FetchError as e:
            last = e
    raise netutil.FetchError(f"Could not download the playlist: {last}")


def _load_m3u_file(src):
    with open(src["path"], encoding="utf-8", errors="replace") as f:
        channels, epg = parse_m3u(f.read(), src["id"], src["name"])
    return channels, epg, True


def _xtream_base(server):
    s = server.strip().rstrip("/")
    if "://" not in s:
        s = "http://" + s
    parts = urllib.parse.urlsplit(s)
    return f"{parts.scheme}://{parts.netloc}"


def _load_xtream(src, secret):
    user, pw = secret["username"], secret["password"]
    qs = urllib.parse.urlencode({"username": user, "password": pw})
    last, base = None, None
    for candidate in netutil.https_first(_xtream_base(secret["server"])):
        try:
            info = json.loads(netutil.fetch(f"{candidate}/player_api.php?{qs}", allow_http=True))
            if str((info.get("user_info") or {}).get("auth")) != "1":
                raise netutil.FetchError("the provider rejected the username or password")
            base = candidate
            break
        except (netutil.FetchError, ValueError, AttributeError) as e:
            last = e
    if base is None:
        raise netutil.FetchError(f"Could not log in to the Xtream service: {last}")

    def api(action):
        data = json.loads(netutil.fetch(f"{base}/player_api.php?{qs}&action={action}",
                                        max_bytes=200 * 1024 * 1024, timeout=60, allow_http=True))
        return data if isinstance(data, list) else []

    categories = {str(c.get("category_id")): c.get("category_name") or "" for c in api("get_live_categories")}
    u, p = urllib.parse.quote(user, safe=""), urllib.parse.quote(pw, safe="")
    channels = {}
    for item in api("get_live_streams"):
        sid = str(item.get("stream_id") or "")
        name = str(item.get("name") or "").strip()
        if not sid.isdigit() or not name:
            continue
        group_title = categories.get(str(item.get("category_id")), "")
        key = f"{src['id']}:{_norm(name)}"
        groups = classify(f"{name} {group_title}")
        epg_id = str(item.get("epg_channel_id") or "")
        stem = f"{base}/live/{u}/{p}/{sid}"
        _add_stream(channels, key, name, "", groups, src["name"], epg_id, Stream(url=stem + ".m3u8"))
        _add_stream(channels, key, name, "", groups, src["name"], epg_id, Stream(url=stem + ".ts", note="TS"))
    return list(channels.values()), [f"{base}/xmltv.php?{qs}"], base.startswith("https://")


def load_user_source(src):
    """Returns (channels, programme-guide addresses, uses_https)."""
    if src["type"] == "m3u_file":
        return _load_m3u_file(src)
    secret = config.unprotect(src["secret"])
    if src["type"] == "m3u_url":
        return _load_m3u_url(src, secret)
    if src["type"] == "xtream":
        return _load_xtream(src, secret)
    raise ValueError(f"Unknown source type {src['type']}")
