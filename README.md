# Dataset Konsep C — Generator Formula Spreadsheet dari Deskripsi Bahasa Indonesia

Tugas: model menerima deskripsi tugas + layout tabel dalam Bahasa Indonesia,
menghasilkan SATU formula spreadsheet (gaya Google Sheets).

## File

| File | Isi |
|---|---|
| `train.csv` | 3.000 baris, kolom `instruction,response` — siap upload ke Adaption (`processing_mode="raw"`, mapping prompt=instruction, completion=response) |
| `train.jsonl` | 3.000 baris + metadata (`category`, `grid`, `expected`) |
| `eval.jsonl` | 209 kasus held-out (seed berbeda, instruksi tidak overlap dengan train) + `grid` + `expected` |
| `generate_dataset.py` | Generator template + evaluator formula + validasi |
| `evaluate.py` | Harness execution accuracy: `python3 evaluate.py predictions.jsonl` |
| `stats.json` | Statistik generasi |

## Cara dataset dibuat

- **Template programatik, bukan tulisan model.** 16 keluarga formula (SUM, AVERAGE,
  COUNT/COUNTA, MIN/MAX, IF ambang batas, IF teks, COUNTIF, SUMIF/AVERAGEIF,
  VLOOKUP, XLOOKUP, ROUND(AVERAGE), aritmetika per baris, IF+AND/OR,
  SUMIFS/COUNTIFS, fungsi teks, laba & margin) dengan kosakata Indonesia
  acak (produk, nama orang, kota, mata pelajaran), kolom/baris acak, dan
  3–5 varian frasa per keluarga.
- **Ground truth 100% benar.** Setiap baris digenerate bersama grid datanya;
  nilai yang diharapkan dihitung langsung dari parameter template, lalu
  formula dievaluasi pada grid oleh evaluator independen
  (`generate_dataset.py:evaluate_formula`) dan HARUS sama persis — baris
  yang gagal validasi dibuang. Hasil generasi: **0 gagal validasi** dari
  3.000 train + 209 eval.
- **Konvensi formula:** gaya Google Sheets — pemisah argumen koma, desimal
  titik. Instruksi selalu meminta "hanya formula (diawali =)".

## Cakupan fungsi formula

SUM, AVERAGE, COUNT, COUNTA, MIN, MAX, IF, AND, OR, NOT, COUNTIF, SUMIF,
AVERAGEIF, COUNTIFS, SUMIFS, VLOOKUP, XLOOKUP, ROUND, ABS, LEFT, RIGHT,
LEN, UPPER, LOWER, TRIM, CONCAT, operator `&`, `+ - * / ^`, perbandingan
`= <> < <= > >=`. Evaluator di `generate_dataset.py` mendukung semua ini.

## Metrik evaluasi

**Execution accuracy**: jalankan formula prediksi pada `grid` kasus eval,
bandingkan hasilnya dengan `expected` (toleransi numerik 1e-6, string
case-insensitive). Harness: `python3 evaluate.py predictions.jsonl`.
Prediksi gold (formula benar) mendapat 209/209 = 100%; baseline kosong 0%.

## Reproduksi

```bash
python3 generate_dataset.py   # regenerasi train.csv/train.jsonl/eval.jsonl
```

Seed train 20261203, seed eval 777. Regenerasi deterministik.

## Catatan lisensi

Data sintetis 100% hasil template buatan sendiri (nama produk/orang/kota
generik Bahasa Indonesia). Bebas dipakai untuk hackathon ini.
