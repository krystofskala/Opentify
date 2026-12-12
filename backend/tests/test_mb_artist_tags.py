"""LFM1 (12. 12.): štítky stylu z MusicBrainz místo Last.fm bez Pro."""

from app.catalog.musicbrainz import pick_artist, tags_scaled


def test_pick_artist_same_name_with_most_tags():
    results = [
        {"name": "Feist", "score": 100, "tags": [{"name": "rock", "count": 1}]},
        {"name": "Feist", "score": 98, "tags": [{"name": "indie pop", "count": 7}, {"name": "folk", "count": 3}]},
        {"name": "Feistodon", "score": 90, "tags": [{"name": "metal", "count": 20}]},
    ]
    assert pick_artist(results, "feist")["tags"][0]["name"] == "indie pop"


def test_pick_artist_alias_and_no_match():
    results = [{"name": "blink‐182", "aliases": [{"name": "Blink 182"}], "tags": []}]
    assert pick_artist(results, "Blink 182") is results[0]
    assert pick_artist(results, "Neck Deep") is None


def test_tags_scaled_like_lastfm():
    artist = {"tags": [{"name": "folk", "count": 4}, {"name": "indie folk", "count": 2}, {"name": "bad", "count": -1}]}
    assert tags_scaled(artist) == [("folk", 100), ("indie folk", 50)]
    assert tags_scaled({"tags": []}) == []
