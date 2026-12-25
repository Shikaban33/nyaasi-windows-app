"""Show titles, both ways.

- guess_title(): the show (and season) from a torrent's release name, for the
  AniList lookup of result cards.
- best_match(): which of AniList's search hits is that show, or none (a
  missing cover beats a wrong one).
- search_term(): what to search nyaa for, from an AniList title (Home page).

Pure string work: no network, no Qt.
"""

from __future__ import annotations

import difflib
import functools
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

# ── Normalising ──────────────────────────────────────────────────────────────

_SYMBOLS = {
    "×": " x ",  # SPY×FAMILY
    "☆": " ",
    "★": " ",
    "♪": " ",
    "♡": " ",
    "♥": " ",
    "【": " ",
    "】": " ",
    "「": " ",
    "」": " ",
    "『": " ",
    "』": " ",
    "～": "~",
    "〜": "~",
    "–": "-",
    "—": "-",
    "’": "'",
    "‘": "'",
    "“": '"',
    "”": '"',
}


def fold(text: str) -> str:
    """Accents and macrons off Latin letters (ō -> o), full-width letters to
    plain ones, fancy symbols to plain ones or spaces. Other scripts (the
    native Japanese title) are kept."""
    out = []
    for ch in text:
        if ch in _SYMBOLS:
            out.append(_SYMBOLS[ch])
        elif ord(ch) < 0x250:  # Latin
            decomposed = unicodedata.normalize("NFKD", ch)
            out.append("".join(c for c in decomposed if not unicodedata.combining(c)))
        else:
            out.append(unicodedata.normalize("NFKC", ch))
    return "".join(out)


def show_key(title: str) -> str:
    """The cache key of a show title: case, accents, punctuation and spacing
    don't matter ("One Piece", "one.piece", "ONE PIECE " are the same show)."""
    return " ".join(re.sub(r"[\W_]+", " ", fold(title).casefold()).split())


# Japanese particles and English fillers: "no" matching "no" says nothing
_FILLERS = frozenset(
    "no wa ga o ni de to na e mo the a an of and x in on wo".split()  # noqa: SIM905
)


def _tokens(text: str) -> list[str]:
    """Words to compare titles by: "Shōsetsu"/"Shousetsu"/"Shosetsu" alike,
    "wo"/"o" alike, "Journey's" = "Journeys"."""
    text = fold(text).casefold()
    text = re.sub(r"['`]", "", text)
    text = re.sub(r"[\W_]+", " ", text)
    text = re.sub(r"ou|oo", "o", text)
    text = text.replace("uu", "u")
    return ["o" if word == "wo" else word for word in text.split()]


def _content(tokens: list[str]) -> list[str]:
    return [t for t in tokens if t not in _FILLERS] or tokens


# ── Season, part, format and year markers ────────────────────────────────────

_SEASON_RES = (
    re.compile(r"\b(?:Season|Saison)\s*(\d{1,2})\b", re.I),
    re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\s+(?:Season|Saison)\b", re.I),
    re.compile(r"\bS(\d{1,2})(?=E\d|\b)", re.I),  # S2, S02E05
)
_ROMAN = {"II": 2, "III": 3, "IV": 4, "VI": 6}
_ROMAN_RE = re.compile(r"(?<![\w'.-])(II|III|IV|VI)(?![\w'-])")  # Overlord IV
_PART_RES = (
    re.compile(r"\b(?:Part|Cour)\s*(\d{1,2})\b", re.I),
    re.compile(r"\b(\d)(?:st|nd|rd|th)\s+(?:Part|Cour)\b", re.I),
)
_YEAR_RE = re.compile(r"\(\s*(?:19|20)\d\d\s*\)")  # "Hunter x Hunter (2011)"
_KIND_RES = (
    (re.compile(r"\b(?:the\s+)?(?:Movie|Film|Gekijou-?ban)\b", re.I), "MOVIE"),
    (re.compile(r"\b(?:OVA|OAD)s?\b", re.I), "OVA"),
    (re.compile(r"\bSpecials?\b", re.I), "SPECIAL"),
)


@dataclass(frozen=True)
class Title:
    """A show title split into its name and what tells its entries apart."""

    base: str  # the name, without season/part/year markers (kind words kept)
    season: int | None = None  # 2 for "2nd Season", "S2", "Season 2", "II"
    part: int | None = None  # 2 for "Part 2", "Cour 2", "2nd Cour"
    kind: str | None = None  # MOVIE, OVA or SPECIAL when the title says so

    @property
    def name(self) -> str:
        """The base without "Movie", "OVA"... (what to search AniList for)."""
        return _without_kind(self.base) or self.base


def _tidy(text: str) -> str:
    text = re.sub(r"\(\s*\)|\[\s*\]", " ", text)
    text = re.sub(r"\s+([-:~])(\s+[-:~])+", r" \1", text)  # "Show - - x"
    text = re.sub(r"\s+:(?=\s)", ":", text)  # "Show : Sub" (a marker was cut)
    return " ".join(text.split()).strip(" -:~_.,;|+/")


def _without_kind(text: str) -> str:
    for regex, _kind in _KIND_RES:
        text = regex.sub(" ", text)
    return _tidy(text)


def _first_number(regexes, text: str) -> tuple[int | None, str]:
    """The number of the first marker found, and the text without markers."""
    found = None
    for regex in regexes:
        match = regex.search(text)
        if match and found is None:
            found = int(match.group(1))
        text = regex.sub(" ", text)
    return found, text


def split_title(title: str) -> Title:
    """'Kusuriya no Hitorigoto 2nd Season' -> base 'Kusuriya no Hitorigoto',
    season 2 (and the same for "S2", "Season 2", "Overlord IV", "Part 2")."""
    text = _YEAR_RE.sub(" ", fold(title))
    season, text = _first_number(_SEASON_RES, text)
    part, text = _first_number(_PART_RES, text)
    roman = _ROMAN_RE.search(text)
    if roman and _tidy(_ROMAN_RE.sub(" ", text)):
        season = season or _ROMAN[roman.group(1)]
        text = _ROMAN_RE.sub(" ", text)
    kind = next((k for regex, k in _KIND_RES if regex.search(text)), None)
    base = _tidy(text)
    if not base:  # only markers: keep the text
        base = _tidy(fold(title))
    return Title(base=base, season=season, part=part, kind=kind)


# ── Guessing the show from a release name ────────────────────────────────────

_EXTENSION_RE = re.compile(r"\.(mkv|mp4|avi|m4v|webm|ts|mov|wmv|flv)$", re.I)
_BRACKETS_RE = re.compile(r"\[[^\]]*\]|\{[^}]*\}|【[^】]*】")
_PARENS_RE = re.compile(r"\([^)]*\)")
_TAG = "\x00"  # where a [tag] or (tag) was
# An episode number: everything from here on is not the title
_EPISODE_RE = re.compile(
    r"\s[-~]\s*(?:#|E|EP\.?)?\s*\d{1,4}(?:\.\d)?(?:v\d)?(?!\w)"  # " - 05", " - 12v2"
    r"|\bS\d{1,2}\s?E\d{1,4}(?:v\d)?\b"  # "S01E05"
    r"|\b(?:E|EP|Ep\.|Episode|Episodio|Folge)\s?\d{1,4}(?:v\d)?\b"  # "E05"
    r"|#\d{1,4}\b"
    r"|第\d+話"
    r"|(?<![\w.-])\d{1,4}(?:-|\s?~\s?)\d{1,4}(?![\w.])",  # a batch's "01-12"
    re.I,
)
# Tags: everything from here on is not the title either
_TAG_RE = re.compile(
    r"\b(?:Season|Saison)\s?\d+"
    r"|\b\d{1,2}(?:st|nd|rd|th)\s+(?:Season|Saison)\b"
    r"|\bS\d{1,2}(?=E\d|\b)"
    r"|\b(?:360|480|540|576|720|1080|1440|2160)[pi]\b"
    r"|\b\d{3,4}x\d{3,4}\b|\b4K\b"
    r"|\b(?:BD|BDRip|BDRemux|Blu-?Ray|DVD(?:Rip)?|WEB(?:-?DL|-?Rip)?|HDTV|TVRip"
    r"|HEVC|AVC|x26[45]|[HX]\.?26[45]|AV1|10-?bits?|8-?bits?|Hi10P?"
    r"|AAC(?:2\.0)?|FLAC|Opus|E?AC-?3|DDP?(?:\d\.\d)?"
    r"|Dual[- ]Audio|Dual|Multi[- ]?Subs?|MultiSub|MULTi|Eng(?:lish)?[- ]Subs?"
    r"|English[- ]Dub|VOSTFR|VOST|CR|AMZN|NF|DSNP|HIDIVE|ADN|B-Global"
    r"|Uncensored|Uncut|Batch|Complete|Remastered|REPACK|PROPER|Weekly"
    r"|Vol\.?\s?\d+)(?!\w)"
    r"|\s\|\s|\s\+\s",
    re.I,
)
_BARE_NUMBER_RE = re.compile(r"(?<!\S)(\d{2,4})(?:v\d)?$")
_NUMBER_SIGN_RE = re.compile(r"(?:\bNo|\bNr|#)\.?\s*$", re.I)


def _first_after_start(regex: re.Pattern, text: str) -> re.Match | None:
    """The first match that isn't at the very start (the title's own word)."""
    return next((m for m in regex.finditer(text) if m.start() > 0), None)


def _strip_bare_episode(text: str) -> str:
    """'One Piece 1180' -> 'One Piece', when nothing else marked the episode.

    Titles end in numbers too ("Mob Psycho 100", "Zom 100", "Kaiju No. 8",
    "86", "Hunter x Hunter 2011", "Gundam 0083", "Golgo 13"), so only these
    count as an episode: 101 to 9999 except years (1900-2099), or 2-3
    digits with a leading zero ("05", "012"; not "00")."""
    match = _BARE_NUMBER_RE.search(text)
    if not match:
        return text
    head = text[: match.start()]
    digits = match.group(1)
    value = int(digits)
    if not _tidy(head) or _NUMBER_SIGN_RE.search(head):
        return text  # "86", "Kaiju No. 08"
    zero_padded = digits.startswith("0") and len(digits) <= 3 and value > 0
    big = not digits.startswith("0") and value >= 101 and not 1900 <= value <= 2099
    return head if zero_padded or big else text


def _title_region(name: str) -> str:
    """The text between the leading [Group] tags and the next tag."""
    for part in name.split(_TAG):
        if _tidy(part):
            return part
    return ""


def _from_brackets(name: str) -> str:
    """For all-bracket names ("[Group][Show][05][1080p]"): the first bracket
    after the group that looks like a name."""
    for match in list(_BRACKETS_RE.finditer(name))[1:]:
        inner = match.group(0)[1:-1].strip()
        if re.search(r"[^\W\d_]{3}", inner) and not _TAG_RE.match(inner):
            return inner
    return ""


def parse_release(release_name: str) -> Title:
    """The show in a torrent name, with its season if the name says it."""
    raw = _EXTENSION_RE.sub("", release_name.strip()).replace("_", " ")
    core = _PARENS_RE.sub(" ", _BRACKETS_RE.sub(" ", raw)).strip()
    if core.count(".") >= 2 and " " not in core:
        raw = raw.replace(".", " ")  # Dotted.Release.Names.S01E01.1080p.WEB
    # Season/part from anywhere: "(Season 2)", "S02E05", "3rd Season"
    everything = _BRACKETS_RE.sub(lambda m: f" {m.group(0)[1:-1]} ", raw)
    season, _ = _first_number(_SEASON_RES, everything)
    part, _ = _first_number(_PART_RES, everything)

    tagged = _PARENS_RE.sub(_TAG, _BRACKETS_RE.sub(_TAG, raw))
    region = " ".join(_title_region(tagged).split())
    if not region:
        region = _from_brackets(raw)
    episode = _first_after_start(_EPISODE_RE, region)
    tag = _first_after_start(_TAG_RE, region)
    cuts = [m.start() for m in (episode, tag) if m]
    text = region[: min(cuts)] if cuts else region
    text = _tidy(text)
    if not _EPISODE_RE.search(region):
        text = _tidy(_strip_bare_episode(text))
    title = split_title(text)
    return Title(
        base=title.base or _tidy(release_name),
        season=season or title.season,
        part=part or title.part,
        kind=title.kind,
    )


@functools.lru_cache(maxsize=2048)
def guess_title(release_name: str) -> str:
    """The show's name from a torrent name, with its season when the name has
    one past the first, so each season finds its own cover:

    "[SubsPlease] Sousou no Frieren - 28 (1080p) [A1B2].mkv" -> "Sousou no Frieren"
    "[Erai-raws] Kusuriya no Hitorigoto 2nd Season - 05 [1080p]"
        -> "Kusuriya no Hitorigoto Season 2"

    Cached: each card, its safety check and the "Best" sort all ask.
    """
    title = parse_release(release_name)
    text = title.base
    if title.season and title.season > 1:
        text += f" Season {title.season}"
    if title.part and title.part > 1:
        text += f" Part {title.part}"
    return text or release_name


# ── Matching AniList's search hits ───────────────────────────────────────────

MIN_NAME_SCORE = 0.65  # below this, a hit is another show


@dataclass(frozen=True)
class Candidate:
    """One AniList search hit: all its names, and its format."""

    names: tuple[str, ...]  # romaji, English, native, synonyms
    format: str = ""  # AniList's: TV, TV_SHORT, MOVIE, OVA, ONA, SPECIAL...


def name_score(query: list[str], name: list[str]) -> float:
    """How well a title's words match one of a show's names, 0 to 1."""
    if not query or not name:
        return 0.0
    joined_query, joined_name = "".join(query), "".join(name)
    if joined_query == joined_name:  # "Dan Da Dan" = "Dandadan"
        return 1.0
    q, n = _content(query), _content(name)
    common = sum((Counter(q) & Counter(n)).values())
    coverage = common / len(q)  # the title's words found in the name
    precision = common / len(n)  # the name's words found in the title
    if coverage == 1:  # "Frieren" in "Sousou no Frieren"
        prefix = name[: len(query)] == query  # a long title, shortened
        return (0.8 if prefix else 0.75) + 0.2 * precision
    if precision == 1 and len(joined_name) >= 4:  # the guess kept extra words
        return 0.7 + 0.2 * coverage
    similar = difflib.SequenceMatcher(None, joined_query, joined_name).ratio()
    return 0.6 * (0.7 * coverage + 0.3 * precision) + 0.4 * similar


_SERIES_FORMATS = {"", "TV", "TV_SHORT", "ONA"}
_KIND_FORMATS = {
    "MOVIE": {"MOVIE"},
    "OVA": {"OVA", "ONA", "SPECIAL"},
    "SPECIAL": {"SPECIAL", "OVA", "ONA"},
}


def _candidate_score(want: Title, query: list[str], candidate: Candidate) -> float:
    """Name match plus season/part/format agreement; -1 if not this show."""
    best = 0.0
    season = part = None
    for name in candidate.names:
        if not name:
            continue
        split = split_title(name)
        season = season or split.season
        part = part or split.part
        best = max(best, name_score(query, _tokens(split.name)))
    if best < MIN_NAME_SCORE:
        return -1.0
    score = best
    if want.season:
        score += 0.15 if want.season == (season or 1) else -0.3
    elif season and season > 1:
        score -= 0.05  # no season given: the first one, most likely
    if want.part:
        score += 0.05 if want.part == (part or 1) else -0.1
    elif part and part > 1:
        score -= 0.02
    fmt = (candidate.format or "").upper().replace(" ", "_")
    if want.kind:
        score += 0.2 if fmt in _KIND_FORMATS[want.kind] else -0.2
    else:
        score += 0.05 if fmt in _SERIES_FORMATS else -0.05
    return score


def best_match(title: str, candidates: Sequence[Candidate]) -> int | None:
    """The index of the candidate that is `title`'s show, or None when none
    is close enough (a missing cover beats a wrong one).

    `title` is a guess_title() or what the user typed; it may name a season
    ("Season 2") or a kind ("Movie", "OVA"), which pick among the hits.
    AniList's own order breaks ties.
    """
    want = split_title(title)
    query = _tokens(want.name)
    best, best_score = None, -1.0
    for rank, candidate in enumerate(candidates):
        score = _candidate_score(want, query, candidate)
        if score < 0:
            continue
        score += 0.04 * (1 - rank / len(candidates))
        if score > best_score:
            best, best_score = rank, score
    return best


def short_search(name: str) -> str:
    """A shorter AniList search for a name of 3+ words: its first two real
    words ("Frieren Beyond" for "Frieren Beyond Journeys End"). "" if none."""
    words = re.findall(r"[^\W_]+", fold(name))
    content = [w for w in words if w.casefold() not in _FILLERS]
    if len(words) < 3 or len(content) < 2:
        return ""
    short = " ".join(content[:2])
    return "" if short.casefold() == name.casefold() else short


# ── AniList title -> nyaa search ─────────────────────────────────────────────

MAX_SEARCH_WORDS = 7  # long light-novel titles: groups shorten them
_SUBTITLE_RE = re.compile(r":\s|\s-\s|\s-(?=\S)|\s~|~\s|\s\|\s")


def _head(name: str, separator: re.Pattern, min_words: int) -> str:
    """The text before the subtitle, if that's still a name of its own."""
    head = separator.split(name, maxsplit=1)[0]
    words = re.sub(r"[\W_]+", " ", head).split()
    if len(words) >= min_words or (min_words <= 2 and len("".join(words)) >= 6):
        return head
    return name


def _search_words(title: str) -> str:
    """A title as plain words nyaa matches: no season markers, no subtitle,
    no symbols (nyaa reads "-word" as "without word", "~" as fuzzy...)."""
    name = split_title(title).name
    # "Kaguya-sama wa Kokurasetai: Tensai-tachi..." -> before the ":"
    name = _head(name, _SUBTITLE_RE, min_words=2)
    # "Tensei shitara Dainana Ouji Datta node, Kimama ni..." (not "Kanojo,
    # Okarishimasu")
    name = _head(name, re.compile(r",\s"), min_words=4)
    words = re.sub(r"[\W_]+", " ", name).split()
    return " ".join(words[:MAX_SEARCH_WORDS])


def search_term(title: str, english: str = "") -> str:
    """What to search nyaa for, from a show's AniList titles.

    Release names rarely say "2nd Season" and often drop subtitles, so those
    go. With an English title that differs, both are searched:
    "(Kusuriya no Hitorigoto)|(The Apothecary Diaries)" - nyaa reads "|" as
    OR, and needs the brackets ("a b | c d" would be "a AND (b OR c) AND d").
    """
    romaji = _search_words(title)
    other = _search_words(english) if english else ""
    if not romaji:
        return other or title.strip()
    if not other or not other.isascii():
        return romaji
    romaji_words, other_words = set(_tokens(romaji)), set(_tokens(other))
    if romaji_words <= other_words:  # nyaa finds the same either way
        return romaji
    if other_words <= romaji_words:  # "Frieren" for "Sousou no Frieren"
        return other
    return f"({romaji})|({other})"
