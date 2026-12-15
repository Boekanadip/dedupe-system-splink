r"""
Eksperimen A/B testing model dedup.
A = pengaturan sekarang (12 aturan pengelompokan).
B = 10 aturan (tanpa phone_last4 dan name_fuzzy_last4).

Jalankan dari folder proyek:
  .venv\Scripts\python.exe notebooks/02_ab_testing_model.py
  .venv\Scripts\python.exe notebooks/02_ab_testing_model.py --sample
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import duckdb
import pandas as pd
import splink
from splink import DuckDBAPI, Linker, SettingsCreator, block_on

# Biar bisa import dari src saat dijalankan langsung dari root proyek
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.config import (  # noqa: E402
    LAMBDA_RECALL_ASSUMPTION,
    MATCH_THRESHOLD,
    PROCESSED_DATA_PATH,
    RANDOM_SEED,
    REVIEW_THRESHOLD,
    SMOKE_SAMPLE_SIZE,
    active_path,
    atomic_write_json,
    atomic_write_parquet,
    m_else_floor_for,
)
from src.splink_model import (  # noqa: E402
    DETERMINISTIC_RULES,
    add_decision,
    build_contact_comparison,
    build_dob_comparison,
    build_location_comparison,
    build_name_comparison,
    pin_else_level,
)

OUT_DIR = ROOT / "outputs" / "ab_test"


# Aturan pengelompokan A = pengaturan sekarang
BLOCKING_A = [
    ("email_exact", ["email_std"]),
    ("phone_exact", ["phone_std"]),
    ("name_exact", ["first_name_std", "last_name_std"]),
    ("city_dob", ["city_std", "dob_std"]),
    ("dob_exact", ["dob_std"]),
    ("address_city", ["address_std", "city_std"]),
    ("phone_prefix", ["phone_pre7"]),
    ("name_prefix", ["last_name_std_pre3", "first_name_std_pre3"]),
    ("city_state_dob_year", ["city_std", "state_std", "dob_year_std"]),
    ("city_state_dob", ["city_std", "state_std", "dob_std"]),
    ("phone_last4", ["phone_last4", "dob_year_std"]),
    ("name_fuzzy_last4", ["last_name_std_pre3", "phone_last4"]),
]

# Aturan pengelompokan B = buang 2 aturan paling longgar
DROP_RULES = {"phone_last4", "name_fuzzy_last4"}
BLOCKING_B = [(name, cols) for name, cols in BLOCKING_A if name not in DROP_RULES]

# Kolom identitas inti, dipakai untuk memilih aturan latih (sama seperti src)
CORE_IDENTITY_FIELDS = {
    "first_name_std",
    "last_name_std",
    "address_std",
    "city_std",
    "state_std",
    "country_std",
    "email_std",
    "phone_std",
    "dob_std",
}


def build_settings(blocking_rules: list[tuple[str, list[str]]]) -> SettingsCreator:
    comparisons = [
        pin_else_level(build_name_comparison(), "name", m_else_floor_for("last_name_std")),
        pin_else_level(build_contact_comparison(), "contact", m_else_floor_for("email_std")),
        pin_else_level(build_location_comparison(), "location", m_else_floor_for("address_std")),
        pin_else_level(build_dob_comparison(), "dob", m_else_floor_for("dob_std")),
    ]
    prediction_blocks = [block_on(*cols) for _, cols in blocking_rules]
    return SettingsCreator(
        link_type="dedupe_only",
        unique_id_column_name="record_id",
        comparisons=comparisons,
        blocking_rules_to_generate_predictions=prediction_blocks,
    )


def training_rules_for(blocking_rules: list[tuple[str, list[str]]]):
    # Aturan latih = aturan blok yang tidak menyentuh kolom identitas inti
    return [
        (name, block_on(*cols))
        for name, cols in blocking_rules
        if not (set(cols) & CORE_IDENTITY_FIELDS)
    ]


BUSINESS_RULE_KEYS = ("email_std", "first_name_std", "last_name_std", "address_std")
ZERO_EVIDENCE_FIELDS = ("first_name_std", "last_name_std", "email_std", "phone_std", "address_std", "city_std")


def safe_apply_business_rules(pred_df: pd.DataFrame, verbose: bool = False) -> pd.DataFrame:
    # Versi lokal agar percobaan tetap jalan walau fungsi di src sedang bermasalah.
    out = pred_df.copy()
    needed = [f"{c}_{s}" for c in BUSINESS_RULE_KEYS for s in ("l", "r")]
    missing = [c for c in needed if c not in out.columns]
    if missing:
        if verbose:
            print(f"Aturan bisnis dilewati karena kolom tidak ada: {missing}")
        out["business_rule"] = None
        return out

    email_diff = out["email_std_l"].ne(out["email_std_r"])
    first_name_diff = out["first_name_std_l"].ne(out["first_name_std_r"])
    last_name_diff = out["last_name_std_l"].ne(out["last_name_std_r"])
    force_non_by_email_fullname = email_diff & first_name_diff & last_name_diff

    keys_same = pd.Series(True, index=out.index)
    for col in BUSINESS_RULE_KEYS:
        left, right = out[f"{col}_l"], out[f"{col}_r"]
        keys_same &= left.notna() & right.notna() & left.eq(right)

    dob_l = out.get("dob_std_l")
    dob_r = out.get("dob_std_r")
    if dob_l is not None and dob_r is not None:
        dob_both = dob_l.notna() & dob_r.notna() & (dob_l == dob_r)
    else:
        dob_both = pd.Series(False, index=out.index)
    unverified_dob = keys_same & ~dob_both

    any_agree = pd.Series(False, index=out.index)
    for col in ZERO_EVIDENCE_FIELDS:
        left, right = out.get(f"{col}_l"), out.get(f"{col}_r")
        if left is None or right is None:
            continue
        any_agree |= left.notna() & right.notna() & left.eq(right)
    force_non = ~any_agree

    out["business_rule"] = None
    out.loc[keys_same & dob_both, "business_rule"] = "strong_agreement_email_name_address"
    out.loc[unverified_dob, "business_rule"] = "unverified_dob"
    out.loc[force_non_by_email_fullname, "business_rule"] = "conflicting_email_fullname"

    out.loc[unverified_dob, "decision"] = "REVIEW"

    if verbose:
        strong_count = int((keys_same & dob_both).sum())
        print(
            f"Bukti aturan bisnis: kuat={strong_count:,}, "
            f"dob_belum_pasti={int(unverified_dob.sum()):,}, "
            f"tidak_ada_kecocokan={int(force_non.sum()):,}, "
            f"konflik_email_nama={int(force_non_by_email_fullname.sum()):,}"
        )
    return out


def load_processed(full: bool) -> pd.DataFrame:
    path = active_path(PROCESSED_DATA_PATH)
    if not path.exists():
        raise FileNotFoundError(f"Data olahan tidak ditemukan: {path}")
    df = pd.read_parquet(path)
    if not full and len(df) > SMOKE_SAMPLE_SIZE:
        df = df.head(SMOKE_SAMPLE_SIZE).copy()
    return df


def train_and_score(df: pd.DataFrame, blocking_rules: list[tuple[str, list[str]]], label: str):
    # Batas aman agar laptop tidak kehabisan memori
    duckdb.execute("SET memory_limit='6GB'")
    duckdb.execute("SET threads=4")

    db_api = DuckDBAPI()
    settings = build_settings(blocking_rules)
    train_rules = training_rules_for(blocking_rules)

    start = time.perf_counter()
    linker = Linker(db_api.register(df, table_name=f"input_{label.lower()}"), settings)

    print(f"\n[{label}] mulai latih model...")
    print(f"[{label}] jumlah aturan pengelompokan: {len(blocking_rules)}")
    print(f"[{label}] jumlah aturan latih: {len(train_rules)}")

    linker.training.estimate_probability_two_random_records_match(
        DETERMINISTIC_RULES, recall=LAMBDA_RECALL_ASSUMPTION
    )
    linker.training.estimate_u_using_random_sampling(max_pairs=100_000, seed=RANDOM_SEED)

    for name, rule in train_rules:
        print(f"[{label}] latih dengan aturan: {name}")
        linker.training.estimate_parameters_using_expectation_maximisation(rule)

    pred_df = safe_apply_business_rules(add_decision(linker.inference.predict().as_pandas_dataframe()), verbose=True)
    runtime = round(time.perf_counter() - start, 2)
    print(f"[{label}] selesai dalam {runtime} detik")

    return pred_df, runtime, train_rules


def decision_summary(pred_df: pd.DataFrame) -> dict:
    total = len(pred_df)
    counts = pred_df["decision"].value_counts().to_dict() if "decision" in pred_df.columns else {}
    return {
        "pairs_scored": int(total),
        "match": int(counts.get("MATCH", 0)),
        "review": int(counts.get("REVIEW", 0)),
        "non_match": int(counts.get("NON_MATCH", 0)),
        "match_rate": round(counts.get("MATCH", 0) / total, 6) if total else 0.0,
        "review_rate": round(counts.get("REVIEW", 0) / total, 6) if total else 0.0,
    }


def load_gold_labels() -> pd.DataFrame:
    # Gabungkan label utama + semua file gold_labels_*.csv yang ada
    label_dir = ROOT / "data" / "labels"
    files = sorted(label_dir.glob("gold_labels*.csv"))
    frames = []
    for path in files:
        try:
            frame = pd.read_csv(path)
        except Exception:
            continue
        needed = {"record_id_l", "record_id_r", "label"}
        if not needed.issubset(frame.columns):
            continue
        frame = frame[list(needed)].copy()
        frame["source_file"] = path.name
        frames.append(frame)
    if not frames:
        return pd.DataFrame(columns=["record_id_l", "record_id_r", "label"])

    gold = pd.concat(frames, ignore_index=True)
    gold["label"] = gold["label"].astype(str).str.strip().str.lower()
    gold = gold[gold["label"].isin({"match", "no_match"})].copy()

    # Kunci pasangan tanpa peduli urutan kiri/kanan
    pair_key = gold.apply(
        lambda r: tuple(sorted([str(r["record_id_l"]), str(r["record_id_r"])])), axis=1
    )
    gold["_pair"] = pair_key
    # Kalau ada duplikat pasangan, pakai label terakhir (file terbaru cenderung paling akhir)
    gold = gold.drop_duplicates(subset=["_pair"], keep="last")
    return gold


def evaluate_against_gold(pred_df: pd.DataFrame, gold: pd.DataFrame) -> dict:
    if gold.empty or pred_df.empty:
        return {"status": "tidak_ada_label"}

    pred = pred_df[["record_id_l", "record_id_r", "decision"]].copy()
    pred["_pair"] = pred.apply(
        lambda r: tuple(sorted([str(r["record_id_l"]), str(r["record_id_r"])])), axis=1
    )
    merged = gold.merge(pred[["_pair", "decision"]], on="_pair", how="inner")
    if merged.empty:
        return {"status": "tidak_ada_pasangan_label_yang_ternilai", "gold_pairs": int(len(gold))}

    y_true = merged["label"].eq("match")
    y_pred = merged["decision"].eq("MATCH")

    tp = int((y_true & y_pred).sum())
    fp = int((~y_true & y_pred).sum())
    fn = int((y_true & ~y_pred).sum())
    tn = int((~y_true & ~y_pred).sum())

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0

    # REVIEW dihitung terpisah agar tidak disembunyikan
    review_on_match = int(((merged["label"] == "match") & (merged["decision"] == "REVIEW")).sum())
    review_on_non_match = int(((merged["label"] == "no_match") & (merged["decision"] == "REVIEW")).sum())

    return {
        "status": "ok",
        "gold_pairs_total": int(len(gold)),
        "gold_pairs_evaluated": int(len(merged)),
        "tp_match": tp,
        "fp_match": fp,
        "fn_match": fn,
        "tn_non_match": tn,
        "precision_match": round(precision, 6),
        "recall_match": round(recall, 6),
        "f1_match": round(f1, 6),
        "review_on_true_match": review_on_match,
        "review_on_true_non_match": review_on_non_match,
    }


def print_variant_report(name: str, pred_df: pd.DataFrame, runtime: float, eval_result: dict, blocking_rules):
    summary = decision_summary(pred_df)
    print(f"\n=== {name} ===")
    print(f"Aturan pengelompokan: {len(blocking_rules)}")
    print(f"Waktu: {runtime} detik")
    print(f"Pasangan dinilai: {summary['pairs_scored']}")
    print(f"Cocok (MATCH): {summary['match']}")
    print(f"Perlu tinjau (REVIEW): {summary['review']}")
    print(f"Bukan (NON_MATCH): {summary['non_match']}")
    if eval_result.get("status") == "ok":
        print(f"Label benar yang kena nilai: {eval_result['gold_pairs_evaluated']}")
        print(f"Ketepatan saat bilang cocok (precision): {eval_result['precision_match']}")
        print(f"Cakupan yang benar tertangkap (recall): {eval_result['recall_match']}")
        print(f"Skor gabungan (F1): {eval_result['f1_match']}")
        print(f"Kasus match yang malah masuk tinjau: {eval_result['review_on_true_match']}")
    else:
        print(f"Evaluasi label: {eval_result.get('status')}")


def main():
    parser = argparse.ArgumentParser(description="A/B testing model dedup (A vs B)")
    parser.add_argument("--sample", action="store_true", help="Pakai sampel kecil, bukan data penuh")
    args = parser.parse_args()

    full = not args.sample
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    print("Memuat data olahan...")
    df = load_processed(full=full)
    print(f"Baris data: {len(df)}")
    print(f"Mode: {'penuh' if full else 'sampel'}")

    gold = load_gold_labels()
    print(f"Pasangan label benar (unik): {len(gold)}")

    variants = {
        "A_acuan_12_aturan": BLOCKING_A,
        "B_tanpa_2_aturan_longgar": BLOCKING_B,
    }

    all_results = {}
    pred_frames = {}

    for name, rules in variants.items():
        pred_df, runtime, train_rules = train_and_score(df, rules, label=name)
        eval_result = evaluate_against_gold(pred_df, gold)
        print_variant_report(name, pred_df, runtime, eval_result, rules)

        summary = decision_summary(pred_df)
        result = {
            "variant": name,
            "blocking_rules": [r[0] for r in rules],
            "blocking_rule_count": len(rules),
            "training_rules": [r[0] for r in train_rules],
            "runtime_seconds": runtime,
            "input_rows": int(len(df)),
            "thresholds": {"match": MATCH_THRESHOLD, "review": REVIEW_THRESHOLD},
            **summary,
            "evaluation": eval_result,
        }
        all_results[name] = result
        pred_frames[name] = pred_df

        # Simpan hasil per varian
        safe_name = name.lower()
        atomic_write_parquet(pred_df, OUT_DIR / f"predictions_{safe_name}.parquet")
        atomic_write_json(result, OUT_DIR / f"result_{safe_name}.json")

    # Perbandingan ringkas
    a = all_results["A_acuan_12_aturan"]
    b = all_results["B_tanpa_2_aturan_longgar"]
    comparison = {
        "data_rows": int(len(df)),
        "mode": "penuh" if full else "sampel",
        "A": a,
        "B": b,
        "selisih_B_minus_A": {
            "pairs_scored": b["pairs_scored"] - a["pairs_scored"],
            "match": b["match"] - a["match"],
            "review": b["review"] - a["review"],
            "non_match": b["non_match"] - a["non_match"],
            "runtime_seconds": round(b["runtime_seconds"] - a["runtime_seconds"], 2),
        },
    }

    # Selisih skor evaluasi bila ada
    a_eval = a.get("evaluation", {})
    b_eval = b.get("evaluation", {})
    if a_eval.get("status") == "ok" and b_eval.get("status") == "ok":
        comparison["selisih_evaluasi_B_minus_A"] = {
            "precision_match": round(b_eval["precision_match"] - a_eval["precision_match"], 6),
            "recall_match": round(b_eval["recall_match"] - a_eval["recall_match"], 6),
            "f1_match": round(b_eval["f1_match"] - a_eval["f1_match"], 6),
        }

    atomic_write_json(comparison, OUT_DIR / "ab_comparison.json")

    # Tabel ringkas ke CSV
    rows = []
    for name, res in all_results.items():
        row = {
            "varian": name,
            "jumlah_aturan_blok": res["blocking_rule_count"],
            "pasangan_dinilai": res["pairs_scored"],
            "cocok": res["match"],
            "perlu_tinjau": res["review"],
            "bukan": res["non_match"],
            "waktu_detik": res["runtime_seconds"],
        }
        ev = res.get("evaluation", {})
        if ev.get("status") == "ok":
            row["precision_match"] = ev["precision_match"]
            row["recall_match"] = ev["recall_match"]
            row["f1_match"] = ev["f1_match"]
            row["label_ternilai"] = ev["gold_pairs_evaluated"]
        rows.append(row)
    pd.DataFrame(rows).to_csv(OUT_DIR / "ab_comparison.csv", index=False)

    print("\n=== PERBANDINGAN A vs B ===")
    print(json.dumps(comparison["selisih_B_minus_A"], indent=2))
    if "selisih_evaluasi_B_minus_A" in comparison:
        print("Selisih evaluasi (B - A):")
        print(json.dumps(comparison["selisih_evaluasi_B_minus_A"], indent=2))
    print(f"\nHasil disimpan di: {OUT_DIR}")
    print("- predictions_A_acuan_12_aturan.parquet")
    print("- predictions_B_tanpa_2_aturan_longgar.parquet")
    print("- result_A_acuan_12_aturan.json")
    print("- result_B_tanpa_2_aturan_longgar.json")
    print("- ab_comparison.json")
    print("- ab_comparison.csv")


if __name__ == "__main__":
    main()
