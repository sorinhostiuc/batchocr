"""
Corecție ortografică română cu Hunspell (spylls).
Echivalent: SpellCorrector.swift

Folosește dicționarele Hunspell ro_RO (.dic + .aff) de la LibreOffice.
"""

import os
import re
import sys
import tempfile
import threading
import unicodedata
import urllib.request
from pathlib import Path

from .runtime_paths import runtime_path


# ---------------------------------------------------------------------------
# Căi dicționare
# ---------------------------------------------------------------------------

def _resource_dir() -> Path:
    """Returnează directorul cu resurse (funcționează și în PyInstaller)."""
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "dictionaries"
    return Path(__file__).parent / "dictionaries"


def _user_words_dir() -> Path:
    return runtime_path("dictionaries")


DICT_DIR = _resource_dir()
DICT_BASE = DICT_DIR / "ro_RO"
USER_WORDS_PATH = _user_words_dir() / "user_words.txt"
_USER_WORDS_LOCK = threading.RLock()
_URL_OR_EMAIL_RE = re.compile(
    r"(?:https?://\S+|www\.\S+|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})",
    re.IGNORECASE,
)

# URL-uri dicționar românesc Hunspell (wooorm/dictionaries, reambalate din LibreOffice)
_DIC_URL = "https://raw.githubusercontent.com/wooorm/dictionaries/main/dictionaries/ro/index.dic"
_AFF_URL = "https://raw.githubusercontent.com/wooorm/dictionaries/main/dictionaries/ro/index.aff"


def ensure_dictionaries() -> bool:
    """Descarcă dicționarele dacă lipsesc. Returnează True dacă sunt disponibile."""
    dic_path = DICT_DIR / "ro_RO.dic"
    aff_path = DICT_DIR / "ro_RO.aff"

    if dic_path.exists() and aff_path.exists():
        return True

    DICT_DIR.mkdir(parents=True, exist_ok=True)

    try:
        for url, dest in [(_DIC_URL, dic_path), (_AFF_URL, aff_path)]:
            if not dest.exists():
                urllib.request.urlretrieve(url, dest)
        return True
    except Exception as e:
        print(f"[SpellCorrector] Nu am putut descărca dicționarele: {e}")
        return False


def _normalize_user_word(word: str) -> str:
    return " ".join(str(word or "").strip().split()).lower()


def load_user_words() -> set[str]:
    try:
        return {
            _normalize_user_word(line)
            for line in USER_WORDS_PATH.read_text(encoding="utf-8").splitlines()
            if _normalize_user_word(line)
        }
    except Exception:
        return set()


def add_user_word(word: str) -> dict:
    clean = _normalize_user_word(word)
    if not clean:
        return {"ok": False, "error": "empty word"}
    if not _WORD_RE.fullmatch(clean):
        return {"ok": False, "error": "invalid word"}
    with _USER_WORDS_LOCK:
        words = load_user_words()
        changed = clean not in words
        words.add(clean)
        _write_user_words(words)
    return {"ok": True, "word": clean, "changed": changed, "count": len(words)}


def remove_user_word(word: str) -> dict:
    clean = _normalize_user_word(word)
    if not clean:
        return {"ok": False, "error": "empty word"}
    with _USER_WORDS_LOCK:
        words = load_user_words()
        changed = clean in words
        words.discard(clean)
        _write_user_words(words)
    return {"ok": True, "word": clean, "changed": changed, "count": len(words)}


def _write_user_words(words: set[str]) -> None:
    """Publish a complete dictionary; readers never see a half-written file."""
    USER_WORDS_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=USER_WORDS_PATH.parent,
            prefix="user-words-", suffix=".tmp", delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(("\n".join(sorted(words)) + "\n") if words else "")
        os.replace(temporary, USER_WORDS_PATH)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def suggest(word: str) -> list[str]:
    """Return Hunspell suggestions for a word (for context menu)."""
    if not ensure_dictionaries():
        return []
    word = str(word or "").strip()
    if not word or len(word) < 2:
        return []
    try:
        c = SpellCorrector()
        if not c.available or not c._dictionary:
            return []
        # spylls Dictionary.suggest returns a list of (word,) tuples
        raw = c._dictionary.suggest(word)
        return [r[0] if isinstance(r, tuple) else r for r in raw]
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Levenshtein (port fidel din SpellCorrector.swift)
# ---------------------------------------------------------------------------

def _levenshtein(s1: str, s2: str) -> int:
    a, b = list(s1), list(s2)
    m, n = len(a), len(b)
    if m == 0:
        return n
    if n == 0:
        return m

    prev = list(range(n + 1))
    curr = [0] * (n + 1)

    for i in range(1, m + 1):
        curr[0] = i
        for j in range(1, n + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
        prev, curr = curr, prev

    return prev[n]


def _match_case(original: str, replacement: str) -> str:
    if original == original.upper() and len(original) > 1:
        return replacement.upper()
    if original[0].isupper():
        return replacement[0].upper() + replacement[1:]
    return replacement


_ROMANIAN_OCR_GLYPH_MAP = str.maketrans({
    "Ā": "Ă",
    "ā": "ă",
    "Ş": "Ș",
    "ş": "ș",
    "Ţ": "Ț",
    "ţ": "ț",
})


def normalize_romanian_ocr_glyphs(text: str) -> str:
    """Normalize common OCR glyph confusions in Romanian text.

    Tesseract sometimes emits Latin macron/cedilla letters for Romanian breve
    and comma-below letters. These are not valid Romanian orthography and also
    bypass the Hunspell token regex if left as-is.
    """
    value = unicodedata.normalize("NFC", str(text or ""))
    value = value.translate(_ROMANIAN_OCR_GLYPH_MAP)
    return unicodedata.normalize("NFC", value)


# ---------------------------------------------------------------------------
# Regex pentru tokenizare (litere românești + cratime/apostrofuri)
# ---------------------------------------------------------------------------

_WORD_RE = re.compile(r"[a-zA-ZăâîșțĂÂÎȘȚ]+(?:[-'][a-zA-ZăâîșțĂÂÎȘȚ]+)*")

# Mapping pentru generarea variantelor cu diacritice. Un 'a' poate fi {a, ă, â},
# 'i' poate fi {i, î}, etc. OCR-ul Tesseract pe română pierde aproape exclusiv
# diacritice — restul greșelilor sunt prea ambigue pentru a fi corectate safe.
_DIACRITIC_CANDIDATES: dict[str, tuple[str, ...]] = {
    "a": ("a", "ă", "â"), "A": ("A", "Ă", "Â"),
    "i": ("i", "î"),       "I": ("I", "Î"),
    "s": ("s", "ș"),       "S": ("S", "Ș"),
    "t": ("t", "ț"),       "T": ("T", "Ț"),
}

# Limită de siguranță: dacă sunt multe poziții convertibile, explozia combinațiilor
# devine costisitoare. Cuvintele foarte lungi cu multe vocale sunt oricum rare.
_MAX_VARIANT_POSITIONS = 10

_PREFERRED_DIACRITICS = {
    # legal / administrative OCR words where the non-diacritic form may also
    # exist in Hunspell, so pure dictionary lookup is too conservative.
    "judecata": "judecată",
    "judecatii": "judecății",
    "catre": "către",
    "pana": "până",
    "cand": "când",
    "sa": "să",
    "si": "și",
    "rugam": "rugăm",
    "contestatie": "contestație",
    "contestatia": "contestația",
    "contestatiei": "contestației",
    "dispozitiile": "dispozițiile",
    "dispozitiilor": "dispozițiilor",
    "cunostinta": "cunoștință",
    "cunostinta": "cunoștință",
    "mentionati": "menționați",
    "mentionat": "menționat",
    "mentionata": "menționată",
    "parat": "pârât",
    "paratul": "pârâtul",
    "parata": "pârâta",
    "paratii": "pârâții",
    "reclamanta": "reclamantă",
    "asigurari": "asigurări",
    "sedinta": "ședință",
    "instanta": "instanță",
    "instantei": "instanței",
    "comunicata": "comunicată",
    "efectuata": "efectuată",
    "stabilita": "stabilită",
    "platii": "plății",
    "capacitatii": "capacității",
    "national": "național",
    "nationala": "națională",
    "natională": "națională",
    "institutul": "institutul",
}

_GLUED_SHORT_RIGHT_WORDS = {
    "ai",
    "al",
    "ale",
    "cu",
    "de",
    "din",
    "în",
    "in",
    "la",
    "pe",
    "și",
    "si",
}


def _diacritic_variants(word: str) -> list[str]:
    """Generează toate variantele cuvântului cu diacritice românești adăugate/omise.
    Exclude varianta originală din rezultat."""
    positions: list[int] = [
        i for i, c in enumerate(word) if c in _DIACRITIC_CANDIDATES
    ]
    if not positions or len(positions) > _MAX_VARIANT_POSITIONS:
        return []

    variants: list[str] = [word]
    for i in positions:
        candidates = _DIACRITIC_CANDIDATES[word[i]]
        new_variants: list[str] = []
        for v in variants:
            for c in candidates:
                new_variants.append(v[:i] + c + v[i + 1:])
        variants = new_variants

    return [v for v in variants if v != word]


# ---------------------------------------------------------------------------
# SpellCorrector
# ---------------------------------------------------------------------------

class SpellCorrector:
    """Corecție ortografică cu Hunspell românesc via spylls."""

    def __init__(self):
        self._dictionary = None
        self._user_words: set[str] = set()
        self._cache: dict[str, str] = {}
        self._available: bool | None = None

    @property
    def available(self) -> bool:
        if self._available is None:
            self._available = self._try_load()
        return self._available

    def _try_load(self) -> bool:
        if not ensure_dictionaries():
            return False
        try:
            from spylls.hunspell import Dictionary
            self._dictionary = Dictionary.from_files(str(DICT_BASE))
            self._user_words = load_user_words()
            return True
        except Exception as e:
            print(f"[SpellCorrector] Nu am putut încărca dicționarul: {e}")
            return False

    # ------------------------------------------------------------------
    # API public
    # ------------------------------------------------------------------

    def correct_text(self, text: str) -> str:
        available = self.available

        def correct_prose(value: str) -> str:
            value = normalize_romanian_ocr_glyphs(value)
            if not available:
                return value
            return "\n".join(self._correct_line(line) for line in value.split("\n"))

        # Addresses and URL paths are identifiers, including when their parts
        # happen to be Romanian words. Preserve them before glyph correction.
        pieces: list[str] = []
        start = 0
        for match in _URL_OR_EMAIL_RE.finditer(text):
            pieces.extend((correct_prose(text[start:match.start()]), match.group()))
            start = match.end()
        pieces.append(correct_prose(text[start:]))
        return "".join(pieces)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _correct_line(self, line: str) -> str:
        result: list[str] = []
        last_end = 0

        for match in _WORD_RE.finditer(line):
            # Adaugă textul dintre cuvinte (spații, punctuație)
            result.append(line[last_end : match.start()])
            word = match.group()
            result.append(self._correct_word(word))
            last_end = match.end()

        result.append(line[last_end:])
        corrected = "".join(result)
        corrected = self._restore_glued_word_boundaries(corrected)
        corrected = re.sub(r"\bva\s+(rugăm|aducem|mulțumim|transmitem|comunicăm)\b", r"vă \1", corrected, flags=re.IGNORECASE)
        return corrected

    def _dictionary_lookup(self, word: str) -> bool:
        value = normalize_romanian_ocr_glyphs(str(word or ""))
        if not value:
            return False
        if _normalize_user_word(value) in self._user_words:
            return True
        return bool(self._dictionary and self._dictionary.lookup(value))

    def _correct_candidate_part(self, part: str) -> str | None:
        value = normalize_romanian_ocr_glyphs(str(part or ""))
        if not value:
            return None

        if _normalize_user_word(value) in self._user_words:
            return value

        preferred = _PREFERRED_DIACRITICS.get(value.lower())
        if preferred:
            candidate = _match_case(value, preferred)
            if self._dictionary_lookup(candidate) or candidate.lower() in _GLUED_SHORT_RIGHT_WORDS:
                return candidate

        if self._dictionary_lookup(value):
            return value

        if len(value) >= 4:
            valid = [v for v in _diacritic_variants(value) if self._dictionary_lookup(v)]
            if len(valid) == 1:
                return valid[0]
        return None

    def _split_glued_word(self, word: str) -> str:
        value = normalize_romanian_ocr_glyphs(str(word or ""))
        if (
            len(value) < 7
            or "-" in value
            or "'" in value
            or any(c.isdigit() for c in value)
            or value[:1].isupper()
            or self._dictionary_lookup(value)
        ):
            return value

        candidates: list[tuple[int, str]] = []
        for split_at in range(3, len(value) - 1):
            left_raw = value[:split_at]
            right_raw = value[split_at:]
            right_lower = right_raw.lower()
            short_right = right_lower in _GLUED_SHORT_RIGHT_WORDS
            if len(right_raw) < 4 and not short_right:
                continue

            left = self._correct_candidate_part(left_raw)
            right = self._correct_candidate_part(right_raw)
            if not left or not right:
                continue

            right_is_short = right.lower() in _GLUED_SHORT_RIGHT_WORDS
            if not right_is_short and (len(left) < 4 or len(right) < 4):
                continue

            score = (100 if right_is_short else 50) + min(len(right), 12)
            candidates.append((score, f"{left} {right}"))

        if not candidates:
            return value

        candidates.sort(key=lambda item: item[0], reverse=True)
        if len(candidates) > 1 and candidates[0][0] == candidates[1][0]:
            return value
        return candidates[0][1]

    def _restore_glued_word_boundaries(self, line: str) -> str:
        value = str(line or "")
        for _ in range(2):
            updated = _WORD_RE.sub(lambda m: self._split_glued_word(m.group(0)), value)
            if updated == value:
                break
            value = updated
        return value

    def _correct_word(self, word: str) -> str:
        """Corector minimalist: restaurează DOAR diacriticele românești, și numai
        când rezultatul e neambiguu. Nu folosește Hunspell `suggest()` (care a dat
        prea multe false pozitive tip "având" → "avans").

        Reguli:
          1. Filtre hard: <4 caractere, conține cifre, începe cu majusculă → skip.
          2. Dacă e deja în dicționar → neschimbat.
          3. Altfel: generăm toate variantele cu diacritice și alegem UNA singură,
             doar dacă există exact una validă în dicționar. Zero sau >1 → skip.
        """
        if _normalize_user_word(word) in self._user_words:
            return word

        # Preferințe pentru limbaj juridic/administrativ. Se aplică
        # înainte de lookup, pentru că forma fără diacritice poate fi și ea
        # acceptată de dicționar.
        preferred = _PREFERRED_DIACRITICS.get(word.lower())
        if preferred:
            return _match_case(word, preferred)

        # 1. Filtre
        if len(word) < 4:
            return word
        if any(c.isdigit() for c in word):
            return word
        if word[0].isupper():
            return word

        # 2. Cache + lookup
        if word in self._cache:
            return self._cache[word]
        if _normalize_user_word(word) in self._user_words:
            self._cache[word] = word
            return word
        if self._dictionary.lookup(word):
            self._cache[word] = word
            return word

        # 3. Variante cu diacritice; acceptă doar dacă UNA e validă
        valid: list[str] = [
            v for v in _diacritic_variants(word) if self._dictionary.lookup(v)
        ]
        if len(valid) == 1:
            self._cache[word] = valid[0]
            return valid[0]

        self._cache[word] = word
        return word
