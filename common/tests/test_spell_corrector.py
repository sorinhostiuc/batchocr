import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from common.spell_corrector import SpellCorrector, normalize_romanian_ocr_glyphs
from common import spell_corrector


def test_normalizes_romanian_ocr_glyph_confusions():
    assert normalize_romanian_ocr_glyphs("SALVĀRII NAŢIONALE şi ţării") == (
        "SALVĂRII NAȚIONALE și țării"
    )


def test_spell_corrector_splits_glued_romanian_words_when_dictionary_confirms_parts():
    corrector = SpellCorrector()

    assert corrector.correct_text(
        "Direcției de montajși reparații utilajenergetic și tehnologicdin minister "
        "cu adjuncțiai ministrului și funcțiade conducere."
    ) == (
        "Direcției de montaj și reparații utilaj energetic și tehnologic din minister "
        "cu adjuncți ai ministrului și funcția de conducere."
    )


def test_spell_corrector_does_not_split_valid_words_ending_like_short_words():
    corrector = SpellCorrector()

    assert corrector.correct_text("aceeași exclude prevede") == "aceeași exclude prevede"


def test_real_dictionary_preserves_email_and_url_identifiers():
    corrector = SpellCorrector()
    assert corrector.available
    identifiers = "si@example.com https://example.com/pana/si?sa=da www.exemplu.ro/ţară"
    assert corrector.correct_text(f"pana si {identifiers}\nsi") == f"până și {identifiers}\nși"


def test_user_dictionary_overrides_preferred_diacritics_and_can_be_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(spell_corrector, "USER_WORDS_PATH", tmp_path / "words.txt")
    assert spell_corrector.add_user_word("pana")["changed"]
    assert spell_corrector.add_user_word("montajsi")["changed"]
    accepted = SpellCorrector()
    assert accepted.available
    assert accepted.correct_text("pana Pana montajsi") == "pana Pana montajsi"
    assert spell_corrector.remove_user_word("pana")["changed"]
    assert SpellCorrector().correct_text("pana") == "până"


def test_parallel_dictionary_changes_preserve_every_accepted_word(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setattr(spell_corrector, "USER_WORDS_PATH", tmp_path / "words.txt")
    words = [f"termen{chr(97 + number)}" for number in range(20)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert all(result["ok"] for result in pool.map(spell_corrector.add_user_word, words))
    assert spell_corrector.load_user_words() == set(words)
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert all(result["ok"] for result in pool.map(spell_corrector.remove_user_word, words[::2]))
    assert spell_corrector.load_user_words() == set(words[1::2])


def test_dictionary_publish_failure_preserves_previous_words(tmp_path, monkeypatch):
    monkeypatch.setattr(spell_corrector, "USER_WORDS_PATH", tmp_path / "words.txt")
    spell_corrector.add_user_word("acceptat")

    def fail_replace(*args):
        raise OSError("disk unavailable")

    monkeypatch.setattr(spell_corrector.os, "replace", fail_replace)
    import pytest
    with pytest.raises(OSError, match="disk unavailable"):
        spell_corrector.add_user_word("nou")
    assert spell_corrector.load_user_words() == {"acceptat"}
    assert not list(tmp_path.glob("*.tmp"))
