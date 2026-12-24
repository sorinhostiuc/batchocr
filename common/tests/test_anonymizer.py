from common.anonymizer import anonymize_text, find_sensitive_spans
import pytest


def _valid_cnp(first_twelve: str = "196052212345") -> str:
    key = "279146358279"
    checksum = sum(int(digit) * int(weight) for digit, weight in zip(first_twelve, key)) % 11
    return first_twelve + str(1 if checksum == 10 else checksum)


def _options(**overrides):
    options = {
        "enabled": True,
        "cnp": True,
        "email": False,
        "phone": False,
        "address": False,
        "name": False,
        "id_series": False,
        "name_mode": "rules",
    }
    options.update(overrides)
    return options


def test_anonymization_is_disabled_by_default():
    source = "ION POPESCU, CNP 1960522123450"
    assert anonymize_text(source) == source


def test_known_name_pair_is_case_insensitive():
    assert anonymize_text("ION POPESCU\n", _options(name=True, cnp=False)) == "[NUME]\n"
    assert anonymize_text("ion popescu\n", _options(name=True, cnp=False)) == "[NUME]\n"


def test_labelled_spaced_cnp_is_redacted_even_if_ocr_checksum_is_bad():
    source = "C.N.P.: 1 9 6 0 5 2 2 1 2 3 4 5 0"
    assert anonymize_text(source, _options()) == "C.N.P.: [CNP]"


def test_valid_unlabelled_compact_cnp_is_redacted():
    cnp = _valid_cnp()
    assert anonymize_text(f"Identificator {cnp}", _options()) == "Identificator [CNP]"


def test_unlabelled_arbitrary_thirteen_digit_number_is_preserved():
    source = "Număr dosar 1234567890123"
    assert anonymize_text(source, _options()) == source


def test_labelled_compact_cnp_is_redacted_defensively():
    assert anonymize_text("Cod numeric personal=1234567890123", _options()) == "Cod numeric personal=[CNP]"


def test_sensitive_spans_locate_uppercase_name_and_spaced_cnp():
    source = "Nume: ION POPESCU, C.N.P.: 1 9 6 0 5 2 2 1 2 3 4 5 0"
    spans = find_sensitive_spans(source, _options(name=True))
    values = [source[start:end] for start, end in spans]

    assert "ION POPESCU" in values
    assert "1 9 6 0 5 2 2 1 2 3 4 5 0" in values


@pytest.mark.parametrize("category,source,secret,marker", [
    ("cnp", "CNP: 1960522123450", "1960522123450", "[CNP]"),
    ("email", "Contact: si@example.com", "si@example.com", "[EMAIL]"),
    ("phone", "Telefon: +40 722 123 456", "+40 722 123 456", "[TELEFON]"),
    ("id_series", "Act: seria RX nr. 123456", "seria RX nr. 123456", "[ACT IDENTITATE]"),
    ("address", "Adresa: strada Lalelelor 12, București", "strada Lalelelor 12, București", "[ADRESA]"),
    ("name", "Nume: Ion Popescu", "Ion Popescu", "[NUME]"),
])
def test_each_category_only_redacts_when_both_switches_are_on(category, source, secret, marker):
    options = dict.fromkeys(("cnp", "email", "phone", "id_series", "address", "name"), False)
    options.update(enabled=True, name_mode="rules")
    assert anonymize_text(source, options) == source
    assert find_sensitive_spans(source, options) == []
    options[category] = True
    assert secret not in anonymize_text(source, options)
    assert marker in anonymize_text(source, options)
    assert secret in [source[start:end] for start, end in find_sensitive_spans(source, options)]
    options["enabled"] = False
    assert anonymize_text(source, options) == source
    assert find_sensitive_spans(source, options) == []


def test_romanian_model_generic_labels_are_decoded_before_aggregation():
    from types import SimpleNamespace
    from common import anonymizer as module

    config = SimpleNamespace(id2label={i: f"LABEL_{i}" for i in range(31)}, max_position_embeddings=512)
    tokenizer = SimpleNamespace(model_max_length=10**30)
    module._configure_ner_model(SimpleNamespace(config=config), tokenizer, module._NER_MODEL_ID)
    assert config.id2label[0] == "O"
    assert config.id2label[1] == "B-PERSON"
    assert config.id2label[2] == "I-PERSON"
    assert config.label2id["I-PERSON"] == 2
    assert tokenizer.model_max_length == 512


def test_custom_model_labels_are_not_reinterpreted_as_ronec():
    from types import SimpleNamespace
    from common import anonymizer as module

    labels = {i: f"LABEL_{i}" for i in range(31)}
    config = SimpleNamespace(id2label=labels.copy(), max_position_embeddings=512)
    tokenizer = SimpleNamespace(model_max_length=256)
    module._configure_ner_model(SimpleNamespace(config=config), tokenizer, "custom/model")
    assert config.id2label == labels
    assert tokenizer.model_max_length == 256


def test_hybrid_mode_adds_ner_spans_and_rules_mode_does_not_call_model(monkeypatch):
    from types import SimpleNamespace
    from common import anonymizer as module

    class Pipeline:
        tokenizer = SimpleNamespace(is_fast=True, model_max_length=512)
        def __call__(self, text, **kwargs):
            assert kwargs["stride"] == 64
            assert "ş" not in text
            start = text.index("Xavier Dumont")
            return [{"entity_group": "PER", "start": start, "end": start + len("Xavier Dumont")}]

    monkeypatch.setattr(module, "_load_ner_pipeline", lambda: Pipeline())
    source = "La şedință a participat Xavier Dumont."
    assert "Xavier Dumont" in anonymize_text(source, _options(name=True, name_mode="rules"))
    assert anonymize_text(source, _options(name=True, name_mode="hybrid")) == "La şedință a participat [NUME]."
    assert [source[s:e] for s, e in find_sensitive_spans(source, _options(name=True, name_mode="hybrid"))] == ["Xavier Dumont"]
