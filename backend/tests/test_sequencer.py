import random

from app.home import sequencer as sq


def _pool(prefix: str, artists: int, per_artist: int) -> tuple[list[str], dict[str, str]]:
    ids, artist_of = [], {}
    for a in range(artists):
        for t in range(per_artist):
            r = f"{prefix}{a}-{t}"
            ids.append(r)
            artist_of[r] = f"{prefix}A{a}"
    return ids, artist_of


def _old_daily_mix_3():
    """Tvar živého Denního mixu 3 z 12. 12.: 6 známých interpretů po 3-4
    skladbách, přes _spread + _interleave → stejný sled interpretů 3× a
    známá/nová přesně ob jednu."""
    from app.home.personal_mixes import _interleave, _spread

    fam, fa = _pool("k", 6, 4)
    new, na = _pool("n", 20, 1)
    artist_of = {**fa, **na}
    return _interleave(_spread(fam, artist_of), new), artist_of, set(new)


def test_check_catches_the_live_daily_mix_pattern():
    ids, artist_of, new = _old_daily_mix_3()
    rep = sq.check(ids, artist_of, new, max_per_artist=4)
    assert not rep.ok
    assert rep.repeated_pattern >= 4
    assert rep.new_rhythm is not None and rep.new_rhythm < 0.25


def test_sequence_passes_check_on_same_input():
    fam, fa = _pool("k", 12, 4)
    new, na = _pool("n", 30, 1)
    artist_of = {**fa, **na}
    for seed in range(20):
        out = sq.sequence(fam, new, artist_of, size=40, new_share=0.5, rng=random.Random(seed))
        rep = sq.check(out, artist_of, set(new))
        assert len(out) == 40
        assert rep.ok, (seed, rep.problems)
        assert rep.max_per_artist <= sq.MAX_PER_ARTIST
        assert rep.min_artist_gap is None or rep.min_artist_gap >= sq.MIN_GAP


def test_new_share_and_no_fixed_rhythm():
    fam, fa = _pool("k", 20, 2)
    new, na = _pool("n", 40, 1)
    artist_of = {**fa, **na}
    patterns = set()
    for seed in range(10):
        out = sq.sequence(fam, new, artist_of, size=40, new_share=0.5, rng=random.Random(seed))
        n_new = sum(1 for r in out if r in set(new))
        assert 18 <= n_new <= 22
        patterns.add(tuple(r in set(new) for r in out))
        run = best = 0
        for r in out:
            run = run + 1 if r in set(new) else 0
            best = max(best, run)
        assert best <= sq.MAX_NEW_RUN
    assert len(patterns) == 10  # rozmístění nových se mění se semínkem


def test_preference_order_mostly_kept():
    fam, fa = _pool("k", 40, 1)
    out = sq.sequence(fam, [], fa, size=20, new_share=0.0, rng=random.Random(1))
    # vybírá se z nejlepších kandidátů -- prvních 20 míst skoro jen z prvních 25
    assert sum(1 for r in out if fam.index(r) < 25) >= 18


def test_few_artists_gives_shorter_mix_not_cap_break():
    fam, fa = _pool("k", 3, 10)
    out = sq.sequence(fam, [], fa, size=40, new_share=0.0, rng=random.Random(0))
    assert len(out) == 3 * sq.MAX_PER_ARTIST
    assert sq.check(out, fa).max_per_artist <= sq.MAX_PER_ARTIST


def test_missing_new_filled_with_familiar():
    fam, fa = _pool("k", 30, 2)
    new, na = _pool("n", 5, 1)
    out = sq.sequence(fam, new, {**fa, **na}, size=40, new_share=0.5, rng=random.Random(0))
    assert len(out) == 40
    assert sum(1 for r in out if r in set(new)) == 5


def test_style_jumps_avoided_when_possible():
    fam, fa = _pool("k", 20, 1)
    styles = {f"kA{i}": ({"jazz": 1.0} if i % 2 else {"punk": 1.0}) for i in range(20)}
    out = sq.sequence(fam, [], fa, size=20, new_share=0.0, rng=random.Random(0), styles=styles)
    # jazz -> punk je skok; řadič má mezi nimi přejít nejvýš jednou
    rep = sq.check(out, fa, styles=styles)
    assert rep.style_jumps <= 1


def test_repeat_detector():
    assert sq._longest_repeat(list("abcdefabcdef")) == 6
    assert sq._longest_repeat(list("abcdefghij")) == 0
