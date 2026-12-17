#!/usr/bin/env python3
"""Harness execution accuracy untuk eval set konsep C.

Penggunaan:
  python3 evaluate.py predictions.jsonl
    predictions.jsonl: satu JSON per baris {"instruction": ..., "formula": "..."}
    (formula boleh tanpa '=' di depan; diekstrak dari teks bila perlu)
  Tanpa argumen: menilai baseline "formula kosong" (0%) sebagai smoke test.

Output: akurasi keseluruhan + per kategori, + daftar kasus gagal (maks 20).
"""
import json
import re
import sys

from generate_dataset import evaluate_formula, values_equal


def extract_formula(text):
    """Ambil formula pertama dari teks (mendukung kurung bersarang + string)."""
    if text is None:
        return None
    t = str(text).strip()
    i = t.find("=")
    if i == -1:
        return None
    line = t[i:].split("\n")[0].strip()
    depth = 0
    in_str = False
    end = len(line)
    j = 0
    while j < len(line):
        ch = line[j]
        if in_str:
            if ch == '"':
                if j + 1 < len(line) and line[j + 1] == '"':
                    j += 2
                    continue
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                # formula selesai, KECUALI operator mengikuti
                # (mis. =(B3-C3)/B3*100) — maka lanjutkan pemindaian
                k = j + 1
                while k < len(line) and line[k] == " ":
                    k += 1
                if k >= len(line) or line[k] not in "+-*/^&=<>":
                    end = j + 1
                    break
        j += 1
    return line[:end].strip() or None


def main():
    eval_path = __file__.rsplit("/", 1)[0] + "/eval.jsonl"
    cases = [json.loads(l) for l in open(eval_path, encoding="utf-8")]
    preds = {}
    if len(sys.argv) > 1:
        for l in open(sys.argv[1], encoding="utf-8"):
            d = json.loads(l)
            preds[d["instruction"]] = d.get("formula") or d.get("prediction") or d.get("response")
    correct = 0
    by_cat, by_cat_ok = {}, {}
    fails = []
    for c in cases:
        by_cat[c["category"]] = by_cat.get(c["category"], 0) + 1
        raw = preds.get(c["instruction"])
        formula = extract_formula(raw) if raw else None
        ok = False
        if formula:
            try:
                got = evaluate_formula(formula, c["grid"])
                ok = values_equal(got, c["expected"])
            except Exception as e:
                ok = False
        if ok:
            correct += 1
            by_cat_ok[c["category"]] = by_cat_ok.get(c["category"], 0) + 1
        else:
            fails.append((c, formula))
    print(f"execution accuracy: {correct}/{len(cases)} = {correct/len(cases)*100:.1f}%")
    for cat in sorted(by_cat):
        print(f"  {cat:15s} {by_cat_ok.get(cat,0)}/{by_cat[cat]}")
    for c, f in fails[:20]:
        print(f"GAGAL [{c['category']}] harap={c['expected']!r} pred={f!r}")
        print(f"   instr: {c['instruction'][:160]}")


if __name__ == "__main__":
    main()
