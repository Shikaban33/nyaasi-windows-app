"""Search results by release group: the app's glue onto release-picker's
group_releases (groups, one card per release with its quality variants
merged, the variants' labels and the order of all of them).

The package merges and orders cards and their variants by seeders (then
leechers). Groups are ordered by the total their header shows: all their
files' seeders (then leechers), with names that show no group in one bucket
that always comes last. The app also adds the sort inside a group (the sort
box) and hidden groups. Pure
data: no network, no Qt.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from release_picker import ReleaseVariants, group_releases

from nyaatorrent.backend.library import torrent_key
from nyaatorrent.backend.models import SearchResult
from nyaatorrent.backend.release_checks import parse_release

UNKNOWN_GROUP = "Unknown"  # the bucket of names that show no group
_RESOLUTION = re.compile(r"^(\d{3,4})p$|^4K$")

Card = ReleaseVariants[SearchResult]


def result_key(result: SearchResult) -> str:
    """A result's identity (its info hash): the same torrent listed twice
    is one result."""
    return torrent_key(result.magnet) or result.url or result.name


@dataclass(frozen=True)
class ResultGroup:
    """One release group's cards, in the order they are shown."""

    key: str  # ReleaseGroup.key ("" for the Unknown bucket)
    name: str  # as the names write it (UNKNOWN_GROUP for the bucket)
    cards: tuple[Card, ...]
    hidden: bool = False

    @property
    def known(self) -> bool:
        return bool(self.key)

    @property
    def files(self) -> int:
        return sum(len(card.members) for card in self.cards)

    @property
    def seeders(self) -> int:
        return sum(max(0, r.seeders) for card in self.cards for r in card.members)

    @property
    def leechers(self) -> int:
        return sum(max(0, r.leechers) for card in self.cards for r in card.members)

    @property
    def qualities(self) -> list[str]:
        """The resolutions its releases come in, sharpest first ("1080p")."""
        found = set()
        for card in self.cards:
            for label in card.labels:
                first = label.split(" · ", 1)[0]
                if _RESOLUTION.match(first):
                    found.add(first)
        return sorted(found, key=lambda q: 2160 if q == "4K" else int(q[:-1]))[::-1]


def variant_labels(card: Card) -> list[str]:
    """The quality picker's labels: the package's labels; equal ones (and
    empty ones) told apart by the size."""
    labels = list(card.labels)
    for i, label in enumerate(labels):
        if not label:
            labels[i] = card.members[i].size or "Other"
    counts = {label: labels.count(label) for label in labels}
    return [
        f"{label} · {card.members[i].size}"
        if counts[label] > 1 and label != card.members[i].size
        else label
        for i, label in enumerate(labels)
    ]


def group_results(
    results: Sequence[SearchResult],
    order: Sequence[SearchResult] | None = None,
    reverse: bool = False,
    hidden: Collection[str] = (),
) -> list[ResultGroup]:
    """`results` by release group: most seeders first (all the group's
    files, then leechers), the Unknown bucket last. Cards inside a group
    follow `order` (the results in the sort box's order; a card goes where
    its first variant does), or
    the package's order when None (`reverse` turns that around). Groups
    whose key is in `hidden` are flagged, not dropped. The same torrent is
    listed once."""
    position = {id(r): i for i, r in enumerate(order)} if order is not None else {}
    out = []
    for grouped in group_releases(list(results), parser=parse_release, key=result_key):
        cards = list(grouped.variants)
        if order is not None:
            last = len(position)
            cards.sort(key=lambda c: min(position.get(id(r), last) for r in c.members))
        elif reverse:
            cards.reverse()
        group = grouped.group
        key = group.key if group is not None else ""
        out.append(
            ResultGroup(
                key=key,
                name=group.name if group is not None else UNKNOWN_GROUP,
                cards=tuple(cards),
                hidden=bool(key) and key in hidden,
            )
        )
    # Stable: equal totals keep the package's order (its best card first)
    out.sort(key=lambda g: (not g.known, -g.seeders, -g.leechers))
    return out
