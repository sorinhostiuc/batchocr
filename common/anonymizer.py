"""Lightweight OCR text anonymization helpers."""

from __future__ import annotations

import re
import os
import threading
from datetime import date


_CNP_LABELED_RE = re.compile(
    r"(?P<label>(?<!\w)(?:C\s*\.?\s*N\s*\.?\s*P\.?|cod(?:ul)?\s+numeric\s+personal))"
    r"(?P<separator>\s*(?::|=|[-–—])?\s*)"
    r"(?P<number>[1-9](?:[\s.\-/]?\d){12})(?![\s.\-/]?\d)",
    re.IGNORECASE,
)
_CNP_COMPACT_RE = re.compile(r"(?<!\d)([1-9]\d{12})(?!\d)")
_EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
_PHONE_RE = re.compile(r"(?<!\d)(?:\+40|0040|0)\s?(?:7\d{2}|2\d{2}|3\d{2})[\s.\-]?\d{3}[\s.\-]?\d{3}(?!\d)")
_ID_SERIES_RE = re.compile(r"\b(?:seria|serie)\s+[A-Z]{1,3}\s*(?:nr\.?|num[ăa]rul?)?\s*\d{5,8}\b", re.IGNORECASE)
_ADDRESS_RE = re.compile(
    r"\b(?:str\.?|strada|bd\.?|bulevardul|calea|aleea|intrarea|șos\.?|soseaua|sat|comuna|oraș(?:ul)?|oras(?:ul)?|mun\.?|municipiul|jud\.?|județ(?:ul)?|judet(?:ul)?)"
    r"\s+[^,\n;]{2,80}(?:[,;]\s*[^,\n;]{1,60}){0,3}",
    re.IGNORECASE,
)

# ── Name detection ────────────────────────────────────────────────────────
_NAME_WORD = r"[A-ZĂÂÎȘȚ][A-ZĂÂÎȘȚa-zăâîșț'`.-]{1,}"
_NAME_PHRASE = rf"{_NAME_WORD}(?:\s+{_NAME_WORD}){{1,4}}"

# Known institution/organisation acronyms that are NOT personal names
_INSTITUTION_WORDS = {
    "INSTITUTUL", "NAȚIONAL", "NATIONAL", "MEDICINĂ", "MEDICINA", "LEGALĂ", "LEGALA",
    "MINA", "MINOVICI", "TRIBUNALUL", "JUDECĂTORIA", "JUDECATORIA",
    "CURTEA", "UNIVERSITATEA", "SPITALUL", "PRIMĂRIA", "PRIMARIA",
    "CONSILIUL", "MINISTERUL", "AGENȚIA", "AGENTIA", "DIRECȚIA", "DIRECTIA",
    "SERVICIUL", "BIROUL", "INSPECTORATUL", "PREFECTURA",
    "BUCUREȘTI", "BUCURESTI", "ROMÂNIA", "ROMANIA", "GUVERNUL",
    "PARLAMENTUL", "SENATUL", "AUTORITATEA", "OFICIUL", "REGISTRUL",
}

# Label-like words that appear before names (not after)
# Includes honorifics, legal appellatives, and professional titles.
_NAME_LABELS = {
    # Honorifics
    "dl", "dna", "d-lui", "d-nei", "domnul", "doamna", "domnului", "doamnei",
    "domnișoara", "domnisoara", "d-ra", "dra",
    # Civil procedure
    "reclamantul", "reclamanta", "pârâtul", "paratul", "pârâta", "parata",
    "apelantul", "apelanta", "intimatul", "intimata",
    "recurentul", "recurenta", "reclamantul-recurent", "pârâtul-recurent",
    "intervenientul", "intervenienta", "chematul", "chemata",
    "petentul", "petenta", "contestatorul", "contestatoarea",
    "debitorul", "debitorul-poprit", "creditorul", "creditoarea",
    "terțul", "tertul", "popritul", "poprita",
    # Criminal procedure
    "inculpatul", "inculpata", "partea", "vătămată", "vatamata",
    "procurorul", "condamnatul", "condamnata",
    "revizuientul", "revizuienta", "denunțătorul", "denuntatorul",
    # Administrative / other
    "numitul", "numita", "subsemnatul", "subsemnata",
    "titularul", "titulara", "solicitantul", "solicitanta",
    "beneficiarul", "beneficiara", "moștenitorul", "mostenitorul",
    "testatorul", "testatoarea", "tutorele",
    "cetățeanul", "cetateanul", "cetățeanca", "cetateanca",
    # Professional titles
    "avocat", "avocatul", "avocata", "notar", "notarul", "notara",
    "medic", "medicul", "dr", "doctor", "doctorul",
    "prof", "profesor", "profesorul", "conf", "conferențiar",
    "expertul", "experta", "martorul", "martora",
    "reprezentat", "reprezentata", "reprezentantul", "reprezentanta",
    "director", "directorul", "directoarea",
    "primar", "primarul", "președinte", "presedinte", "președintele",
    "secretar", "secretarul", "grefierul",
    "inspector", "inspectorul", "procuror", "procurorul",
    "polițistul", "politistul", "agentul",
    "nume", "numele", "prenume", "prenumele",
    "numele și prenumele",
}

# Context words that indicate a preceding capitalized phrase is likely a name
_NAME_CONTEXT_AFTER = {
    "cnp", "domiciliat", "domiciliată", "domiciliata", "născut", "nascut",
    "născută", "nascuta", "având", "avand", "posesor", "posesoare",
    "identificat", "identificată", "identificata", "legitimat", "legitimată", "legitimata",
    "cnp-ul", "domiciliul", "reședința", "resedinta",
}

# Pattern 1: Label + name with context
_NAME_LABEL_RE = re.compile(
    rf"\b({'|'.join(_NAME_LABELS)})"
    rf"(\s*(?:,|:|-|–|—)?\s+)"
    rf"({_NAME_PHRASE})"
    rf"(?=\s*(?:,|;|\.|\n|{'|'.join(_NAME_CONTEXT_AFTER)}|\bCNP\b|$))",
    re.IGNORECASE,
)

_SUBSEMNAT_RE = re.compile(
    rf"\b(subsemnat(?:ul|a|ii|ele)?)"
    rf"(\s*(?:,|:|-|–|—)?\s+)"
    rf"(?:eu\s*,?\s+)?"
    rf"({_NAME_PHRASE})"
    rf"(?=\s*(?:,|;|\.|\n|{'|'.join(_NAME_CONTEXT_AFTER)}|\bCNP\b|$))",
    re.IGNORECASE,
)

# Pattern 2: Name immediately before CNP or domiciliat (no label)
_NAME_BEFORE_CNP_RE = re.compile(
    rf"\b({_NAME_PHRASE})(?=\s*,?\s*CNP\b)",
    re.IGNORECASE,
)
_NAME_BEFORE_DOMICILE_RE = re.compile(
    rf"\b({_NAME_PHRASE})(?=\s*,?\s+domiciliat(?:ă|a)?\b)",
    re.IGNORECASE,
)

# Pattern 3: "persoana în cauză" + name
_PERSON_IN_CAUSE_RE = re.compile(
    rf"\b(persoana\s+(?:în|in)\s+cauză|persoanei\s+(?:în|in)\s+cauză)(\s*:?\s+)({_NAME_PHRASE})"
    rf"(?=\s*(?:,|;|\.|\n|CNP\b|domiciliat|domiciliată|domiciliata|$))",
    re.IGNORECASE,
)

# Pattern 4: "aparținând domnului/doamnei" + name
_APARTINAND_RE = re.compile(
    rf"\b(aparțin(?:ând|and)\s+(?:domnului|doamnei|domnul|doamna))(\s*:?\s+)({_NAME_PHRASE})"
    rf"(?=\s*(?:,|;|\.|\n|CNP\b|domiciliat|$))",
    re.IGNORECASE,
)

# Pattern 5: Standalone capitalized name phrase (2+ words) followed by context
_STANDALONE_NAME_RE = re.compile(
    rf"\b({_NAME_PHRASE})"
    rf"(?=\s*(?:,|;)\s*(?:{'|'.join(_NAME_CONTEXT_AFTER)}|CNP)\b)",
    re.IGNORECASE,
)


def _is_institution(text: str) -> bool:
    """True if a capitalized phrase looks like an institution, not a person."""
    words = set(text.upper().split())
    return bool(words & _INSTITUTION_WORDS) or len(words) > 6


# ── Romanian names dictionary ────────────────────────────────────────────────
# Common first names and last names for detecting name pairs in text.
# Sources: Romanian Directorate for Personal Records, census data, Wikipedia.

_RO_FIRST_NAMES: set[str] = {
    # Male — top 50 by frequency
    "Ioan", "Ion", "Gheorghe", "Constantin", "Mihai", "Ionuț", "Ionut",
    "Gabriel", "Alexandru", "Vasile", "George", "Ionel", "Cosmin",
    "Andrei", "Costel", "Mihail", "Florin", "Cristian", "Daniel",
    "Marian", "Marius", "Adrian", "Nicolae", "Ștefan", "Stefan",
    "Luca", "Radu", "Bogdan", "Vlad", "Mircea", "Petre", "Dumitru",
    "Marin", "Ilie", "Iulian", "Lucian", "Paul", "Sorin", "Tudor",
    "Victor", "Cornel", "Cătălin", "Catalin", "Emil", "Eugen",
    "Grigore", "Horia", "Laurențiu", "Laurentiu", "Liviu", "Octavian",
    "Ovidiu", "Petru", "Răzvan", "Razvan", "Robert", "Romeo",
    "Sebastian", "Sergiu", "Silviu", "Simion", "Teodor", "Tiberiu",
    "Traian", "Valentin", "Viorel", "Virgil", "Dorel", "Aurel",
    "David", "Matei", "Nicolas", "Darius", "Lucas", "Eduard",
    "Denis", "Raul", "Alin", "Ciprian", "Dorian", "Dragoș", "Dragos",
    "Marcel", "Oscar", "Rareș", "Rares", "Sorin", "Valeriu",
    "Toma", "Filip", "Iacob", "Marcu", "Samuil", "Timotei",
    # Female — top 50 by frequency
    "Maria", "Elena", "Ioana", "Mihaela", "Gabriela", "Georgiana",
    "Ionela", "Georgeta", "Ileana", "Oana", "Andreea", "Ana",
    "Alexandra", "Cristina", "Daniela", "Mariana", "Rodica",
    "Alina", "Carmen", "Corina", "Doina", "Ecaterina", "Elisabeta",
    "Florentina", "Irina", "Liliana", "Loredana", "Luminița", "Luminita",
    "Magdalena", "Margareta", "Mioara", "Monica", "Nicoleta",
    "Olga", "Paula", "Raluca", "Roxana", "Simona", "Sofia",
    "Stela", "Viorica", "Violeta", "Angela", "Anișoara", "Anisoara",
    "Aurelia", "Aurora", "Camelia", "Claudia", "Constanța", "Constanta",
    "Diana", "Dorina", "Eliza", "Emilia", "Eugenia", "Felicia",
    "Florica", "Iulia", "Laura", "Lidia", "Lucia", "Lucreția", "Lucretia",
    "Mădălina", "Madalina", "Marcelina", "Nadia", "Natalia",
    "Paraschiva", "Rada", "Rozalia", "Sanda", "Silvia", "Smaranda",
    "Sorina", "Speranța", "Speranta", "Tatiana", "Teodora", "Valeria",
    "Veronica", "Victoria", "Zoe", "Zamfira", "Crina", "Lenuța", "Lenuta",
    "Ilinca", "Antonia", "Anastasia", "Eva", "Ștefania", "Stefania",
    "Adela", "Anca", "Bianca", "Daciana", "Delia", "Denisa",
    "Estera", "Gina", "Larisa", "Melania", "Minodora", "Narcisa",
    "Petronela", "Rebeca", "Sabina", "Sidonia", "Timea", "Vasilica",
}

# Top 50 Romanian last names by frequency (2007 census)
_RO_LAST_NAMES: set[str] = {
    # Top 10
    "Popa", "Popescu", "Pop", "Ionescu", "Radu", "Dumitrescu",
    "Stan", "Stoica", "Marin", "Tudor",
    # 11-50
    "Gheorghe", "Dinu", "Diaconu", "Barbu", "Alexandrescu",
    "Petrescu", "Rusu", "Florea", "Moldovan", "Cristea",
    "Moldoveanu", "Ardelean", "Ardeleanu", "Ungureanu",
    "Georgescu", "Constantinescu", "Marinescu", "Matei", "Munteanu",
    "Lungu", "Ciobanu", "Oprea", "Voicu", "Badea",
    "Cojocaru", "Dobre", "Sandu", "Ioniță", "Ionita", "Micu",
    "Toma", "Vasilescu", "Ene", "Neagu", "Șerban", "Serban",
    "Preda", "Drăgan", "Dragan", "Enache", "Leonte",
    "Chiriac", "Baciu", "David", "Filip", "Grecu", "Lupu",
    "Manole", "Mihăilescu", "Mihailescu", "Moise", "Olteanu",
    "Pavel", "Petcu", "Rotaru", "Stanciu", "Tănase", "Tanase",
    "Tudose", "Zaharia", "Costache", "Gavrilă", "Gavrila",
    "Groza", "Iacob", "Lazăr", "Lazar", "Manea", "Mocanu",
    "Neacșu", "Neacsu", "Nistor", "Pană", "Pana", "Pârvu", "Parvu",
    "Petrache", "Pintilie", "Roșu", "Rosu", "Sava", "Simion",
    "Solomon", "Stancu", "Suciu", "Toader", "Turcu", "Udrea",
    "Vlad", "Voinea", "Croitoru", "Dogaru", "Moraru",
    "Costea", "Luca", "Farcaș", "Farcas", "Roman", "Pușcașu", "Puscasu",
}

# Combine for name pair detection — two capitalized words where at least
# one matches a known first or last name.
_RO_ALL_NAMES = _RO_FIRST_NAMES | _RO_LAST_NAMES
_RO_ALL_NAMES_CASEFOLD = {name.casefold() for name in _RO_ALL_NAMES}
_NER_PIPELINE = None
_NER_LOAD_FAILED = False
_NER_MODEL_ID = "dumitrescustefan/bert-base-romanian-ner"
_NER_LOAD_LOCK = threading.Lock()
# The published checkpoint uses LABEL_0..LABEL_30 in config.json. Its BIO2
# order is documented by the author, rather than encoded in that config:
# https://huggingface.co/dumitrescustefan/bert-base-romanian-ner
_RONEC_LABELS = (
    "O", "B-PERSON", "I-PERSON", "B-ORG", "I-ORG", "B-GPE", "I-GPE",
    "B-LOC", "I-LOC", "B-NAT_REL_POL", "I-NAT_REL_POL", "B-EVENT", "I-EVENT",
    "B-LANGUAGE", "I-LANGUAGE", "B-WORK_OF_ART", "I-WORK_OF_ART",
    "B-DATETIME", "I-DATETIME", "B-PERIOD", "I-PERIOD", "B-MONEY", "I-MONEY",
    "B-QUANTITY", "I-QUANTITY", "B-NUMERIC", "I-NUMERIC", "B-ORDINAL",
    "I-ORDINAL", "B-FACILITY", "I-FACILITY",
)


def _configure_ner_model(model, tokenizer, model_id: str) -> None:
    config = model.config
    labels = getattr(config, "id2label", {}) or {}
    if model_id == _NER_MODEL_ID and labels == {
        index: f"LABEL_{index}" for index in range(len(_RONEC_LABELS))
    }:
        config.id2label = dict(enumerate(_RONEC_LABELS))
        config.label2id = {label: index for index, label in config.id2label.items()}
    # The checkpoint tokenizer also omits this limit. Without it a long page
    # reaches BERT with more than 512 tokens and the whole NER pass fails.
    capacity = getattr(config, "max_position_embeddings", None)
    if isinstance(capacity, int) and capacity > 2:
        tokenizer.model_max_length = min(tokenizer.model_max_length, capacity)


def _is_name_pair(word1: str, word2: str) -> bool:
    """True if two consecutive capitalized words look like a person name."""
    if word1.casefold() in _RO_ALL_NAMES_CASEFOLD or word2.casefold() in _RO_ALL_NAMES_CASEFOLD:
        return True
    return False


def _is_valid_cnp(value: str) -> bool:
    """Validate an unlabelled compact Romanian CNP before redacting it.

    Labelled values are handled separately and redacted defensively even when
    OCR errors make their checksum invalid. Requiring checksum + calendar date
    here prevents unrelated 13-digit identifiers from being treated as CNPs.
    """
    if len(value) != 13 or not value.isdigit() or value[0] == "0":
        return False

    checksum_key = "279146358279"
    checksum = sum(int(digit) * int(weight) for digit, weight in zip(value[:12], checksum_key)) % 11
    if checksum == 10:
        checksum = 1
    if checksum != int(value[12]):
        return False

    sex_century = int(value[0])
    year, month, day = int(value[1:3]), int(value[3:5]), int(value[5:7])
    centuries = {
        1: (1900,), 2: (1900,),
        3: (1800,), 4: (1800,),
        5: (2000,), 6: (2000,),
        # Resident/foreign-person series do not encode the century reliably.
        7: (1900, 2000), 8: (1900, 2000), 9: (1900, 2000),
    }.get(sex_century, ())
    for century in centuries:
        try:
            date(century + year, month, day)
            return True
        except ValueError:
            continue
    return False


def _redact_cnps(text: str) -> str:
    def replace_labelled(match: re.Match) -> str:
        separator = match.group("separator") or " "
        return f'{match.group("label")}{separator}[CNP]'

    out = _CNP_LABELED_RE.sub(replace_labelled, text)
    return _CNP_COMPACT_RE.sub(
        lambda match: "[CNP]" if _is_valid_cnp(match.group(1)) else match.group(0),
        out,
    )


def find_sensitive_spans(text: str, options: dict | None = None) -> list[tuple[int, int]]:
    """Locate character spans that the anonymizer considers sensitive.

    This mirrors :func:`anonymize_text` and is used to map detected PII back to
    OCR bounding boxes for irreversible visual PDF redaction.
    """
    opts = normalize_options(options)
    if not opts["enabled"] or not text:
        return []

    value = str(text)
    spans: list[tuple[int, int]] = []

    if opts["cnp"]:
        for match in _CNP_LABELED_RE.finditer(value):
            spans.append(match.span("number"))
        for match in _CNP_COMPACT_RE.finditer(value):
            if _is_valid_cnp(match.group(1)):
                spans.append(match.span(1))
    if opts["email"]:
        spans.extend(match.span() for match in _EMAIL_RE.finditer(value))
    if opts["phone"]:
        spans.extend(match.span() for match in _PHONE_RE.finditer(value))
    if opts["id_series"]:
        spans.extend(match.span() for match in _ID_SERIES_RE.finditer(value))
    if opts["address"]:
        spans.extend(match.span() for match in _ADDRESS_RE.finditer(value))
    if opts["name"]:
        for pattern, group in (
            (_SUBSEMNAT_RE, 3),
            (_NAME_LABEL_RE, 3),
            (_APARTINAND_RE, 3),
            (_PERSON_IN_CAUSE_RE, 3),
            (_NAME_BEFORE_CNP_RE, 1),
            (_NAME_BEFORE_DOMICILE_RE, 1),
            (_STANDALONE_NAME_RE, 1),
        ):
            spans.extend(match.span(group) for match in pattern.finditer(value))
        for match in _NAME_PAIR_KNOWN_RE.finditer(value):
            if _is_name_pair(match.group(1), match.group(2)):
                spans.append(match.span())
        if opts["name_mode"] == "hybrid":
            spans.extend(_ner_person_spans(value))

    return _merge_spans(spans)


def _load_ner_pipeline():
    """Load optional Romanian PERSON NER from local cache/runtime.

    By default this does not download models at OCR time. Install/cache the
    model through the runtime setup, or set BATCHOCR_ANON_NER_ALLOW_DOWNLOAD=1
    when an explicit online download is acceptable.
    """
    global _NER_PIPELINE, _NER_LOAD_FAILED
    if _NER_PIPELINE is not None:
        return _NER_PIPELINE
    if _NER_LOAD_FAILED:
        return None
    with _NER_LOAD_LOCK:
        return _load_ner_pipeline_locked()


def _load_ner_pipeline_locked():
    global _NER_PIPELINE, _NER_LOAD_FAILED
    if _NER_PIPELINE is not None or _NER_LOAD_FAILED:
        return _NER_PIPELINE
    try:
        from transformers import AutoModelForTokenClassification, AutoTokenizer, pipeline

        model_id = os.environ.get("BATCHOCR_ANON_NER_MODEL", _NER_MODEL_ID)
        local_only = os.environ.get("BATCHOCR_ANON_NER_ALLOW_DOWNLOAD") != "1"
        tokenizer = AutoTokenizer.from_pretrained(model_id, local_files_only=local_only)
        model = AutoModelForTokenClassification.from_pretrained(model_id, local_files_only=local_only)
        _configure_ner_model(model, tokenizer, model_id)
        _NER_PIPELINE = pipeline(
            "token-classification",
            model=model,
            tokenizer=tokenizer,
            aggregation_strategy="simple",
        )
    except Exception:
        _NER_LOAD_FAILED = True
        return None
    return _NER_PIPELINE


def _iter_ner_chunks(text: str, max_chars: int = 1800):
    start = 0
    n = len(text)
    while start < n:
        end = min(n, start + max_chars)
        if end < n:
            cut = max(text.rfind("\n", start, end), text.rfind(". ", start, end), text.rfind(" ", start, end))
            if cut > start + 200:
                end = cut + 1
        yield start, text[start:end]
        start = end


def _looks_like_person_span(value: str) -> bool:
    s = str(value or "").strip(" \t\r\n,;:.()[]{}")
    if not s or "[" in s or "]" in s:
        return False
    if any(ch.isdigit() for ch in s):
        return False
    if _is_institution(s):
        return False
    words = [w.strip(" \t\r\n,;:.()[]{}") for w in re.split(r"\s+", s) if w.strip()]
    if not words or len(words) > 5:
        return False
    clean_words = [w.replace("-", "") for w in words]
    if any(w.upper() in _INSTITUTION_WORDS for w in clean_words):
        return False
    if len(words) == 1:
        return words[0].casefold() in _RO_ALL_NAMES_CASEFOLD
    return any(w[:1].isupper() or w.isupper() for w in words)


def _ner_person_spans(text: str) -> list[tuple[int, int]]:
    nlp = _load_ner_pipeline()
    if nlp is None or not text:
        return []
    spans: list[tuple[int, int]] = []
    # Fast tokenizers can split long inputs into overlapping model-sized
    # windows while returning offsets in the original string.
    tokenizer = getattr(nlp, "tokenizer", None)
    use_stride = bool(getattr(tokenizer, "is_fast", False))
    chunks = [(0, text)] if use_stride else _iter_ner_chunks(text, max_chars=256)
    for offset, chunk in chunks:
        try:
            normalized = chunk.translate(str.maketrans("şţŞŢ", "șțȘȚ"))
            if use_stride:
                stride = min(64, max(1, tokenizer.model_max_length // 4))
                entities = nlp(normalized, stride=stride)
            else:
                entities = nlp(normalized)
        except Exception:
            continue
        for ent in entities or []:
            label = str(ent.get("entity_group") or ent.get("entity") or "").upper()
            if label.rsplit("-", 1)[-1] not in {"PERSON", "PER"}:
                continue
            start = ent.get("start")
            end = ent.get("end")
            if not isinstance(start, int) or not isinstance(end, int) or end <= start:
                continue
            abs_start, abs_end = offset + start, offset + end
            if _looks_like_person_span(text[abs_start:abs_end]):
                spans.append((abs_start, abs_end))
    return _merge_spans(spans)


def _merge_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if not merged or start > merged[-1][1]:
            merged.append((start, end))
        else:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
    return merged


def _replace_spans(text: str, spans: list[tuple[int, int]], replacement: str) -> str:
    out = text
    for start, end in reversed(_merge_spans(spans)):
        out = out[:start] + replacement + out[end:]
    return out


# Pattern: two or three consecutive capitalized words where at least one matches
_NAME_PAIR_RE_TEMPLATE = (
    r"\b({name})(?:\s+(?:și|si)\s+)?({name})\b"
)
_NAME_PAIR_KNOWN_RE = re.compile(
    r"\b([A-ZĂÂÎȘȚ][a-zăâîșț]{2,})"
    r"\s+(?:și\s+)?([A-ZĂÂÎȘȚ][a-zăâîșț]{2,})"
    r"(?=\s*(?:,|;|\.|\n|CNP|domiciliat|născut|nascut|având|avand|nr\.?\s*\d|\b))",
    re.IGNORECASE,
)


def normalize_options(options: dict | None) -> dict:
    raw = options or {}
    enabled = bool(raw.get("enabled", False))
    name_mode = str(raw.get("name_mode", raw.get("nameMode", "hybrid")) or "hybrid").lower()
    if name_mode not in {"rules", "hybrid"}:
        name_mode = "hybrid"
    return {
        "enabled": enabled,
        "cnp": bool(raw.get("cnp", True)),
        "email": bool(raw.get("email", True)),
        "phone": bool(raw.get("phone", True)),
        "address": bool(raw.get("address", True)),
        "name": bool(raw.get("name", True)),
        "name_mode": name_mode,
        "id_series": bool(raw.get("id_series", raw.get("idSeries", True))),
    }


def _anonymize_names_rules(text: str) -> str:
    out = text
    out = _SUBSEMNAT_RE.sub(
        lambda m: f"{m.group(1)}{m.group(2)}[NUME]",
        out,
    )
    # Label patterns (Name: X, dl. X, etc.)
    out = _NAME_LABEL_RE.sub(
        lambda m: f"{m.group(1)}{m.group(2)}[NUME]",
        out,
    )
    # "aparținând domnului X"
    out = _APARTINAND_RE.sub(
        lambda m: f"{m.group(1)}{m.group(2)}[NUME]",
        out,
    )
    # "persoana în cauză X"
    out = _PERSON_IN_CAUSE_RE.sub(
        lambda m: f"{m.group(1)}{m.group(2)}[NUME]",
        out,
    )
    # Name before CNP or domiciliat
    out = _NAME_BEFORE_CNP_RE.sub("[NUME]", out)
    out = _NAME_BEFORE_DOMICILE_RE.sub("[NUME]", out)
    # Standalone name phrase followed by context (e.g. "Popescu Ion, CNP ...")
    out = _STANDALONE_NAME_RE.sub("[NUME]", out)
    # Known name pairs: "Popescu Ion", "Ionescu Vasile", etc.
    out = _NAME_PAIR_KNOWN_RE.sub(
        lambda m: "[NUME]" if _is_name_pair(m.group(1), m.group(2)) else m.group(0),
        out,
    )
    return out


def _anonymize_names_ner(text: str) -> str:
    spans = _ner_person_spans(text)
    if not spans:
        return text
    return _replace_spans(text, spans, "[NUME]")


def anonymize_text(text: str, options: dict | None = None) -> str:
    opts = normalize_options(options)
    if not opts["enabled"] or not text:
        return text or ""
    out = str(text)
    if opts["cnp"]:
        out = _redact_cnps(out)
    if opts["email"]:
        out = _EMAIL_RE.sub("[EMAIL]", out)
    if opts["phone"]:
        out = _PHONE_RE.sub("[TELEFON]", out)
    if opts["id_series"]:
        out = _ID_SERIES_RE.sub("[ACT IDENTITATE]", out)
    if opts["address"]:
        out = _ADDRESS_RE.sub("[ADRESA]", out)
    if opts["name"]:
        out = _anonymize_names_rules(out)
        if opts["name_mode"] == "hybrid":
            out = _anonymize_names_ner(out)
    return out


def _manual_boxes_for_page(manual_boxes: dict | None, page) -> list[dict]:
    if not isinstance(manual_boxes, dict):
        return []
    seen: set[int] = set()
    for raw_page in (getattr(page, "original_page", 0), getattr(page, "page", 0)):
        try:
            page_number = int(raw_page)
        except (TypeError, ValueError):
            continue
        if page_number <= 0 or page_number in seen:
            continue
        seen.add(page_number)
        boxes = manual_boxes.get(str(page_number), manual_boxes.get(page_number, []))
        # Valid original-page identity is authoritative even when that page
        # has no boxes. Falling back to the working index targets another page.
        valid = [box for box in boxes if isinstance(box, dict)] if isinstance(boxes, list) else []
        rotation = int(getattr(page, "rotation_applied", 0) or 0) % 360
        if rotation:
            from .geometry import matrix_for_rotation, transform_normalized_region
            # Percent-space rotation is independent of the source's pixel size.
            matrix = matrix_for_rotation(100, 100, rotation)
            valid = [transform_normalized_region(box, matrix, (100, 100), (100, 100)) for box in valid]
        return valid
    return []


def _manual_rectangles_for_page(manual_boxes: dict | None, page) -> list[list[float]]:
    width = max(0.0, float(getattr(page, "width_px", 0) or 0))
    height = max(0.0, float(getattr(page, "height_px", 0) or 0))
    if width <= 0 or height <= 0:
        return []
    rectangles: list[list[float]] = []
    for box in _manual_boxes_for_page(manual_boxes, page):
        try:
            x = max(0.0, min(100.0, float(box.get("x", 0))))
            y = max(0.0, min(100.0, float(box.get("y", 0))))
            w = max(0.0, min(100.0 - x, float(box.get("w", 0))))
            h = max(0.0, min(100.0 - y, float(box.get("h", 0))))
        except (TypeError, ValueError):
            continue
        if w > 0 and h > 0:
            rectangles.append([
                width * x / 100.0,
                height * y / 100.0,
                width * w / 100.0,
                height * h / 100.0,
            ])
    return rectangles


def _bbox_intersects(left, right) -> bool:
    try:
        lx, ly, lw, lh = [float(value) for value in left[:4]]
        rx, ry, rw, rh = [float(value) for value in right[:4]]
    except (TypeError, ValueError, IndexError):
        return False
    if lw <= 0 or lh <= 0 or rw <= 0 or rh <= 0:
        return False
    return lx < rx + rw and lx + lw > rx and ly < ry + rh and ly + lh > ry


def manual_redaction_labels(
    paged,
    manual_boxes: dict | None,
    replacement: str = "[ANONIMIZAT]",
) -> dict[str, str]:
    """Derive safe text replacements for unlabeled manual visual regions.

    A manually drawn box must also remove the OCR/search text under it.  We use
    the intersecting paragraph where possible (conservative, but leak-safe) and
    fall back to the intersecting word sequence for word-only engines.
    """
    labels: dict[str, str] = {}
    if paged is None or not isinstance(manual_boxes, dict):
        return labels
    for page in getattr(paged, "pages", []) or []:
        rectangles = _manual_rectangles_for_page(manual_boxes, page)
        if not rectangles:
            continue
        for rect in rectangles:
            matched_paragraph = False
            for paragraph in getattr(page, "paragraphs", []) or []:
                if not isinstance(paragraph, dict):
                    continue
                bbox = paragraph.get("bbox")
                if bbox and _bbox_intersects(bbox, rect):
                    text = str(paragraph.get("text") or "").strip()
                    if text:
                        labels.setdefault(text, replacement)
                        matched_paragraph = True
            if matched_paragraph:
                continue
            words = [
                word for word in (getattr(page, "words", []) or [])
                if isinstance(word, dict)
                and str(word.get("text") or "").strip()
                and _bbox_intersects(word.get("bbox") or [], rect)
            ]
            words.sort(key=lambda item: (
                float((item.get("bbox") or [0, 0])[1]),
                float((item.get("bbox") or [0, 0])[0]),
            ))
            phrase = " ".join(str(word.get("text") or "").strip() for word in words).strip()
            if phrase:
                labels.setdefault(phrase, replacement)
    return labels


def anonymize_paged_result(
    paged,
    options: dict | None = None,
    manual_labels: dict[str, str] | None = None,
    manual_boxes: dict | None = None,
):
    opts = normalize_options(options)
    if not opts["enabled"] or paged is None:
        return paged

    labels = manual_redaction_labels(paged, manual_boxes)
    labels.update(manual_labels or {})

    def transform(value: str) -> str:
        out = str(value or "")
        for find, replacement in labels.items():
            if find and replacement:
                out = re.sub(re.escape(find), lambda _match: replacement, out, flags=re.IGNORECASE)
        return anonymize_text(out, opts)

    paged.text = transform(getattr(paged, "text", ""))
    manual_geometry_applied = False
    for page in getattr(paged, "pages", []) or []:
        manual_rectangles = _manual_rectangles_for_page(manual_boxes, page)
        for para in getattr(page, "paragraphs", []) or []:
            if "text" in para:
                bbox = para.get("bbox") if isinstance(para, dict) else None
                if bbox and any(_bbox_intersects(bbox, rect) for rect in manual_rectangles):
                    para["text"] = "[ANONIMIZAT]"
                    manual_geometry_applied = True
                else:
                    para["text"] = transform(str(para.get("text", "")))
        page.words = []
    if manual_geometry_applied:
        paged.text = "\n\n".join(
            str(para.get("text") or "")
            for page in (getattr(paged, "pages", []) or [])
            for para in (getattr(page, "paragraphs", []) or [])
            if isinstance(para, dict) and str(para.get("text") or "").strip()
        )
    return paged
