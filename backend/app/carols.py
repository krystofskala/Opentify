"""Vánoční skladby: v prosinci ovládnou žebříčky žánrů na Deezeru (pop, rock,
klasika i dětské měly koledy na prvních místech). Pozná je podle názvu skladby
i alba.

Samotné "snow", "winter", "holiday", "bells" ani "joy" nestačí -- to jsou běžné
písně (Snowdrop, Winter Is Near, Doomsday Holiday, Joy to the World od Three
Dog Night). Názvy se porovnávají bez diakritiky, ale I SE ZÁVORKAMI
("Celebrate (Christmas Version)")."""

from __future__ import annotations

import re
import unicodedata

# Slovo, které v názvu skladby nebo alba znamená Vánoce.
_WORDS = re.compile(
    r"(?<!nightmare before )\bchristmas(?!,? mr\.? lawrence)|\bchristmastime|\bx-?mas\b|\byuletide\b"
    r"|\bsanta (?:claus|baby|tell me|digs|is|can't|looked|bring)\b|\bsanta's\b"
    r"|\b(?:oh|dear|hey|skinny|secret|mister|mr\.?) santa\b"
    r"|\b(?:saint|st\.?) nick\b|\bmistletoe\b|\bjingle bells?\b|\bsleigh ride\b"
    r"|\bcarols\b|\bthe holidays\b|\bhappy holidays?\b|\bholiday (?:season|songs|album|collection|remix|version|mix|edit)\b"
    r"|\bvery (?:\w+ )?holiday\b|\bhell of a holiday\b"
    # francouzsky, španělsky, portugalsky, italsky, německy, nizozemsky
    r"|\bnoel\b(?! gallagher)|\bnavidad|\bvillancico|\bfeliz natal\b|\b(?:de|e) natal\b|\bnatale\b"
    r"|\bweihnacht|\btannenbaum\b|\bstille nacht\b|\bkerst(?:mis|lied|feest)"
    # česky, slovensky, polsky, ukrajinsky, rusky
    r"|\bvanoc|\bvianoc|\bkoled(?:a|u|y|ou|ach|nic\w*)?\b|\bbetlem[aeu]?\b|\bnarodil se kristus\b"
    r"|\bstedry vecer\b|\bticha noc\b|\bboze narodzenie\b|\bколяд|\bщедрик|\bріздв|\bрождеств",
)

# Známé koledy a vánoční hity, které Vánoce v názvu nemají.
_TITLES = re.compile(
    r"\blet it snow,?!? let it snow\b|^let it snow\b|\bwinter wonderland\b|\bsilent nights?\b(?!,? bodom)"
    r"|\blittle drummer boy\b|\bo?h? ?holy night\b|\bfirst nowell\b|\bsilver bells\b|\bmarshmallow world\b"
    r"|\bfrosty the snowman\b|\brudolph,? the red|\brun,? rudolph\b|\bmost wonderful time of the year\b"
    r"|\bhave yourself a merry\b|\bgod rest ye\b|\bdeck the halls?\b|\bcome,? all ye faithful\b"
    r"|\bhark!? the herald\b|\baway in a manger\b|\bangels we have heard\b|\bwhat child is this\b"
    r"|\bding dong!? merrily\b|\bcarol of the bells\b|\btown of bethlehem\b|\bbaby,? it'?s cold outside\b"
    r"|\bburrito sabanero\b|\bpeces en el rio\b|\bnoche de paz\b"
    r"|\bfairytale of new york\b|\blight of the stable\b|^underneath the tree\b|^my only wish\b"
    r"|^pretty paper\b|^soul cake\b|^new star shining\b|^tancuju zvony\b",
)

# Vánoční písně s obyčejným názvem (Wrapped mají i George Strait a Gloria
# Estefan) -- jen u tohohle interpreta.
_BY_ARTIST = {
    ("alexis ffrench", "a time for giving"),
    ("ashley cooke", "wrapped"),
    ("avatar", "naughty list"),
    ("marek ztraceny", "staci verit"),
    ("pretenders", "2000 miles"),
    ("tim mcgraw", "it wasn't his child"),
    ("vaclav neckar", "pulnocni"),
}


def _fold(text: str | None) -> str:
    plain = unicodedata.normalize("NFKD", (text or "").replace("’", "'"))
    plain = "".join(ch for ch in plain if not unicodedata.combining(ch))
    return plain.casefold()


def is_carol(title: str | None, album: str | None = None, artist: str | None = None) -> bool:
    """Je to vánoční skladba? (Název skladby, nebo vánoční album.)"""
    name, record = _fold(title), _fold(album)
    if _WORDS.search(name) or _TITLES.search(name) or _WORDS.search(record):
        return True
    # Sváteční (Čechomor) je celé album koled.
    if record.strip() == "svatecni":
        return True
    return (_fold(artist), name.split(" (")[0].strip()) in _BY_ARTIST
