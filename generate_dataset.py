#!/usr/bin/env python3
"""Konsep C — generator dataset template: deskripsi Bahasa Indonesia -> formula spreadsheet.

Ground truth 100% benar karena formula digenerate dari template bersama grid
datanya, lalu SETIAP baris divalidasi dengan evaluator formula independen
(formula dievaluasi pada grid dan hasilnya harus sama dengan nilai yang
dihitung langsung dari parameter template).

Konvensi: gaya Google Sheets — pemisah argumen koma, desimal titik.
Semua nilai uang dalam Rupiah (integer), skor 0-100.

Output:
  train.csv    — kolom instruction,response (untuk upload Adaption, raw mode)
  train.jsonl  — instruction, formula, category, grid, expected (metadata)
  eval.jsonl   — ~200 kasus held-out dengan grid + expected (execution accuracy)
  stats.json   — ringkasan
"""
import csv
import json
import math
import random
import re
import sys

# ---------------------------------------------------------------------------
# Evaluator formula spreadsheet (subset): dipakai untuk VALIDASI ground truth
# dan untuk mengukur execution accuracy pada eval set.
# ---------------------------------------------------------------------------

TOKEN_RE = re.compile(r"""
    \s*(?:
    (?P<number>\d+(?:\.\d+)?)
    | (?P<string>"(?:[^"]|"")*")
    | (?P<range>[A-Za-z]+\d+:[A-Za-z]+\d+)
    | (?P<cell>[A-Za-z]+\d+)
    | (?P<name>[A-Za-z_][A-Za-z0-9_\.]*)
    | (?P<op><>|<=|>=|[+\-*/^&=(),:;<>%])
    )
""", re.VERBOSE)


def tokenize(text):
    toks, i, n = [], 0, len(text)
    while i < n:
        if text[i].isspace():
            i += 1
            continue
        m = TOKEN_RE.match(text, i)
        if not m or m.end() == i:
            raise ValueError(f"token tidak dikenal pada {i}: {text[i:i+10]!r}")
        i = m.end()
        kind = m.lastgroup
        val = m.group(kind)
        toks.append((kind, val))
    toks.append(("eof", ""))
    return toks


def col_to_num(col):
    n = 0
    for ch in col.upper():
        n = n * 26 + (ord(ch) - 64)
    return n


def num_to_col(n):
    s = ""
    while n > 0:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def parse_cell(ref):
    m = re.match(r"([A-Za-z]+)(\d+)$", ref)
    return col_to_num(m.group(1)), int(m.group(2))


def expand_range(r1, r2, grid):
    c1, row1 = parse_cell(r1)
    c2, row2 = parse_cell(r2)
    vals = []
    for r in range(min(row1, row2), max(row1, row2) + 1):
        for c in range(min(c1, c2), max(c1, c2) + 1):
            vals.append(grid.get(f"{num_to_col(c)}{r}"))
    return vals


def range_rows(r1, r2, grid):
    c1, row1 = parse_cell(r1)
    c2, row2 = parse_cell(r2)
    rows = []
    for r in range(min(row1, row2), max(row1, row2) + 1):
        rows.append([grid.get(f"{num_to_col(c)}{r}")
                     for c in range(min(c1, c2), max(c1, c2) + 1)])
    return rows


class Parser:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    def peek(self):
        return self.toks[self.i]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def expect(self, kind, val=None):
        t = self.next()
        if t[0] != kind or (val is not None and t[1] != val):
            raise ValueError(f"harapkan {kind} {val}, dapat {t}")
        return t

    def parse(self):
        node = self.expr()
        if self.peek()[0] != "eof":
            raise ValueError(f"sisa token: {self.peek()}")
        return node

    def expr(self):
        return self.concat()

    def concat(self):
        node = self.comparison()
        while self.peek() == ("op", "&"):
            self.next()
            node = ("concat", node, self.comparison())
        return node

    def comparison(self):
        node = self.additive()
        if self.peek()[0] == "op" and self.peek()[1] in ("=", "<>", "<", "<=", ">", ">="):
            op = self.next()[1]
            node = ("cmp", op, node, self.additive())
        return node

    def additive(self):
        node = self.multiplicative()
        while self.peek()[0] == "op" and self.peek()[1] in ("+", "-"):
            op = self.next()[1]
            node = ("bin", op, node, self.multiplicative())
        return node

    def multiplicative(self):
        node = self.unary()
        while self.peek()[0] == "op" and self.peek()[1] in ("*", "/"):
            op = self.next()[1]
            node = ("bin", op, node, self.unary())
        return node

    def unary(self):
        if self.peek() == ("op", "-"):
            self.next()
            return ("neg", self.unary())
        return self.power()

    def power(self):
        node = self.primary()
        if self.peek() == ("op", "^"):
            self.next()
            node = ("bin", "^", node, self.unary())
        return node

    def primary(self):
        kind, val = self.next()
        if kind == "number":
            return ("num", float(val) if "." in val else int(val))
        if kind == "string":
            return ("str", val[1:-1].replace('""', '"'))
        if kind == "cell":
            return ("cell", val.upper())
        if kind == "range":
            a, b = val.split(":")
            return ("range", a.upper(), b.upper())
        if kind == "name":
            name = val.upper()
            if name == "TRUE":
                return ("bool", True)
            if name == "FALSE":
                return ("bool", False)
            if self.peek() == ("op", "("):
                self.next()
                args = []
                if self.peek() != ("op", ")"):
                    args.append(self.expr())
                    while self.peek() == ("op", ","):
                        self.next()
                        args.append(self.expr())
                self.expect("op", ")")
                return ("func", name, args)
            raise ValueError(f"nama tidak dikenal: {val}")
        if kind == "op" and val == "(":
            node = self.expr()
            self.expect("op", ")")
            return node
        raise ValueError(f"token tak terduga: {kind} {val}")


def to_num(v):
    if isinstance(v, bool):
        return 1 if v else 0
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str):
        try:
            return float(v) if "." in v else int(v)
        except ValueError:
            raise ValueError(f"bukan angka: {v!r}")
    if v is None:
        return 0
    raise ValueError(f"bukan angka: {v!r}")


def is_num(v):
    if isinstance(v, bool) or v is None:
        return False
    if isinstance(v, (int, float)):
        return True
    if isinstance(v, str):
        try:
            float(v)
            return True
        except ValueError:
            return False
    return False


def truthy(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, str):
        return v.strip().lower() in ("true", "benar", "ya", "1")
    return bool(v)


def flat_numbers(args, grid):
    out = []
    for a in args:
        out.extend(flatten(a, grid))
    return [to_num(v) for v in out if is_num(v)]


def flatten(node, grid):
    if node[0] == "range":
        return expand_range(node[1], node[2], grid)
    v = ev(node, grid)
    if isinstance(v, list):
        return v
    return [v]


def match_criteria(value, criteria):
    """Cocokkan satu nilai terhadap kriteria COUNTIF/SUMIF ('>70', 'Lulus', 70)."""
    if isinstance(criteria, (int, float)) and not isinstance(criteria, bool):
        return is_num(value) and to_num(value) == criteria
    if isinstance(criteria, str):
        m = re.match(r"^(>=|<=|<>|>|<|=)?\s*(.*)$", criteria.strip())
        op, rest = m.group(1) or "=", m.group(2)
        try:
            num = float(rest) if "." in rest else int(rest)
            is_number = True
        except ValueError:
            is_number = False
        if is_number and is_num(value):
            v = to_num(value)
            return {"=": v == num, "<>": v != num, ">": v > num,
                    "<": v < num, ">=": v >= num, "<=": v <= num}[op]
        if op in ("=", "<>"):
            eq = str(value).strip().lower() == rest.strip().lower() if value is not None else False
            return eq if op == "=" else not eq
        return False
    return value == criteria


def ev(node, grid):
    k = node[0]
    if k == "num":
        return node[1]
    if k == "str":
        return node[1]
    if k == "bool":
        return node[1]
    if k == "cell":
        return grid.get(node[1])
    if k == "range":
        return expand_range(node[1], node[2], grid)
    if k == "neg":
        return -to_num(ev(node[1], grid))
    if k == "concat":
        a, b = ev(node[1], grid), ev(node[2], grid)
        sa = "" if a is None else str(int(a) if isinstance(a, float) and a.is_integer() else a)
        sb = "" if b is None else str(int(b) if isinstance(b, float) and b.is_integer() else b)
        return sa + sb
    if k == "bin":
        op, a, b = node[1], ev(node[2], grid), ev(node[3], grid)
        if op == "+":
            return to_num(a) + to_num(b)
        if op == "-":
            return to_num(a) - to_num(b)
        if op == "*":
            return to_num(a) * to_num(b)
        if op == "/":
            return to_num(a) / to_num(b)
        if op == "^":
            return to_num(a) ** to_num(b)
        raise ValueError(f"operator {op}")
    if k == "cmp":
        op, a, b = node[1], ev(node[2], grid), ev(node[3], grid)
        if is_num(a) and is_num(b):
            a, b = to_num(a), to_num(b)
        elif isinstance(a, str) and isinstance(b, str):
            a, b = a.lower(), b.lower()
        else:
            a = "" if a is None else a
            b = "" if b is None else b
        return {"=": a == b, "<>": a != b, ">": a > b,
                "<": a < b, ">=": a >= b, "<=": a <= b}[op]
    if k == "func":
        name, args = node[1], node[2]
        if name == "IF":
            if len(args) not in (2, 3):
                raise ValueError("IF butuh 2-3 argumen")
            return ev(args[1], grid) if truthy(ev(args[0], grid)) else (
                ev(args[2], grid) if len(args) == 3 else False)
        if name == "AND":
            return all(truthy(ev(a, grid)) for a in args)
        if name == "OR":
            return any(truthy(ev(a, grid)) for a in args)
        if name == "NOT":
            return not truthy(ev(args[0], grid))
        if name in ("SUM", "AVERAGE", "COUNT", "COUNTA", "MIN", "MAX"):
            nums = flat_numbers(args, grid)
            if name == "SUM":
                return sum(nums)
            if name == "AVERAGE":
                return sum(nums) / len(nums) if nums else 0
            if name == "COUNT":
                return len(nums)
            if name == "COUNTA":
                vals = []
                for a in args:
                    vals.extend(flatten(a, grid))
                return len([v for v in vals if v is not None and v != ""])
            if name == "MIN":
                return min(nums)
            if name == "MAX":
                return max(nums)
        if name in ("COUNTIF", "SUMIF", "AVERAGEIF"):
            crit_range = flatten(args[0], grid)
            crit = ev(args[1], grid)
            idx = [i for i, v in enumerate(crit_range) if match_criteria(v, crit)]
            if name == "COUNTIF":
                return len(idx)
            sum_range = flatten(args[2], grid) if len(args) > 2 else crit_range
            vals = [to_num(sum_range[i]) for i in idx if is_num(sum_range[i])]
            if name == "SUMIF":
                return sum(vals)
            return sum(vals) / len(vals) if vals else 0
        if name in ("COUNTIFS", "SUMIFS"):
            if name == "SUMIFS":
                sum_range = flatten(args[0], grid)
                pair_args = args[1:]
            else:
                sum_range = None
                pair_args = args
            ranges, crits = [], []
            for i in range(0, len(pair_args), 2):
                ranges.append(flatten(pair_args[i], grid))
                crits.append(ev(pair_args[i + 1], grid))
            idx = [i for i in range(len(ranges[0]))
                   if all(match_criteria(ranges[j][i], crits[j]) for j in range(len(ranges)))]
            if name == "COUNTIFS":
                return len(idx)
            return sum(to_num(sum_range[i]) for i in idx if is_num(sum_range[i]))
        if name == "VLOOKUP":
            key = ev(args[0], grid)
            a, b = args[1][1], args[1][2]
            rows = range_rows(a, b, grid)
            col = to_num(ev(args[2], grid))
            exact = len(args) < 4 or not truthy(ev(args[3], grid))
            for row in rows:
                if row and ((str(row[0]).strip().lower() == str(key).strip().lower())
                            if isinstance(key, str) else (is_num(row[0]) and to_num(row[0]) == to_num(key))):
                    return row[col - 1]
            if not exact:
                best = None
                for row in rows:
                    if row and is_num(row[0]) and is_num(key) and to_num(row[0]) <= to_num(key):
                        best = row
                if best is not None:
                    return best[col - 1]
            return "#N/A"
        if name == "XLOOKUP":
            key = ev(args[0], grid)
            look = flatten(args[1], grid)
            ret = flatten(args[2], grid)
            for i, v in enumerate(look):
                if (str(v).strip().lower() == str(key).strip().lower()) if isinstance(key, str) \
                        else (is_num(v) and to_num(v) == to_num(key)):
                    return ret[i]
            return ev(args[3], grid) if len(args) > 3 else "#N/A"
        if name == "ROUND":
            return round(to_num(ev(args[0], grid)), int(to_num(ev(args[1], grid))))
        if name == "ABS":
            return abs(to_num(ev(args[0], grid)))
        if name == "LEFT":
            return str(ev(args[0], grid) or "")[:int(to_num(ev(args[1], grid)))]
        if name == "RIGHT":
            n = int(to_num(ev(args[1], grid)))
            return str(ev(args[0], grid) or "")[-n:] if n else ""
        if name == "LEN":
            return len(str(ev(args[0], grid) or ""))
        if name == "UPPER":
            return str(ev(args[0], grid) or "").upper()
        if name == "LOWER":
            return str(ev(args[0], grid) or "").lower()
        if name == "TRIM":
            return str(ev(args[0], grid) or "").strip()
        if name == "CONCAT":
            return "".join("" if ev(a, grid) is None else str(ev(a, grid)) for a in args)
        raise ValueError(f"fungsi tidak didukung: {name}")
    raise ValueError(f"node tidak dikenal: {node}")


def evaluate_formula(formula, grid):
    """Kembalikan nilai hasil eksekusi formula pada grid, atau raise."""
    text = formula.strip()
    if text.startswith("="):
        text = text[1:]
    return ev(Parser(tokenize(text)).parse(), grid)


def values_equal(a, b, tol=1e-6):
    if isinstance(a, bool) or isinstance(b, bool):
        return a == b
    if is_num(a) and is_num(b):
        return abs(to_num(a) - to_num(b)) <= tol
    if isinstance(a, str) and isinstance(b, str):
        return a.strip().lower() == b.strip().lower()
    return a == b

# ---------------------------------------------------------------------------
# Generator template
# ---------------------------------------------------------------------------

PRODUK = ["Kopi", "Teh", "Gula", "Beras", "Sabun", "Susu", "Roti", "Telur",
          "Minyak", "Tas", "Sepatu", "Baju", "Celana", "Buku", "Pensil",
          "Pulpen", "Laptop", "Mouse", "Keyboard", "Apel", "Jeruk", "Mangga",
          "Pisang", "Ayam", "Ikan", "Sayur", "Buah", "Air Mineral", "Mie",
          "Kecap", "Saus", "Tepung", "Mentega", "Keju", "Cokelat", "Permen",
          "Kerupuk", "Biskuit", "Jus", "Sampo", "Pasta Gigi", "Tisu",
          "Payung", "Topi", "Jam", "Kacamata", "Bantal", "Selimut", "Handuk"]
NAMA = ["Andi", "Budi", "Siti", "Dewi", "Agus", "Rina", "Joko", "Maya",
        "Putri", "Rudi", "Sari", "Tono", "Dina", "Eko", "Fitri", "Hendra",
        "Lina", "Yoga", "Nina", "Bambang", "Ratna", "Dedi", "Wulan", "Fajar"]
KOTA = ["Jakarta", "Bandung", "Surabaya", "Medan", "Semarang", "Yogyakarta",
        "Makassar", "Palembang", "Bogor", "Depok", "Bekasi", "Malang"]
MAPEL = ["Matematika", "Bahasa Indonesia", "IPA", "IPS", "Bahasa Inggris",
         "Fisika", "Kimia", "Biologi", "Sejarah", "Geografi"]


def rp(n):
    return f"{n:,}".replace(",", ".")


def pick(rng, xs):
    return xs[rng.randrange(len(xs))]


def layout_text(title, cols, r1, r2):
    desc = ", ".join(f"kolom {c} = {h}" for c, h in cols)
    return (f"Tabel '{title}' berisi {desc}. "
            f"Baris 1 adalah judul kolom, data ada di baris {r1} sampai {r2}.")


def instr_suffix():
    return (" Tuliskan hanya formula spreadsheet-nya (diawali tanda =). "
            "Gunakan pemisah koma seperti Google Sheets.")


def grid_with_headers(cols, r1, rows_data):
    grid = {}
    for c, h in cols:
        grid[f"{c}1"] = h
    for i, row in enumerate(rows_data):
        r = r1 + i
        for (c, _h), v in zip(cols, row):
            grid[f"{c}{r}"] = v
    return grid


# --- keluarga 1: SUM range -------------------------------------------------
def fam_sum(rng):
    vc = pick(rng, ["B", "C", "D"])
    lc = chr(ord(vc) - 1)
    r1 = pick(rng, [2, 2, 3])
    n = rng.randint(4, 8)
    r2 = r1 + n - 1
    title = pick(rng, ["Penjualan", "Kas Masuk", "Stok Gudang", "Pengeluaran"])
    val_header = pick(rng, ["Harga", "Jumlah", "Nilai", "Total", "Biaya"])
    vals = [rng.randrange(5, 500) * 1000 for _ in range(n)]
    labels = [pick(rng, PRODUK) for _ in range(n)]
    cols = [(lc, "Nama"), (vc, val_header)]
    grid = grid_with_headers(cols, r1, [[l, v] for l, v in zip(labels, vals)])
    tugas = pick(rng, [
        f"Hitung total {val_header.lower()} dari semua baris",
        f"Berapa jumlah seluruh {val_header.lower()}?",
        f"Jumlahkan semua nilai pada kolom {vc}",
        f"Tentukan total {val_header.lower()} pada tabel ini",
        f"Hitunglah jumlah total {val_header.lower()}",
    ])
    formula = f"=SUM({vc}{r1}:{vc}{r2})"
    return (layout_text(title, cols, r1, r2) + " " + tugas + "." + instr_suffix(),
            formula, grid, sum(vals), "sum_range")


# --- keluarga 2: AVERAGE ---------------------------------------------------
def fam_average(rng):
    vc = pick(rng, ["B", "C"])
    lc = chr(ord(vc) - 1)
    r1 = pick(rng, [2, 2, 3])
    n = rng.randint(4, 8)
    r2 = r1 + n - 1
    title = pick(rng, ["Nilai Siswa", "Penjualan", "Skor Ujian", "Gaji Karyawan"])
    val_header = pick(rng, ["Nilai", "Skor", "Harga", "Gaji"])
    vals = [rng.randint(40, 100) if val_header in ("Nilai", "Skor")
            else rng.randrange(10, 200) * 1000 for _ in range(n)]
    labels = [pick(rng, NAMA) if title in ("Nilai Siswa", "Skor Ujian", "Gaji Karyawan")
              else pick(rng, PRODUK) for _ in range(n)]
    cols = [(lc, "Nama"), (vc, val_header)]
    grid = grid_with_headers(cols, r1, [[l, v] for l, v in zip(labels, vals)])
    tugas = pick(rng, [
        f"Hitung rata-rata {val_header.lower()}",
        f"Berapa nilai rata-rata dari kolom {vc}?",
        f"Tentukan rata-rata {val_header.lower()} semua baris",
        f"Hitunglah rata-rata {val_header.lower()}",
    ])
    formula = f"=AVERAGE({vc}{r1}:{vc}{r2})"
    return (layout_text(title, cols, r1, r2) + " " + tugas + "." + instr_suffix(),
            formula, grid, sum(vals) / len(vals), "average_range")


# --- keluarga 3: COUNT / COUNTA -------------------------------------------
def fam_count(rng):
    vc = pick(rng, ["B", "C"])
    lc = chr(ord(vc) - 1)
    r1 = pick(rng, [2, 2, 3])
    n = rng.randint(4, 8)
    r2 = r1 + n - 1
    numeric = rng.random() < 0.5
    title = pick(rng, ["Daftar Hadir", "Stok Gudang", "Pesanan", "Nilai Siswa"])
    vals = [rng.randint(1, 99) for _ in range(n)] if numeric else \
        [pick(rng, PRODUK) for _ in range(n)]
    val_header = "Jumlah" if numeric else "Nama Barang"
    labels = [pick(rng, NAMA) for _ in range(n)]
    cols = [(lc, "Nama"), (vc, val_header)]
    grid = grid_with_headers(cols, r1, [[l, v] for l, v in zip(labels, vals)])
    if numeric:
        tugas = pick(rng, [
            f"Hitung ada berapa angka pada kolom {vc}",
            f"Berapa banyak sel berisi angka di kolom {vc}?",
            f"Tentukan jumlah data angka pada kolom {vc}",
        ])
        formula = f"=COUNT({vc}{r1}:{vc}{r2})"
        expected = n
    else:
        tugas = pick(rng, [
            f"Hitung ada berapa barang yang terdaftar pada kolom {vc}",
            f"Berapa banyak sel terisi di kolom {vc}?",
            f"Tentukan jumlah entri pada kolom {vc}",
        ])
        formula = f"=COUNTA({vc}{r1}:{vc}{r2})"
        expected = n
    return (layout_text(title, cols, r1, r2) + " " + tugas + "." + instr_suffix(),
            formula, grid, expected, "count")


# --- keluarga 4: MIN / MAX -------------------------------------------------
def fam_minmax(rng):
    vc = pick(rng, ["B", "C"])
    lc = chr(ord(vc) - 1)
    r1 = pick(rng, [2, 2, 3])
    n = rng.randint(4, 8)
    r2 = r1 + n - 1
    fn = pick(rng, ["MIN", "MAX"])
    title = pick(rng, ["Penjualan", "Nilai Siswa", "Suhu Harian", "Stok Gudang"])
    val_header = pick(rng, ["Harga", "Nilai", "Suhu", "Jumlah"])
    vals = [rng.randint(40, 100) for _ in range(n)] if val_header in ("Nilai", "Suhu") \
        else [rng.randrange(5, 300) * 1000 for _ in range(n)]
    labels = [pick(rng, NAMA) if title == "Nilai Siswa" else pick(rng, PRODUK)
              for _ in range(n)]
    cols = [(lc, "Nama"), (vc, val_header)]
    grid = grid_with_headers(cols, r1, [[l, v] for l, v in zip(labels, vals)])
    kata = "terendah" if fn == "MIN" else "tertinggi"
    tugas = pick(rng, [
        f"Cari {val_header.lower()} {kata} pada kolom {vc}",
        f"Berapa {val_header.lower()} {kata}?",
        f"Tentukan nilai {kata} dari kolom {vc}",
    ])
    formula = f"={fn}({vc}{r1}:{vc}{r2})"
    expected = min(vals) if fn == "MIN" else max(vals)
    return (layout_text(title, cols, r1, r2) + " " + tugas + "." + instr_suffix(),
            formula, grid, expected, "min_max")


# --- keluarga 5: IF threshold ----------------------------------------------
def fam_if_threshold(rng):
    vc = pick(rng, ["B", "C"])
    lc = chr(ord(vc) - 1)
    r1 = pick(rng, [2, 2, 3])
    n = rng.randint(4, 7)
    r2 = r1 + n - 1
    row = rng.randint(r1, r2)
    op = pick(rng, [">", ">=", "<", "<="])
    thr = rng.randint(50, 90)
    pair = pick(rng, [("Lulus", "Tidak Lulus"), ("Tuntas", "Belum Tuntas"),
                      ("Lolos", "Tidak Lolos"), ("Baik", "Kurang"),
                      ("Ya", "Tidak"), ("Puas", "Tidak Puas")])
    title = pick(rng, ["Nilai Siswa", "Skor Ujian", "Penilaian Karyawan"])
    val_header = pick(rng, ["Nilai", "Skor"])
    vals = [rng.randint(40, 100) for _ in range(n)]
    labels = [pick(rng, NAMA) for _ in range(n)]
    cols = [(lc, "Nama"), (vc, val_header)]
    grid = grid_with_headers(cols, r1, [[l, v] for l, v in zip(labels, vals)])
    nama = labels[row - r1]
    op_kata = {">": "lebih dari", ">=": "minimal", "<": "kurang dari",
               "<=": "maksimal"}[op]
    tugas = pick(rng, [
        f"Jika nilai {nama} di {vc}{row} {op_kata} {thr}, tampilkan \"{pair[0]}\", jika tidak tampilkan \"{pair[1]}\"",
        f"Buat formula yang menampilkan \"{pair[0]}\" bila {vc}{row} {op_kata} {thr}, dan \"{pair[1]}\" bila tidak",
        f"Tentukan status {nama}: \"{pair[0]}\" jika {vc}{row} {op_kata} {thr}, kalau tidak \"{pair[1]}\"",
    ])
    formula = f"=IF({vc}{row}{op}{thr},\"{pair[0]}\",\"{pair[1]}\")"
    v = vals[row - r1]
    ok = {"=": v == thr, ">": v > thr, ">=": v >= thr, "<": v < thr, "<=": v <= thr}[op]
    return (layout_text(title, cols, r1, r2) + " " + tugas + "." + instr_suffix(),
            formula, grid, pair[0] if ok else pair[1], "if_threshold")


# --- keluarga 6: IF text equal ---------------------------------------------
def fam_if_text(rng):
    vc = pick(rng, ["B", "C"])
    lc = chr(ord(vc) - 1)
    r1 = pick(rng, [2, 2, 3])
    n = rng.randint(4, 7)
    r2 = r1 + n - 1
    row = rng.randint(r1, r2)
    status_vals = pick(rng, [["Lunas", "Belum"], ["Hadir", "Absen"],
                             ["Aktif", "Nonaktif"], ["Ya", "Tidak"]])
    vals = [pick(rng, status_vals) for _ in range(n)]
    target = pick(rng, status_vals)
    out_pair = pick(rng, [("Selesai", "Proses"), ("OK", "Cek Lagi"),
                          ("Valid", "Tidak Valid"), ("Diterima", "Ditolak")])
    title = pick(rng, ["Pembayaran", "Daftar Hadir", "Status Pesanan", "Keanggotaan"])
    labels = [pick(rng, NAMA) for _ in range(n)]
    cols = [(lc, "Nama"), (vc, "Status")]
    grid = grid_with_headers(cols, r1, [[l, v] for l, v in zip(labels, vals)])
    nama = labels[row - r1]
    tugas = pick(rng, [
        f"Jika status {nama} di {vc}{row} adalah \"{target}\", tampilkan \"{out_pair[0]}\", jika tidak \"{out_pair[1]}\"",
        f"Buat formula: bila {vc}{row} berisi \"{target}\" hasilnya \"{out_pair[0]}\", selain itu \"{out_pair[1]}\"",
    ])
    formula = f"=IF({vc}{row}=\"{target}\",\"{out_pair[0]}\",\"{out_pair[1]}\")"
    expected = out_pair[0] if vals[row - r1] == target else out_pair[1]
    return (layout_text(title, cols, r1, r2) + " " + tugas + "." + instr_suffix(),
            formula, grid, expected, "if_text")


# --- keluarga 7: COUNTIF ----------------------------------------------------
def fam_countif(rng):
    vc = pick(rng, ["B", "C"])
    lc = chr(ord(vc) - 1)
    r1 = pick(rng, [2, 2, 3])
    n = rng.randint(5, 8)
    r2 = r1 + n - 1
    mode = pick(rng, ["gt", "lt", "eq_num", "eq_text"])
    title = pick(rng, ["Nilai Siswa", "Penjualan", "Stok Gudang", "Daftar Hadir"])
    if mode in ("gt", "lt", "eq_num"):
        vals = [rng.randint(40, 100) for _ in range(n)]
        val_header = pick(rng, ["Nilai", "Skor", "Jumlah"])
        thr = rng.randint(55, 85)
        op = {"gt": ">", "lt": "<", "eq_num": "="}[mode]
        op_kata = {"gt": "lebih dari", "lt": "kurang dari", "eq_num": "sama dengan"}[mode]
        crit = f"\"{op}{thr}\""
        tugas = pick(rng, [
            f"Hitung ada berapa nilai yang {op_kata} {thr} pada kolom {vc}",
            f"Berapa banyak data di kolom {vc} yang {op_kata} {thr}?",
            f"Tentukan jumlah nilai {op_kata} {thr} pada kolom {vc}",
        ])
        expected = sum(1 for v in vals
                       if {"gt": v > thr, "lt": v < thr, "eq_num": v == thr}[mode])
    else:
        vals = [pick(rng, ["Lunas", "Belum", "Lunas", "Belum", "Proses"]) for _ in range(n)]
        val_header = "Status"
        target = pick(rng, ["Lunas", "Belum"])
        crit = f"\"{target}\""
        tugas = pick(rng, [
            f"Hitung ada berapa baris dengan status \"{target}\" pada kolom {vc}",
            f"Berapa banyak status \"{target}\" di kolom {vc}?",
        ])
        expected = sum(1 for v in vals if v == target)
    labels = [pick(rng, NAMA) for _ in range(n)]
    cols = [(lc, "Nama"), (vc, val_header)]
    grid = grid_with_headers(cols, r1, [[l, v] for l, v in zip(labels, vals)])
    formula = f"=COUNTIF({vc}{r1}:{vc}{r2},{crit})"
    return (layout_text(title, cols, r1, r2) + " " + tugas + "." + instr_suffix(),
            formula, grid, expected, "countif")


# --- keluarga 8: SUMIF / AVERAGEIF -----------------------------------------
def fam_sumif(rng):
    vc = pick(rng, ["C", "D"])
    cc = chr(ord(vc) - 1)
    lc = chr(ord(vc) - 2)
    r1 = pick(rng, [2, 2, 3])
    n = rng.randint(5, 8)
    r2 = r1 + n - 1
    fn = pick(rng, ["SUMIF", "AVERAGEIF"])
    mode = pick(rng, ["gt", "eq_text"])
    title = pick(rng, ["Penjualan", "Pengeluaran", "Nilai Siswa"])
    cats = [pick(rng, ["Kopi", "Teh", "Gula"]) if mode == "eq_text"
            else rng.randint(40, 100) for _ in range(n)]
    vals = [rng.randrange(5, 200) * 1000 for _ in range(n)]
    labels = [pick(rng, NAMA) for _ in range(n)]
    cols = [(lc, "Nama"), (cc, "Kategori" if mode == "eq_text" else "Nilai"),
            (vc, "Total")]
    grid = grid_with_headers(cols, r1,
                             [[l, c, v] for l, c, v in zip(labels, cats, vals)])
    if mode == "eq_text":
        target = pick(rng, ["Kopi", "Teh", "Gula"])
        crit = f"\"{target}\""
        kata = f"kategori \"{target}\""
        sel = [v for c, v in zip(cats, vals) if c == target]
    else:
        thr = rng.randint(55, 85)
        crit = f"\">={thr}\""
        kata = f"nilai minimal {thr}"
        sel = [v for c, v in zip(cats, vals) if c >= thr]
    fn_kata = "jumlahkan" if fn == "SUMIF" else "rata-rata"
    tugas = pick(rng, [
        f"{fn_kata.capitalize()} total pada kolom {vc} hanya untuk baris dengan {kata}",
        f"Hitung {fn_kata} kolom {vc} untuk baris yang {kata}",
    ])
    formula = f"={fn}({cc}{r1}:{cc}{r2},{crit},{vc}{r1}:{vc}{r2})"
    expected = sum(sel) if fn == "SUMIF" else (sum(sel) / len(sel) if sel else 0)
    return (layout_text(title, cols, r1, r2) + " " + tugas + "." + instr_suffix(),
            formula, grid, expected, "sumif_avgif")


# --- keluarga 9: VLOOKUP ----------------------------------------------------
def fam_vlookup(rng):
    kc = pick(rng, ["A", "B"])
    vc = chr(ord(kc) + 1)
    r1 = pick(rng, [2, 2, 3])
    n = rng.randint(4, 7)
    r2 = r1 + n - 1
    items = rng.sample(PRODUK, n)
    prices = [rng.randrange(5, 200) * 1000 for _ in range(n)]
    target = pick(rng, items)
    title = pick(rng, ["Daftar Harga", "Katalog Produk", "Harga Barang"])
    cols = [(kc, "Produk"), (vc, "Harga")]
    grid = grid_with_headers(cols, r1, [[it, p] for it, p in zip(items, prices)])
    tugas = pick(rng, [
        f"Cari harga produk \"{target}\" dari tabel ini",
        f"Berapa harga \"{target}\"? Cari dari tabel harga",
        f"Ambil harga untuk produk \"{target}\" menggunakan pencarian tabel",
    ])
    formula = f"=VLOOKUP(\"{target}\",{kc}{r1}:{vc}{r2},2,FALSE)"
    expected = prices[items.index(target)]
    return (layout_text(title, cols, r1, r2) + " " + tugas + "." + instr_suffix(),
            formula, grid, expected, "vlookup")


# --- keluarga 10: XLOOKUP ---------------------------------------------------
def fam_xlookup(rng):
    kc = pick(rng, ["A", "B"])
    vc = chr(ord(kc) + 1)
    r1 = pick(rng, [2, 2, 3])
    n = rng.randint(4, 7)
    r2 = r1 + n - 1
    items = rng.sample(NAMA, n)
    scores = [rng.randint(40, 100) for _ in range(n)]
    target = pick(rng, items)
    title = pick(rng, ["Nilai Siswa", "Skor Peserta", "Daftar Nilai"])
    cols = [(kc, "Nama"), (vc, "Nilai")]
    grid = grid_with_headers(cols, r1, [[it, s] for it, s in zip(items, scores)])
    tugas = pick(rng, [
        f"Cari nilai milik \"{target}\" dari tabel ini",
        f"Berapa nilai \"{target}\"? Gunakan pencarian langsung",
        f"Ambil nilai untuk \"{target}\" dari tabel",
    ])
    formula = f"=XLOOKUP(\"{target}\",{kc}{r1}:{kc}{r2},{vc}{r1}:{vc}{r2})"
    expected = scores[items.index(target)]
    return (layout_text(title, cols, r1, r2) + " " + tugas + "." + instr_suffix(),
            formula, grid, expected, "xlookup")


# --- keluarga 11: ROUND(AVERAGE) -------------------------------------------
def fam_round(rng):
    vc = pick(rng, ["B", "C"])
    lc = chr(ord(vc) - 1)
    r1 = pick(rng, [2, 2, 3])
    n = rng.randint(4, 8)
    r2 = r1 + n - 1
    d = pick(rng, [0, 1, 2])
    title = pick(rng, ["Nilai Siswa", "Skor Ujian", "Rata-rata Penjualan"])
    vals = [rng.randint(40, 100) for _ in range(n)]
    labels = [pick(rng, NAMA) for _ in range(n)]
    cols = [(lc, "Nama"), (vc, "Nilai")]
    grid = grid_with_headers(cols, r1, [[l, v] for l, v in zip(labels, vals)])
    tugas = pick(rng, [
        f"Hitung rata-rata nilai lalu bulatkan ke {d} angka di belakang koma",
        f"Berapa rata-rata nilai yang dibulatkan ke {d} desimal?",
        f"Tentukan rata-rata kolom {vc} dengan pembulatan {d} desimal",
    ])
    formula = f"=ROUND(AVERAGE({vc}{r1}:{vc}{r2}),{d})"
    expected = round(sum(vals) / len(vals), d)
    return (layout_text(title, cols, r1, r2) + " " + tugas + "." + instr_suffix(),
            formula, grid, expected, "round_avg")


# --- keluarga 12: aritmetika per baris -------------------------------------
def fam_arith(rng):
    qc = pick(rng, ["B", "C"])
    pc = chr(ord(qc) + 1)
    lc = chr(ord(qc) - 1)
    r1 = pick(rng, [2, 2, 3])
    row = rng.randint(r1, r1 + 4)
    qty = rng.randint(2, 20)
    price = rng.randrange(5, 200) * 1000
    mode = pick(rng, ["total", "diskon", "pajak"])
    title = pick(rng, ["Penjualan", "Pesanan", "Invoice"])
    item = pick(rng, PRODUK)
    cols = [(lc, "Produk"), (qc, "Jumlah"), (pc, "Harga Satuan")]
    rows_data = []
    for r in range(r1, r1 + 5):
        if r == row:
            rows_data.append([item, qty, price])
        else:
            rows_data.append([pick(rng, PRODUK), rng.randint(1, 15),
                              rng.randrange(5, 200) * 1000])
    grid = grid_with_headers(cols, r1, rows_data)
    if mode == "total":
        tugas = (f"Hitung total harga untuk {qty} {item} dengan harga satuan "
                 f"Rp{rp(price)} (baris {row})")
        formula = f"={qc}{row}*{pc}{row}"
        expected = qty * price
    elif mode == "diskon":
        disc = pick(rng, [5, 10, 15, 20, 25])
        tugas = (f"Hitung total harga {qty} {item} (Rp{rp(price)} per buah) "
                 f"setelah diskon {disc}% (baris {row})")
        formula = f"={qc}{row}*{pc}{row}*(1-{disc}/100)"
        expected = qty * price * (1 - disc / 100)
    else:
        tugas = (f"Hitung total harga {qty} {item} (Rp{rp(price)} per buah) "
                 f"termasuk PPN 11% (baris {row})")
        formula = f"={qc}{row}*{pc}{row}*1.11"
        expected = qty * price * 1.11
    return (layout_text(title, cols, r1, r1 + 4) + " " + tugas + "." + instr_suffix(),
            formula, grid, expected, "arithmetic")


# --- keluarga 13: IF + AND/OR ----------------------------------------------
def fam_if_andor(rng):
    vc = pick(rng, ["B", "C"])
    cc = chr(ord(vc) + 1)
    lc = chr(ord(vc) - 1)
    r1 = pick(rng, [2, 2, 3])
    n = rng.randint(4, 7)
    r2 = r1 + n - 1
    row = rng.randint(r1, r2)
    thr1 = rng.randint(60, 85)
    thr2 = rng.randint(70, 95)
    logic = pick(rng, ["AND", "OR"])
    pair = pick(rng, [("Lulus", "Tidak Lulus"), ("Diterima", "Ditolak"),
                      ("Layak", "Tidak Layak")])
    title = pick(rng, ["Seleksi Siswa", "Penilaian Karyawan", "Ujian Masuk"])
    vals1 = [rng.randint(40, 100) for _ in range(n)]
    vals2 = [rng.randint(40, 100) for _ in range(n)]
    labels = [pick(rng, NAMA) for _ in range(n)]
    cols = [(lc, "Nama"), (vc, "Nilai Ujian"), (cc, "Nilai Wawancara")]
    grid = grid_with_headers(cols, r1,
                             [[l, a, b] for l, a, b in zip(labels, vals1, vals2)])
    nama = labels[row - r1]
    kata = "dan" if logic == "AND" else "atau"
    tugas = (f"Tentukan status {nama}: \"{pair[0]}\" jika nilai ujian di {vc}{row} "
             f"minimal {thr1} {kata} nilai wawancara di {cc}{row} minimal {thr2}, "
             f"jika tidak \"{pair[1]}\"")
    formula = (f"=IF({logic}({vc}{row}>={thr1},{cc}{row}>={thr2}),"
               f"\"{pair[0]}\",\"{pair[1]}\")")
    a, b = vals1[row - r1], vals2[row - r1]
    ok = (a >= thr1 and b >= thr2) if logic == "AND" else (a >= thr1 or b >= thr2)
    return (layout_text(title, cols, r1, r2) + " " + tugas + "." + instr_suffix(),
            formula, grid, pair[0] if ok else pair[1], "if_andor")


# --- keluarga 14: SUMIFS / COUNTIFS ----------------------------------------
def fam_multi_criteria(rng):
    vc = pick(rng, ["C", "D"])
    cc = chr(ord(vc) - 1)
    lc = chr(ord(vc) - 2)
    r1 = pick(rng, [2, 2, 3])
    n = rng.randint(5, 8)
    r2 = r1 + n - 1
    fn = pick(rng, ["SUMIFS", "COUNTIFS"])
    kota_vals = [pick(rng, KOTA[:4]) for _ in range(n)]
    stat_vals = [pick(rng, ["Lunas", "Belum"]) for _ in range(n)]
    vals = [rng.randrange(5, 200) * 1000 for _ in range(n)]
    labels = [pick(rng, NAMA) for _ in range(n)]
    target_kota = pick(rng, KOTA[:4])
    title = pick(rng, ["Penjualan Cabang", "Pembayaran", "Pesanan"])
    cols = [(lc, "Nama"), (cc, "Kota"), (vc, "Total" if fn == "SUMIFS" else "Status")]
    if fn == "SUMIFS":
        cols[2] = (vc, "Total")
        grid = grid_with_headers(cols, r1,
                                 [[l, k, v] for l, k, v in zip(labels, kota_vals, vals)])
        # status dipakai sebagai kriteria kedua via kolom tambahan
        sc = chr(ord(vc) + 1)
        grid[f"{sc}1"] = "Status"
        for i, s in enumerate(stat_vals):
            grid[f"{sc}{r1+i}"] = s
        cols = cols + [(sc, "Status")]
        tugas = (f"Jumlahkan total penjualan untuk kota \"{target_kota}\" "
                 f"yang statusnya \"Lunas\"")
        formula = (f"=SUMIFS({vc}{r1}:{vc}{r2},{cc}{r1}:{cc}{r2},\"{target_kota}\","
                   f"{sc}{r1}:{sc}{r2},\"Lunas\")")
        expected = sum(v for k, s, v in zip(kota_vals, stat_vals, vals)
                       if k == target_kota and s == "Lunas")
    else:
        cols = [(lc, "Nama"), (cc, "Kota"), (vc, "Status")]
        grid = grid_with_headers(cols, r1,
                                 [[l, k, s] for l, k, s in zip(labels, kota_vals, stat_vals)])
        tugas = (f"Hitung ada berapa baris dari kota \"{target_kota}\" "
                 f"yang statusnya \"Lunas\"")
        formula = (f"=COUNTIFS({cc}{r1}:{cc}{r2},\"{target_kota}\","
                   f"{vc}{r1}:{vc}{r2},\"Lunas\")")
        expected = sum(1 for k, s in zip(kota_vals, stat_vals)
                       if k == target_kota and s == "Lunas")
    return (layout_text(title, cols, r1, r2) + " " + tugas + "." + instr_suffix(),
            formula, grid, expected, "multi_criteria")


# --- keluarga 15: teks ------------------------------------------------------
def fam_text(rng):
    fc = pick(rng, ["A", "B"])
    lc2 = chr(ord(fc) + 1)
    r1 = pick(rng, [2, 2, 3])
    row = rng.randint(r1, r1 + 3)
    fn = pick(rng, ["concat", "upper", "left"])
    first = pick(rng, ["Budi", "Siti", "Agus", "Dewi", "Joko", "Rina"])
    last = pick(rng, ["Santoso", "Wijaya", "Pratama", "Kusuma", "Rahmawati"])
    title = pick(rng, ["Data Karyawan", "Daftar Siswa", "Kontak"])
    cols = [(fc, "Nama Depan"), (lc2, "Nama Belakang")]
    rows_data = []
    for r in range(r1, r1 + 4):
        if r == row:
            rows_data.append([first, last])
        else:
            rows_data.append([pick(rng, NAMA),
                              pick(rng, ["Santoso", "Wijaya", "Pratama"])])
    grid = grid_with_headers(cols, r1, rows_data)
    if fn == "concat":
        tugas = f"Gabungkan nama depan dan nama belakang di baris {row} dengan spasi"
        formula = f"={fc}{row}&\" \"&{lc2}{row}"
        expected = f"{first} {last}"
    elif fn == "upper":
        tugas = f"Ubah nama depan di baris {row} menjadi huruf besar semua"
        formula = f"=UPPER({fc}{row})"
        expected = first.upper()
    else:
        k = pick(rng, [2, 3])
        tugas = f"Ambil {k} huruf pertama dari nama depan di baris {row}"
        formula = f"=LEFT({fc}{row},{k})"
        expected = first[:k]
    return (layout_text(title, cols, r1, r1 + 3) + " " + tugas + "." + instr_suffix(),
            formula, grid, expected, "text")


# --- keluarga 16: laba & margin --------------------------------------------
def fam_profit(rng):
    rc = pick(rng, ["B", "C"])
    cc = chr(ord(rc) + 1)
    lc = chr(ord(rc) - 1)
    r1 = pick(rng, [2, 2, 3])
    row = rng.randint(r1, r1 + 3)
    rev = rng.randrange(50, 500) * 1000
    cost = rng.randrange(10, rev // 1000) * 1000
    mode = pick(rng, ["laba", "margin"])
    title = pick(rng, ["Laporan Keuangan", "Laba Rugi", "Penjualan"])
    item = pick(rng, PRODUK)
    cols = [(lc, "Produk"), (rc, "Pendapatan"), (cc, "Biaya")]
    rows_data = []
    for r in range(r1, r1 + 4):
        if r == row:
            rows_data.append([item, rev, cost])
        else:
            rows_data.append([pick(rng, PRODUK), rng.randrange(50, 500) * 1000,
                              rng.randrange(10, 200) * 1000])
    grid = grid_with_headers(cols, r1, rows_data)
    if mode == "laba":
        tugas = (f"Hitung laba dari {item} (pendapatan Rp{rp(rev)}, "
                 f"biaya Rp{rp(cost)}) di baris {row}")
        formula = f"={rc}{row}-{cc}{row}"
        expected = rev - cost
    else:
        tugas = (f"Hitung margin laba dalam persen untuk {item} "
                 f"(pendapatan Rp{rp(rev)}, biaya Rp{rp(cost)}) di baris {row}")
        formula = f"=({rc}{row}-{cc}{row})/{rc}{row}*100"
        expected = (rev - cost) / rev * 100
    return (layout_text(title, cols, r1, r1 + 3) + " " + tugas + "." + instr_suffix(),
            formula, grid, expected, "profit")


FAMILIES = [
    ("sum_range", fam_sum, 220),
    ("average_range", fam_average, 220),
    ("count", fam_count, 140),
    ("min_max", fam_minmax, 180),
    ("if_threshold", fam_if_threshold, 260),
    ("if_text", fam_if_text, 160),
    ("countif", fam_countif, 240),
    ("sumif_avgif", fam_sumif, 220),
    ("vlookup", fam_vlookup, 220),
    ("xlookup", fam_xlookup, 180),
    ("round_avg", fam_round, 140),
    ("arithmetic", fam_arith, 240),
    ("if_andor", fam_if_andor, 180),
    ("multi_criteria", fam_multi_criteria, 160),
    ("text", fam_text, 120),
    ("profit", fam_profit, 120),
]
EVAL_PER_FAMILY = 15  # ~240 kasus sebelum buang overlap


# ---------------------------------------------------------------------------
# Main: generate, validasi tiap baris dengan evaluator, tulis output
# ---------------------------------------------------------------------------

def gen_rows(seed, targets):
    rng = random.Random(seed)
    rows, seen, fails = [], set(), {}
    for cat, fn, want in targets:
        got = 0
        attempts = 0
        while got < want and attempts < want * 4:
            attempts += 1
            try:
                instr, formula, grid, expected, cat2 = fn(rng)
            except Exception as e:
                fails[cat] = fails.get(cat, 0) + 1
                continue
            if instr in seen:
                continue
            try:
                got_val = evaluate_formula(formula, grid)
            except Exception as e:
                fails[cat] = fails.get(cat, 0) + 1
                print(f"  VALIDASI GAGAL [{cat}]: {formula} -> {e}", file=sys.stderr)
                continue
            if not values_equal(got_val, expected):
                fails[cat] = fails.get(cat, 0) + 1
                print(f"  NILAI TIDAK COCOK [{cat}]: {formula} = {got_val!r}, "
                      f"harap {expected!r}", file=sys.stderr)
                continue
            seen.add(instr)
            rows.append({
                "instruction": instr,
                "formula": formula,
                "category": cat2,
                "grid": grid,
                "expected": expected,
            })
            got += 1
    return rows, fails


def main():
    out_dir = __file__.rsplit("/", 1)[0]
    print("== generate train (seed 20261203) ==")
    train, fails = gen_rows(20261203, FAMILIES)
    print("== generate eval (seed 777) ==")
    eval_rows, fails_eval = gen_rows(777, [(c, f, EVAL_PER_FAMILY)
                                           for c, f, _w in FAMILIES])
    train_instr = {r["instruction"] for r in train}
    overlap = [r for r in eval_rows if r["instruction"] in train_instr]
    print(f"train: {len(train)} baris, gagal-validasi: {fails}")
    print(f"eval: {len(eval_rows)} baris, gagal-validasi: {fails_eval}, "
          f"overlap-dengan-train: {len(overlap)}")
    eval_rows = [r for r in eval_rows if r["instruction"] not in train_instr]
    print(f"eval setelah buang overlap: {len(eval_rows)}")

    with open(f"{out_dir}/train.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["instruction", "response"])
        for r in train:
            w.writerow([r["instruction"], r["formula"]])
    with open(f"{out_dir}/train.jsonl", "w", encoding="utf-8") as fh:
        for r in train:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    with open(f"{out_dir}/eval.jsonl", "w", encoding="utf-8") as fh:
        for r in eval_rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    from collections import Counter
    stats = {
        "train_rows": len(train),
        "eval_rows": len(eval_rows),
        "train_by_category": dict(Counter(r["category"] for r in train)),
        "eval_by_category": dict(Counter(r["category"] for r in eval_rows)),
        "validation_failures_train": fails,
        "validation_failures_eval": fails_eval,
        "eval_overlap_removed": len(overlap),
        "convention": "Google Sheets (pemisah koma, desimal titik)",
        "seeds": {"train": 20261203, "eval": 777},
    }
    with open(f"{out_dir}/stats.json", "w", encoding="utf-8") as fh:
        json.dump(stats, fh, ensure_ascii=False, indent=2)
    print(json.dumps(stats, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
