# BatchOCR

BatchOCR transformă în masă PDF-uri scanate și imagini în text editabil, pe Windows și macOS. Recunoașterea textului rulează pe calculatorul utilizatorului.

*Batch OCR for scanned PDFs and images on Windows and macOS. Recognition runs locally. The interface is in Romanian.*

## Instalare pe Windows

Instalatorul se descarcă din [Releases](https://github.com/sorinhostiuc/batchocr/releases). Este nevoie de Windows 10 sau 11 pe 64 de biți și de drepturi de administrator.

În timpul instalării se descarcă de pe internet Tesseract și modelele de limbă bifate. La prima folosire, RapidOCR și Docling își descarcă propriile modele. Instalatorul nu este semnat digital, așa că Windows poate afișa un avertisment SmartScreen.

## Motoare OCR

| Motor | Tehnologie | Potrivit pentru |
|---|---|---|
| OS Native | Windows OCR sau Apple Vision | pagini obișnuite, fără descărcări |
| Tesseract | Tesseract 5, cu model pentru română | cărți și scanări curate |
| RapidOCR | PP-OCRv5 Latin, prin ONNX Runtime | scanări slabe sau înclinate |
| Docling | analiza paginii și a tabelelor | rapoarte cu tabele și mai multe coloane |

## Ce face

- exportă TXT, DOCX, HTML, Markdown, JSON și PDF căutabil;
- compară motoarele pe aceeași pagină, cu timpul și scorul de încredere al fiecăruia;
- îndreaptă și curăță paginile scanate înainte de recunoaștere;
- corectează ortografia și reface diacriticele românești, fără internet;
- anonimizează textul și acoperă datele personale în PDF;
- urmărește foldere și prelucrează automat fișierele noi.

Anonimizarea automată poate rata date personale. Rezultatul trebuie citit de o persoană înainte de publicare.

## Construire din sursă

- [Windows](BatchOCR_win/README.md);
- [macOS](BatchOCR_mac/README_MAC.md).

Codul comun și testele sunt în `common/`. Testele Python cer dependențele platformei:

```
python -m pip install -r requirements-dev.txt -r BatchOCR_win/requirements.txt
python -m pytest common/tests
```

Testele interfeței se rulează din `common/frontend`, cu `npm ci` și `npm test`.

## Autor și licență

Copyright (C) 2026 Sorin Hostiuc.

BatchOCR este distribuit sub [GNU AGPL v3](LICENSE). Componentele preluate își păstrează licențele, enumerate în [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
