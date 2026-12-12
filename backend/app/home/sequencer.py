"""Společný řadič mixů (MIX-NOVE, Kryštof 27. 11. a 12. 12.).

Mix se plní místo po místu. Na každé místo se nejdřív rozhodne, jestli
přijde známá, nebo nová skladba (náhodně podle toho, kolik nových ještě
zbývá, ne v pevném rytmu), a pak se z několika nejlepších kandidátů, kteří
projdou pravidly sousedství, jeden vylosuje. Pravidla:

- stejný interpret nejblíž po `min_gap` místech (výchozí 5),
- nejvýš `max_per_artist` skladeb od jednoho interpreta v mixu,
- žádný hrubý skok stylu proti předchozí skladbě (energy_flow.is_jump),
- nejvýš 3 nové za sebou (aby nové nebyly blok),
- přechod mezi dvěma známými interprety se neopakuje (žádný stejný sled).

Když na místo nic neprojde, povolují se pravidla od nejméně důležitého:
nejdřív styl a sled, pak počet nových za sebou, pak se rozestup interpreta
postupně zkracuje. Strop skladeb na interpreta se nepovolí nikdy -- mix je
pak raději kratší.

Nahrazuje `_spread` (interpreti pořád dokola ve stejném pořadí) a
`_interleave` (známá/nová ob jednu) -- obojí změřeno 12. 12. na Denním
mixu 3 (Elliott Smith → Ween → Pavement … 3× za sebou).

`check` je automatická kontrola struktury hotového mixu: mix, který
neprojde, se nemá nasadit (a jde do logu)."""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import dataclass, field

from app.home.energy_flow import is_jump, style_distance

MIN_GAP = 5
MAX_PER_ARTIST = 2  # otázka 1 v Poradě 12. 12., doporučeno 🅰️ (čeká na Kryštofa)
MAX_NEW_RUN = 3
TOP_K = 3  # z kolika nejlepších kandidátů se losuje


def _artist(r: str, artist_of: dict[str, str]) -> str:
    return artist_of.get(r) or r


def _jump(a: str, b: str, artist_of: dict[str, str], styles: dict[str, dict[str, float]]) -> bool:
    d = style_distance(styles.get(_artist(a, artist_of)), styles.get(_artist(b, artist_of)))
    return is_jump(None, d)


def sequence(
    familiar: list[str],
    new: list[str],
    artist_of: dict[str, str],
    *,
    size: int,
    new_share: float,
    rng: random.Random,
    styles: dict[str, dict[str, float]] | None = None,
    min_gap: int = MIN_GAP,
    max_per_artist: int = MAX_PER_ARTIST,
    max_new_run: int = MAX_NEW_RUN,
    top_k: int = TOP_K,
) -> list[str]:
    """Poskládá mix o nejvýš `size` skladbách. `familiar` a `new` jsou seřazené
    podle přednosti (první = nejlepší). Podíl nových `new_share` je cíl; když
    nových (nebo známých) není dost, doplní se druhým druhem."""
    styles = styles or {}
    pools = {False: [r for r in dict.fromkeys(familiar)], True: [r for r in dict.fromkeys(new) if r not in set(familiar)]}
    want_new = min(len(pools[True]), round(size * new_share))
    want_new = max(want_new, size - len(pools[False]))  # málo známých → víc nových
    want_new = min(want_new, len(pools[True]))
    size = min(size, len(pools[False]) + len(pools[True]))

    out: list[str] = []
    per_artist: Counter = Counter()
    last_at: dict[str, int] = {}
    new_count = 0
    new_run = 0
    # Přechody mezi známými interprety, které už v mixu byly -- stejný sled
    # (Smith → Ween → Pavement) se nemá zopakovat.
    transitions: set[tuple[str, str]] = set()
    last_familiar: str | None = None

    def passes(r: str, gap: int, check_style: bool, check_run: bool, is_new: bool) -> bool:
        a = _artist(r, artist_of)
        if per_artist[a] >= max_per_artist:
            return False
        if a in last_at and len(out) - last_at[a] < gap:
            return False
        if check_run and is_new and new_run >= max_new_run:
            return False
        if check_style and not is_new and (last_familiar, a) in transitions:
            return False
        if check_style and out and _jump(out[-1], r, artist_of, styles):
            return False
        return True

    while len(out) < size:
        slots_left = size - len(out)
        new_left = want_new - new_count
        p_new = new_left / slots_left if slots_left else 0.0
        first_kind = rng.random() < p_new
        picked: str | None = None
        picked_kind = first_kind
        # Postupné povolování: (styl a sled, řada nových, rozestup)
        levels = [(True, True, min_gap)]
        levels.append((False, True, min_gap))
        levels.append((False, False, min_gap))
        levels.extend((False, False, g) for g in range(min_gap - 1, 0, -1))
        for check_style, check_run, gap in levels:
            # Druhý druh jen jako náhrada, když první na tomhle stupni nemá
            # nikoho (podíl nových se tím může mírně posunout).
            for kind in (first_kind, not first_kind):
                ok = [r for r in pools[kind] if passes(r, gap, check_style, check_run, kind)][:top_k]
                if ok:
                    # vážené losování: první kandidát nejčastěji
                    weights = [1.0 / (i + 1) for i in range(len(ok))]
                    picked = rng.choices(ok, weights=weights, k=1)[0]
                    picked_kind = kind
                    break
            if picked:
                break
        if picked is None:
            break  # nikdo neprojde ani s nejvolnějšími pravidly (strop interpreta)
        pools[picked_kind].remove(picked)
        a = _artist(picked, artist_of)
        per_artist[a] += 1
        last_at[a] = len(out)
        out.append(picked)
        if picked_kind:
            new_count += 1
            new_run += 1
        else:
            new_run = 0
            if last_familiar is not None:
                transitions.add((last_familiar, a))
            last_familiar = a
    return out


@dataclass
class Report:
    size: int
    max_per_artist: int
    min_artist_gap: int | None  # nejmenší rozestup dvou skladeb jednoho interpreta
    same_artist_adjacent: int
    style_jumps: int
    repeated_pattern: int  # nejdelší posloupnost interpretů, která se v mixu opakuje
    new_rhythm: float | None  # rozptyl rozestupů mezi novými (variační koeficient); ~0 = pevný rytmus
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def _longest_repeat(seq: list[str]) -> int:
    """Nejdelší úsek (aspoň 3 různí interpreti), který se v posloupnosti
    vyskytuje dvakrát bez překryvu -- 'Smith, Ween, Pavement, …' znovu."""
    best = 0
    n = len(seq)
    for length in range(3, n // 2 + 1):
        seen: dict[tuple[str, ...], int] = {}
        found = False
        for i in range(n - length + 1):
            w = tuple(seq[i : i + length])
            if len(set(w)) < 3:
                continue
            if w in seen and i - seen[w] >= length:
                found = True
                break
            seen.setdefault(w, i)
        if found:
            best = length
        else:
            break
    return best


def check(
    ids: list[str],
    artist_of: dict[str, str],
    new: set[str] | None = None,
    styles: dict[str, dict[str, float]] | None = None,
    *,
    max_per_artist: int = MAX_PER_ARTIST,
    max_style_jumps: int = 2,
) -> Report:
    """Kontrola struktury hotového mixu (bod 5 návrhu MIX-NOVE)."""
    new = new or set()
    styles = styles or {}
    artists = [_artist(r, artist_of) for r in ids]
    counts = Counter(artists)
    last: dict[str, int] = {}
    gaps: list[int] = []
    for i, a in enumerate(artists):
        if a in last:
            gaps.append(i - last[a])
        last[a] = i
    adjacent = sum(1 for a, b in zip(artists, artists[1:]) if a == b)
    jumps = sum(1 for a, b in zip(ids, ids[1:]) if _jump(a, b, artist_of, styles))
    new_at = [i for i, r in enumerate(ids) if r in new]
    new_gaps = [b - a for a, b in zip(new_at, new_at[1:])]
    rhythm = None
    if len(new_gaps) >= 7:
        mean = sum(new_gaps) / len(new_gaps)
        rhythm = (sum((g - mean) ** 2 for g in new_gaps) / len(new_gaps)) ** 0.5 / mean
    # Opakovaný sled jen mezi interprety, kteří se v mixu opakují (nové
    # skladby od jednorázových interpretů sled rozdělují, ale ucho ho slyší).
    repeating = [a for a in artists if counts[a] > 1]
    rep = Report(
        size=len(ids),
        max_per_artist=max(counts.values(), default=0),
        min_artist_gap=min(gaps) if gaps else None,
        same_artist_adjacent=adjacent,
        style_jumps=jumps,
        repeated_pattern=_longest_repeat(repeating),
        new_rhythm=rhythm,
    )
    if rep.max_per_artist > max_per_artist:
        rep.problems.append(f"interpret {rep.max_per_artist}× (strop {max_per_artist})")
    if adjacent:
        rep.problems.append(f"stejný interpret vedle sebe {adjacent}×")
    if jumps > max_style_jumps:
        rep.problems.append(f"skoky stylu {jumps}×")
    if rep.repeated_pattern >= 4:
        rep.problems.append(f"opakovaný sled {rep.repeated_pattern} interpretů")
    if rep.new_rhythm is not None and rep.new_rhythm < 0.25:
        rep.problems.append(f"nové v pevném rytmu (rozptyl {rep.new_rhythm:.2f})")
    return rep
