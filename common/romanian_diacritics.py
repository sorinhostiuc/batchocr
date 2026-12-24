"""Restaurare rapidă, 100% offline, a diacriticelor românești (ă, â, î, ș, ț).

Pipeline în 3 straturi:
1. Normalizare cedile vechi (`ş→ș`, `ţ→ț`, `Ş→Ș`, `Ţ→Ț`) — întotdeauna sigură.
2. Backend neural opțional (`ro_diacritics`) dacă este instalat în mediu.
3. Restaurator rapid încorporat (0 dependențe externe, <10 ms/pagină):
   - Dicționar neambiguu construit din `common/dictionaries/ro_RO.dic` (180k+ intrări)
     + listă curată de cuvinte/flexiuni românești frecvente (juridice, administrative,
     uzuale).
   - Reguli contextuale sigure pentru cuvinte funcționale (`și`, `în`, `să`, `vă rog`).
   - Protejează URL-uri, adrese email, coduri/acronime scurte (`SRL`, `CNP`, `PDF`),
     fraze pur englezești și păstrează exact capitalizarea (`Title`, `ALLCAPS`, `lower`).
"""
from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path


_CEDILLA_MAP = str.maketrans({
    "\u015f": "\u0219",  # ş -> ș
    "\u015e": "\u0218",  # Ş -> Ș
    "\u0163": "\u021b",  # ţ -> ț
    "\u0162": "\u021a",  # Ţ -> Ț
})

_FOLD_MAP = str.maketrans({
    "ă": "a", "â": "a", "î": "i", "ș": "s", "ț": "t",
    "Ă": "A", "Â": "A", "Î": "I", "Ș": "S", "Ț": "T",
    "ş": "s", "ţ": "t", "Ş": "S", "Ţ": "T",
})

_RO_DIACRITICS_SET = set("ăâîșțĂÂÎȘȚ")

# Cuvinte scurte, englezești sau ambigue pe care nu le convertim automat prin dicționar.
_NEVER_AUTO_REPLACE = {
    "a", "ai", "am", "an", "ap", "ar", "as", "at", "au", "ba", "be", "bl", "by",
    "ca", "ce", "ci", "cm", "cp", "cu", "da", "de", "do", "ea", "el", "en", "et",
    "eu", "fa", "fi", "go", "ha", "he", "hi", "id", "if", "ii", "il", "in", "is",
    "it", "kg", "km", "la", "le", "li", "ma", "me", "mg", "mi", "ml", "mm", "my",
    "ne", "ni", "no", "nr", "nu", "of", "ok", "on", "or", "pe", "re", "ro", "sa",
    "sc", "se", "si", "so", "st", "su", "ta", "te", "ti", "to", "tu", "un", "up",
    "us", "va", "ve", "vi", "we",
    # Ambigue frecvente în română (ambele forme cu și fără diacritice sunt valide)
    "ale", "apa", "are", "asa", "ast", "ata", "azi", "bun", "cam", "cap", "car",
    "cas", "cat", "cel", "cer", "cina", "com", "cos", "cum", "dar", "dat", "des",
    "din", "doi", "dor", "era", "este", "face", "fata", "fii", "fir", "fost",
    "iar", "ies", "iesi", "intra", "jur", "las", "lasa", "lei", "loc", "lor",
    "lua", "luna", "mai", "mare", "masa", "meu", "mic", "mod", "mult", "nas",
    "noi", "nou", "ora", "ori", "par", "pare", "parte", "pas", "pasa", "pat",
    "per", "plai", "poate", "pod", "pot", "prea", "prin", "pro", "pun", "pune",
    "pur", "rai", "rar", "ras", "rau", "rog", "rol", "ros", "rus", "sac", "sale",
    "sar", "sat", "sau", "scoala", "scris", "sea", "sens", "ser", "set", "sir",
    "soc", "sol", "son", "sor", "sot", "sta", "stat", "sub", "sud", "sum", "sun",
    "sunt", "sus", "tai", "tare", "tata", "tau", "ter", "tip", "tot", "trei",
    "tu", "una", "unde", "uni", "unu", "usa", "val", "var", "vas", "vezi", "via",
    "vin", "vis", "voi", "vor", "vrea", "zeu", "zi", "zice", "zile",
    # Englezești comune care pot coliziona cu lemme rare din ro_RO.dic
    "all", "and", "any", "are", "back", "been", "best", "body", "book", "both",
    "but", "call", "can", "case", "city", "code", "come", "copy", "data", "date",
    "days", "does", "done", "down", "each", "edit", "else", "even", "file", "find",
    "first", "for", "form", "from", "full", "good", "have", "head", "help", "here",
    "high", "home", "info", "into", "item", "just", "keep", "kind", "know", "last",
    "left", "less", "like", "line", "link", "list", "load", "long", "look", "made",
    "mail", "main", "make", "many", "menu", "mode", "more", "most", "move", "much",
    "must", "name", "need", "next", "none", "note", "null", "only", "open", "order",
    "other", "over", "page", "part", "pass", "past", "path", "plan", "play", "plus",
    "port", "post", "read", "real", "rest", "rich", "root", "rule", "runs", "safe",
    "said", "same", "save", "scan", "see", "self", "send", "sent", "sets", "show",
    "side", "sign", "site", "size", "some", "soon", "sort", "span", "spec", "step",
    "stop", "such", "sure", "sync", "tabs", "take", "talk", "task", "team", "tell",
    "term", "test", "text", "than", "that", "them", "then", "they", "this", "time",
    "told", "tool", "true", "turn", "type", "unit", "upon", "used", "user", "uses",
    "very", "view", "void", "wait", "want", "warn", "ways", "week", "well", "went",
    "were", "what", "when", "will", "with", "word", "work", "wrap", "year", "your",
    "zero",
}

# Dicționar curat de forme frecvente (inclusiv forme flexionare pe care .dic le stochează
# doar ca temă + flag-uri Hunspell) — întotdeauna neambiguu în context românesc.
_CURATED_ROMANIAN_MAP: dict[str, str] = {
    # Țară / geografie / uzuale
    "romania": "românia",
    "romaniei": "româniei",
    "romana": "română",
    "romane": "române",
    "romanesti": "românești",
    "romanesc": "românesc",
    "romaneasca": "românească",
    "romani": "români",
    "romanilor": "românilor",
    "bucuresti": "bucurești",
    "bucurestiul": "bucureștiul",
    "bucurestiului": "bucureștiului",
    "timisoara": "timișoara",
    "timisoarei": "timișoarei",
    "brasov": "brașov",
    "brasovului": "brașovului",
    "constanta": "constanța",
    "constantei": "constanței",
    "iasi": "iași",
    "ploiesti": "ploiești",
    "pitesti": "pitești",
    "galati": "galați",
    "bistrita": "bistrița",
    "targoviste": "târgoviște",
    "targu": "târgu",
    "focsani": "focșani",
    "botosani": "botoșani",
    "calarasi": "călărași",
    "slobozia": "slobozia",
    "ramnicu": "râmnicu",
    "valcea": "vâlcea",
    "dambovita": "dâmbovița",
    "maramures": "maramureș",
    "salaj": "sălaj",
    "mures": "mureș",
    "caras": "caraș",
    "mehedinti": "mehedinți",
    "ialomita": "ialomița",
    "bacau": "bacău",
    "buzau": "buzău",
    "braila": "brăila",
    "tara": "țară",
    "tarii": "țării",
    "tari": "țări",
    "tarile": "țările",
    "tarilor": "țărilor",
    # Saluturi, timp, conectori
    "buna": "bună",
    "astazi": "astăzi",
    "maine": "mâine",
    "saptamana": "săptămână",
    "saptamani": "săptămâni",
    "saptamanii": "săptămânii",
    "fara": "fără",
    "catre": "către",
    "dupa": "după",
    "pana": "până",
    "pina": "până",
    "langa": "lângă",
    "insa": "însă",
    "intre": "între",
    "inca": "încă",
    "incat": "încât",
    "intrucat": "întrucât",
    "impreuna": "împreună",
    "impotriva": "împotriva",
    "intotdeauna": "întotdeauna",
    "niciodata": "niciodată",
    "totodata": "totodată",
    "deodata": "deodată",
    "desi": "deși",
    "cand": "când",
    "oricand": "oricând",
    "nicicand": "nicicând",
    "cati": "câți",
    "cate": "câte",
    "cateva": "câteva",
    "cativa": "câțiva",
    "atat": "atât",
    "atata": "atâta",
    "atatea": "atâtea",
    "atatia": "atâția",
    "acelasi": "același",
    "aceeasi": "aceeași",
    "aceiasi": "aceiași",
    "aceleasi": "aceleași",
    "insusi": "însuși",
    "insasi": "însăși",
    "insisi": "înșiși",
    "inainte": "înainte",
    "inapoi": "înapoi",
    "inauntru": "înăuntru",
    "incepand": "începând",
    "inceput": "început",
    "inceputul": "începutul",
    "intreg": "întreg",
    "intregul": "întregul",
    "intreaga": "întreaga",
    "intregii": "întregii",
    "intr-o": "într-o",
    "intr-un": "într-un",
    "dintr-o": "dintr-o",
    "dintr-un": "dintr-un",
    "printr-o": "printr-o",
    "printr-un": "printr-un",
    "isi": "își",
    "iti": "îți",
    "imi": "îmi",
    "si-a": "și-a",
    "si-au": "și-au",
    "sa-si": "să-și",
    "sa-l": "să-l",
    "sa-i": "să-i",
    "sa-mi": "să-mi",
    "sa-ti": "să-ți",
    "s-au": "s-au",
    # Știință, educație, societate
    "stiinta": "știință",
    "stiintei": "științei",
    "stiinte": "științe",
    "stiintific": "științific",
    "stiintifica": "științifică",
    "stiintifice": "științifice",
    "invatamant": "învățământ",
    "invatamantul": "învățământul",
    "invatamantului": "învățământului",
    "invatare": "învățare",
    "educatie": "educație",
    "educatiei": "educației",
    "sanatate": "sănătate",
    "sanatatii": "sănătății",
    "scoli": "școli",
    "scolii": "școlii",
    "gradinita": "grădiniță",
    "universitatii": "universității",
    "cercetari": "cercetări",
    "cercetarile": "cercetările",
    "viata": "viață",
    "piata": "piață",
    "vacanta": "vacanță",
    "siguranta": "siguranță",
    "speranta": "speranță",
    "importanta": "importanță",
    "distanta": "distanță",
    "substanta": "substanță",
    # Juridic, administrativ, fiscal (foarte frecvent în OCR documente)
    "hotarare": "hotărâre",
    "hotararea": "hotărârea",
    "hotararii": "hotărârii",
    "hotarari": "hotărâri",
    "hotararile": "hotărârile",
    "sedinta": "ședință",
    "sedintei": "ședinței",
    "sedinte": "ședințe",
    "instanta": "instanță",
    "instantei": "instanței",
    "instante": "instanțe",
    "instantele": "instanțele",
    "sentinta": "sentință",
    "sentintei": "sentinței",
    "dispozitii": "dispoziții",
    "dispozitiile": "dispozițiile",
    "dispozitiilor": "dispozițiilor",
    "conditii": "condiții",
    "conditiile": "condițiile",
    "conditiilor": "condițiilor",
    "obligatii": "obligații",
    "obligatiile": "obligațiile",
    "obligatiilor": "obligațiilor",
    "obligatie": "obligație",
    "obligatia": "obligația",
    "relatii": "relații",
    "relatiile": "relațiile",
    "informatii": "informații",
    "informatiile": "informațiile",
    "informatiilor": "informațiilor",
    "situatii": "situații",
    "situatiile": "situațiile",
    "situatie": "situație",
    "situatia": "situația",
    "institutii": "instituții",
    "institutiile": "instituțiile",
    "institutiilor": "instituțiilor",
    "institutie": "instituție",
    "institutia": "instituția",
    "autoritati": "autorități",
    "autoritatile": "autoritățile",
    "autoritatilor": "autorităților",
    "autoritate": "autoritate",
    "societati": "societăți",
    "societatile": "societățile",
    "societatilor": "societăților",
    "societatii": "societății",
    "activitati": "activități",
    "activitatile": "activitățile",
    "activitatii": "activității",
    "unitati": "unități",
    "unitatile": "unitățile",
    "unitatii": "unității",
    "localitati": "localități",
    "localitatile": "localitățile",
    "localitatii": "localității",
    "proprietatii": "proprietății",
    "calitatii": "calității",
    "cantitatii": "cantității",
    "identitatii": "identității",
    "cetatean": "cetățean",
    "cetateanul": "cetățeanul",
    "cetateni": "cetățeni",
    "cetatenii": "cetățenii",
    "cetatenilor": "cetățenilor",
    "cetatenie": "cetățenie",
    "nationalitate": "naționalitate",
    "national": "național",
    "nationala": "națională",
    "nationale": "naționale",
    "international": "internațional",
    "internationala": "internațională",
    "internationale": "internaționale",
    "administratie": "administrație",
    "administratiei": "administrației",
    "legislatie": "legislație",
    "legislatiei": "legislației",
    "constitutie": "constituție",
    "constitutia": "constituția",
    "constitutiei": "constituției",
    "presedinte": "președinte",
    "presedintele": "președintele",
    "presedintelui": "președintelui",
    "judecatorie": "judecătorie",
    "judecatoria": "judecătoria",
    "judecatoriei": "judecătoriei",
    "judecator": "judecător",
    "judecatorul": "judecătorul",
    "judecatori": "judecători",
    "primarie": "primărie",
    "primaria": "primăria",
    "primariei": "primăriei",
    "judet": "județ",
    "judetul": "județul",
    "judetului": "județului",
    "judete": "județe",
    "judetean": "județean",
    "judeteana": "județeană",
    "oras": "oraș",
    "orasul": "orașul",
    "orasului": "orașului",
    "orase": "orașe",
    "numar": "număr",
    "numarul": "numărul",
    "numarului": "numărului",
    "resedinta": "reședință",
    "nastere": "naștere",
    "casatorie": "căsătorie",
    "actiune": "acțiune",
    "actiuni": "acțiuni",
    "actiunile": "acțiunile",
    "actiunea": "acțiunea",
    "functie": "funcție",
    "functii": "funcții",
    "functia": "funcția",
    "functionar": "funcționar",
    "functionari": "funcționari",
    "sectie": "secție",
    "sectia": "secția",
    "sectiei": "secției",
    "directie": "direcție",
    "directia": "direcția",
    "directiei": "direcției",
    "asociatie": "asociație",
    "asociatia": "asociația",
    "asociatiei": "asociației",
    "fundatie": "fundație",
    "fundatia": "fundația",
    "organizatie": "organizație",
    "organizatia": "organizația",
    "operatiune": "operațiune",
    "operatiuni": "operațiuni",
    "tranzactie": "tranzacție",
    "tranzactii": "tranzacții",
    "corespondenta": "corespondență",
    "evidenta": "evidență",
    "prezenta": "prezență",
    "absenta": "absență",
    "existenta": "existență",
    "rezistenta": "rezistență",
    "competenta": "competență",
    "experienta": "experiență",
    "referinta": "referință",
    "diferenta": "diferență",
    "conferinta": "conferință",
    "preferinta": "preferință",
    "audienta": "audiență",
    "licenta": "licență",
    "creanta": "creanță",
    "creante": "creanțe",
    "finante": "finanțe",
    "finantare": "finanțare",
    "cerinta": "cerință",
    "cerinte": "cerințe",
    "cerintele": "cerințele",
    "garantie": "garanție",
    "garantii": "garanții",
    "garantia": "garanția",
    "plata": "plată",
    "plati": "plăți",
    "platile": "plățile",
    "platii": "plății",
    "chitanta": "chitanță",
    "factura": "factură",
    "scadenta": "scadență",
    "dobanda": "dobândă",
    "penalitati": "penalități",
    "raspundere": "răspundere",
    "raspunderea": "răspunderea",
    "raspuns": "răspuns",
    "raspunsul": "răspunsul",
    "masura": "măsură",
    "masuri": "măsuri",
    "masurile": "măsurile",
    "lucrari": "lucrări",
    "lucrarile": "lucrările",
    "cumparator": "cumpărător",
    "cumparatorul": "cumpărătorul",
    "vanzator": "vânzător",
    "vanzatorul": "vânzătorul",
    "imprumut": "împrumut",
    "imprumutul": "împrumutul",
    "imprumutat": "împrumutat",
    "inchiriere": "închiriere",
    "inchiriat": "închiriat",
    "incheiat": "încheiat",
    "incheiata": "încheiată",
    "incheiate": "încheiate",
    "incheiere": "încheiere",
    "incheierea": "încheierea",
    "inregistrat": "înregistrat",
    "inregistrata": "înregistrată",
    "inregistrate": "înregistrate",
    "inregistrare": "înregistrare",
    "inregistrarea": "înregistrarea",
    "inregistrarii": "înregistrării",
    "instiintare": "înștiințare",
    "intocmit": "întocmit",
    "intocmita": "întocmită",
    "intocmire": "întocmire",
    "inaintat": "înaintat",
    "inaintare": "înaintare",
    "incetat": "încetat",
    "incetare": "încetare",
    "incetarea": "încetarea",
    "incalcare": "încălcare",
    "incalcarea": "încălcarea",
    "incasare": "încasare",
    "incasarea": "încasarea",
    "indeplinit": "îndeplinit",
    "indeplinire": "îndeplinire",
    "indeplinirea": "îndeplinirea",
    "intarziere": "întârziere",
    "intarzieri": "întârzieri",
    "intelegere": "înțelegere",
    "intelegeri": "înțelegeri",
    "intrebare": "întrebare",
    "intrebari": "întrebări",
    "modificari": "modificări",
    "modificarile": "modificările",
    "completari": "completări",
    "completarile": "completările",
    "aprobarii": "aprobării",
    "verificari": "verificări",
    "verificarile": "verificările",
    "solicitari": "solicitări",
    "solicitarile": "solicitările",
    "parti": "părți",
    "partile": "părțile",
    "partilor": "părților",
    "mentioneaza": "menționează",
    "mentionat": "menționat",
    "mentionata": "menționată",
    "mentionate": "menționate",
    "mentionati": "menționați",
    "mentionam": "menționăm",
    "rugam": "rugăm",
    "multumim": "mulțumim",
    "solicitam": "solicităm",
    "confirmam": "confirmăm",
    "anexam": "anexăm",
    "atasam": "atașăm",
    "declaram": "declarăm",
    "transmite": "transmite",
    "transmiteti": "transmiteți",
    "faceti": "faceți",
    "puteti": "puteți",
    "sunteti": "sunteți",
    "aveti": "aveți",
    "veti": "veți",
    "esti": "ești",
    "facut": "făcut",
    "facuta": "făcută",
    "facute": "făcute",
    "facuti": "făcuți",
    "vazut": "văzut",
    "avand": "având",
    "putand": "putând",
    "stiind": "știind",
    "ramane": "rămâne",
    "raman": "rămân",
    "ramas": "rămas",
    "ramasa": "rămasă",
    "stiu": "știu",
    "stie": "știe",
    "stim": "știm",
    "stiti": "știți",
}

_URL_OR_EMAIL_RE = re.compile(
    r"(?:https?://\S+|www\.\S+|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})",
    re.IGNORECASE,
)

# Cuvinte românești cu cratimă de tipul intr-o / si-a / sa-si sau simple litere
_WORD_RE = re.compile(r"\b[A-Za-zĂÂÎȘȚăâîșț]+(?:-[A-Za-zĂÂÎȘȚăâîșț]+)?\b")

# Verbe/pronume frecvente care preced `să` (subjunctiv românesc)
_PRE_SA_TRIGGERS = {
    "ca", "pentru", "fără", "fara", "încât", "incat", "dacă", "daca", "trebuie",
    "trebuia", "poate", "pot", "putem", "puteți", "puteti", "vrea", "vreau", "vrem",
    "vor", "dorește", "doreste", "doresc", "dorim", "urmează", "urmeaza", "rog",
    "rugăm", "rugam", "solicităm", "solicitam", "cerem", "încearcă", "incearca",
    "încercăm", "incercam", "are", "aveți", "aveti", "am", "ai", "au", "avem",
    "este", "e", "era", "fie", "sunt", "ar", "aș", "as", "ați", "ati", "nu",
    "fără", "înainte", "inainte", "decât", "decat", "până", "pana", "faptul",
    "obligația", "obligatia", "dreptul", "scopul", "vederea", "măsură", "masura",
    "condiția", "conditia", "recomandăm", "recomandam", "propunem", "dispunem",
}

# Cuvinte care preced/urmează „vă” în formule politicoase
_VA_NEXT_WORDS = {
    "rog", "rugăm", "rugam", "mulțumim", "multumim", "transmitem", "informăm",
    "informam", "comunicăm", "comunicam", "aducem", "dorim", "stăm", "stam",
    "asigurăm", "asiguram", "solicităm", "solicitam", "confirmăm", "confirmam",
    "prezentăm", "prezentam", "anexăm", "anexam", "atașăm", "atasam", "invităm",
    "invitam", "răspundem", "raspundem", "oferim", "trimitem",
}

# Stopwords strict englezești (ajută să nu transformăm `in` din fraze englezești)
_ENGLISH_MARKERS = {
    "the", "and", "that", "this", "with", "from", "have", "were", "been",
    "which", "their", "there", "about", "would", "could", "should", "these",
    "those", "where", "while", "being", "through", "between", "without",
    "english", "sentence", "document", "please", "thank", "regards", "hello",
}

_ROMANIAN_MARKERS = {
    "este", "sunt", "pentru", "care", "după", "dupa", "fără", "fara", "către",
    "catre", "până", "pana", "între", "intre", "însă", "insa", "românia",
    "romania", "bucurești", "bucuresti", "bună", "buna", "ziua", "domnul",
    "doamna", "articolul", "legea", "hotărâre", "hotarare", "instanță",
    "instanta", "contract", "cerere", "dosar", "județul", "judetul", "mun",
    "strada", "numărul", "numarul", "data", "că", "și", "în", "să", "vă",
    "la", "cu", "din", "prin", "despre", "acest", "această", "aceasta",
    "aceste", "acești", "acesti", "doar", "foarte", "mai", "dar", "sau",
    "ori", "nici", "dacă", "daca", "când", "cand", "unde", "cum", "ce",
}


def normalize_cedillas(text: str) -> str:
    """Convertește cedilele turcești/vechi (`ş, ţ, Ş, Ţ`) în virgule corecte (`ș, ț, Ș, Ț`)."""
    if not text:
        return ""
    return text.translate(_CEDILLA_MAP)


def _fold_ascii(word: str) -> str:
    return word.translate(_FOLD_MAP).lower()


def _has_ro_diacritic(word: str) -> bool:
    return any(ch in _RO_DIACRITICS_SET for ch in word)


def _apply_case(source: str, target: str) -> str:
    if not source or not target:
        return target
    if source.isupper() and len(source) > 1:
        return target.upper()
    if source[0].isupper() and source[1:].islower():
        return target[0].upper() + target[1:]
    if source[0].isupper():
        # Păstrează capitalizarea literă cu literă când lungimile coincid
        if len(source) == len(target):
            return "".join(t.upper() if s.isupper() else t.lower() for s, t in zip(source, target))
        return target[0].upper() + target[1:]
    return target.lower()


@lru_cache(maxsize=1)
def _load_unambiguous_lexicon() -> dict[str, str]:
    """Construiește harta {ascii_lower: diacritic_lower} neambiguă din `ro_RO.dic` + lista curată."""
    dic_path = Path(__file__).resolve().parent / "dictionaries" / "ro_RO.dic"
    candidates: dict[str, set[str]] = {}
    plain_valid: set[str] = set()

    if dic_path.is_file():
        try:
            with dic_path.open("r", encoding="utf-8", errors="ignore") as f:
                first = True
                for raw in f:
                    if first:
                        first = False
                        continue
                    word = raw.strip()
                    if not word:
                        continue
                    if "/" in word:
                        word = word.split("/", 1)[0]
                    if not word or any(ch.isdigit() for ch in word) or " " in word:
                        continue
                    word = normalize_cedillas(word)
                    low = word.lower()
                    folded = _fold_ascii(low)
                    if len(folded) < 3 or folded in _NEVER_AUTO_REPLACE:
                        continue
                    if _has_ro_diacritic(low):
                        candidates.setdefault(folded, set()).add(low)
                    else:
                        plain_valid.add(folded)
        except OSError:
            pass

    lexicon: dict[str, str] = {}
    for folded, forms in candidates.items():
        if len(forms) == 1 and folded not in plain_valid:
            lexicon[folded] = next(iter(forms))

    # Lista curată suprascrie / completează cu forme flexionare frecvente
    for k, v in _CURATED_ROMANIAN_MAP.items():
        if _has_ro_diacritic(v):
            lexicon[k.lower()] = v.lower()
    return lexicon


def _looks_romanian_segment(tokens: list[str]) -> bool:
    """Heuristică rapidă: distinge textul românesc de paragrafele pur englezești."""
    ro_hits = 0
    en_hits = 0
    for tok in tokens:
        low = tok.lower()
        if _has_ro_diacritic(low) or low in _ROMANIAN_MARKERS or low in _CURATED_ROMANIAN_MAP:
            ro_hits += 1
        elif low in _ENGLISH_MARKERS:
            en_hits += 1
    if ro_hits == 0 and en_hits >= 2:
        return False
    return ro_hits >= en_hits


def _restore_segment_builtin(segment: str) -> str:
    if not segment:
        return segment
    lexicon = _load_unambiguous_lexicon()

    matches = list(_WORD_RE.finditer(segment))
    if not matches:
        return segment

    words = [m.group(0) for m in matches]
    is_ro = _looks_romanian_segment(words)
    if not is_ro:
        return segment

    out_parts: list[str] = []
    last_end = 0

    for idx, m in enumerate(matches):
        out_parts.append(segment[last_end : m.start()])
        w = m.group(0)
        low = w.lower()
        replaced = w

        # Nu atingem acronime scurte ALL-CAPS (SRL, CNP, PDF, OCR, ANAF, TVA)
        if w.isupper() and len(w) <= 4 and not _has_ro_diacritic(w):
            replaced = w
        elif _has_ro_diacritic(w):
            replaced = w
        elif low == "si":
            # În text românesc, `si` ca token independent este aproape întotdeauna `și`
            replaced = _apply_case(w, "și")
        elif low == "in":
            next_low = words[idx + 1].lower() if idx + 1 < len(words) else ""
            if next_low not in _ENGLISH_MARKERS:
                replaced = _apply_case(w, "în")
        elif low == "sa":
            prev_low = words[idx - 1].lower() if idx > 0 else ""
            prev_folded = _fold_ascii(prev_low)
            if prev_low in _PRE_SA_TRIGGERS or prev_folded in _PRE_SA_TRIGGERS:
                replaced = _apply_case(w, "să")
        elif low == "va":
            next_low = words[idx + 1].lower() if idx + 1 < len(words) else ""
            next_folded = _fold_ascii(next_low)
            if next_low in _VA_NEXT_WORDS or next_folded in _VA_NEXT_WORDS:
                replaced = _apply_case(w, "vă")
        else:
            cand = lexicon.get(low)
            if cand:
                replaced = _apply_case(w, cand)

        out_parts.append(replaced)
        last_end = m.end()

    out_parts.append(segment[last_end:])
    return "".join(out_parts)


def _try_neural_ro_diacritics(text: str) -> str | None:
    if os.environ.get("BATCHOCR_DIACRITICS_BUILTIN", "").strip() == "1":
        return None
    try:
        import ro_diacritics  # type: ignore[import-not-found]
    except ImportError:
        return None
    try:
        fn = getattr(ro_diacritics, "restore_diacritics", None)
        if callable(fn):
            res = fn(text)
            if isinstance(res, str) and res:
                normalized = normalize_cedillas(res)
                if normalized.translate(_FOLD_MAP) == text.translate(_FOLD_MAP):
                    return normalized
    except Exception:
        return None
    return None


def restore_romanian_diacritics(text: str) -> str:
    """Restaurează diacriticele românești în `text`, protejând URL-uri, email-uri și tabele."""
    if not text or not isinstance(text, str):
        return "" if text is None else str(text)

    def restore_segment(segment: str) -> str:
        cleaned = normalize_cedillas(segment)
        neural = _try_neural_ro_diacritics(cleaned)
        return neural if neural is not None else _restore_segment_builtin(cleaned)

    # Procesăm pe bucăți separate de URL-uri și adrese email ca să nu le alterăm niciodată
    out: list[str] = []
    pos = 0
    for m in _URL_OR_EMAIL_RE.finditer(text):
        if m.start() > pos:
            out.append(restore_segment(text[pos : m.start()]))
        out.append(m.group(0))
        pos = m.end()
    if pos < len(text):
        out.append(restore_segment(text[pos:]))
    return "".join(out)
