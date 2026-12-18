from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import recordlinkage
from rapidfuzz.distance import JaroWinkler
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score

ROOT = Path(__file__).resolve().parents[1]
PRED = ROOT / "outputs/splink_predictions.parquet"
GOLD = ROOT / "data/labels/gold_labels.csv"
OUT = ROOT / "outputs/recordlinkage_comparison.json"
SPLINK_EVAL = ROOT / "outputs/eval_full.json"

FIELD_PAIRS = [
    ("first_name_std", "first_name"),
    ("last_name_std", "last_name"),
    ("email_std", "email"),
    ("phone_std", "phone"),
    ("city_std", "city"),
    ("state_std", "state"),
    ("address_std", "address"),
]
NUMERIC_FIELDS = ["dob_year_std", "dob_std"]


def pair_split(pair_key: str) -> str:
    bucket = int(hashlib.sha256(f"gold-label-v1:{pair_key}".encode()).hexdigest()[:8], 16) % 10
    return "eval" if bucket < 2 else "train"


def jw(a, b):
    if pd.isna(a) or pd.isna(b) or str(a).strip() == "" or str(b).strip() == "":
        return 0.0
    return JaroWinkler.similarity(str(a), str(b))


def build_features(merged: pd.DataFrame) -> pd.DataFrame:
    X = pd.DataFrame(index=merged.index)
    for col, label in FIELD_PAIRS:
        l, r = merged[f"{col}_l"], merged[f"{col}_r"]
        X[f"jw_{label}"] = [jw(a, b) for a, b in zip(l, r)]
        X[f"agree_{label}"] = (l.fillna("") == r.fillna("")).astype(float)
        X[f"both_present_{label}"] = (
            l.notna() & (l.astype(str).str.strip() != "") & r.notna() & (r.astype(str).str.strip() != "")
        ).astype(float)

    # DOB
    if "dob_std_l" in merged.columns and "dob_std_r" in merged.columns:
        dl, dr = merged["dob_std_l"], merged["dob_std_r"]
        X["agree_dob_exact"] = (dl.fillna("") == dr.fillna("")).astype(float)
        X["jw_dob"] = [jw(a, b) for a, b in zip(dl, dr)]
    if "dob_year_std_l" in merged.columns and "dob_year_std_r" in merged.columns:
        yl = merged["dob_year_std_l"].replace(["None", "nan", "NoneType"], np.nan)
        yr = merged["dob_year_std_r"].replace(["None", "nan", "NoneType"], np.nan)
        X["dob_year_same"] = (yl.fillna("") == yr.fillna("")).astype(float)
        yl_n = pd.to_numeric(yl.astype(str).str.strip(), errors="coerce")
        yr_n = pd.to_numeric(yr.astype(str).str.strip(), errors="coerce")
        X["dob_year_close"] = (
            yl_n.notna() & yr_n.notna() & (abs(yl_n - yr_n) <= 1)
        ).astype(float)
    return X.fillna(0.0)


def pr_auc_roc(y, s):
    if len(np.unique(y)) < 2:
        return None, None
    return float(average_precision_score(y, s)), float(roc_auc_score(y, s))


def pr_recall_at_k(y, s, ks=(100, 500, 1000)):
    order = np.argsort(-s)
    y = y[order]
    total_pos = int(y.sum())
    out = {}
    for k in ks:
        top = y[: min(k, len(y))]
        tp = int(top.sum())
        out[f"k={k}"] = {
            "precision_at_k": float(tp / len(top)) if len(top) else 0.0,
            "recall_at_k": float(tp / total_pos) if total_pos else 0.0,
            "tp": tp,
            "k_eff": int(len(top)),
            "total_pos_eval": total_pos,
        }
    return out


def ece(y, s, n_bins=10):
    bins = np.linspace(0.0, 1.0, n_bins + 1)
    labels = pd.cut(s, bins=bins, include_lowest=True)
    df = pd.DataFrame({"y": y, "p": s, "bin": labels})
    ece_v = 0.0
    total = len(df)
    for _, g in df.groupby("bin", observed=True):
        n = len(g)
        ece_v += (n / total) * abs(float(g["y"].mean()) - float(g["p"].mean())) if total else 0.0
    return float(ece_v), float(brier_score_loss(y, s)) if len(y) else None


def main():
    gold = pd.read_csv(GOLD)
    gold = gold[gold["label"].isin(["match", "no_match"])].copy()
    gold["is_positive"] = (gold["label"] == "match").astype(int)
    gold["split"] = [pair_split(f"{l}|{r}") for l, r in zip(gold.record_id_l, gold.record_id_r)]

    pred_cols = [
        "record_id_l", "record_id_r", "match_probability",
        "first_name_std_l", "first_name_std_r",
        "last_name_std_l", "last_name_std_r",
        "email_std_l", "email_std_r",
        "phone_std_l", "phone_std_r",
        "city_std_l", "city_std_r",
        "state_std_l", "state_std_r",
        "address_std_l", "address_std_r",
        "dob_std_l", "dob_std_r",
        "dob_year_std_l", "dob_year_std_r",
    ]
    pred = pd.read_parquet(PRED, columns=pred_cols)
    merged = pred.merge(gold, on=["record_id_l", "record_id_r"], how="inner", suffixes=("", "_gold"))

    X = build_features(merged)
    y = merged["is_positive"].to_numpy()
    split = merged["split"].to_numpy()
    s_splink = merged["match_probability"].to_numpy()

    train_mask = split == "train"
    eval_mask = split == "eval"

    X_train, y_train = X[train_mask], y[train_mask]
    X_eval, y_eval = X[eval_mask], y[eval_mask]

    # --- model lain: recordlinkage-style feature vector + logistic regression ---
    clf = LogisticRegression(max_iter=1000, class_weight="balanced")
    clf.fit(X_train, y_train)
    s_rl = clf.predict_proba(X_eval)[:, 1]

    pr_rl, roc_rl = pr_auc_roc(y_eval, s_rl)
    at_k_rl = pr_recall_at_k(y_eval, s_rl)
    ece_rl, brier_rl = ece(y_eval, s_rl)

    # --- Splink pada same eval set (ref dari outputs/eval_full.json) ---
    splink_eval = json.loads(SPLINK_EVAL.read_text())
    s_eval_splink = s_splink[eval_mask]
    y_eval_same = y[eval_mask]
    pr_sp, roc_sp = pr_auc_roc(y_eval_same, s_eval_splink)
    at_k_sp = pr_recall_at_k(y_eval_same, s_eval_splink)
    ece_sp, brier_sp = ece(y_eval_same, s_eval_splink)

    report = {
        "note": (
            "Gold pasangan berasal dari kandidat Splink sendiri (kelebihan Splink). "
            "Keduanya dinilai pada 690 pasangan eval yang sama untuk perbandingan metrik."
        ),
        "n_eval": int(eval_mask.sum()),
        "positives_eval": int(y_eval.sum()),
        "negatives_eval": int(int(len(y_eval)) - int(y_eval.sum())),
        "splink": {
            "pr_auc": pr_sp,
            "roc_auc": roc_sp,
            "ece": ece_sp,
            "brier": brier_sp,
            "precision_recall_at_k": at_k_sp,
        },
        "recordlinkage_logreg": {
            "model": "recordlinkage index-free feature vector + sklearn LogisticRegression (class_weight=balanced)",
            "features": list(X.columns),
            "n_train": int(train_mask.sum()),
            "n_eval": int(eval_mask.sum()),
            "pr_auc": pr_rl,
            "roc_auc": roc_rl,
            "ece": ece_rl,
            "brier": brier_rl,
            "precision_recall_at_k": at_k_rl,
            "coefficients": dict(zip(X.columns, clf.coef_[0].tolist())),
            "intercept": float(clf.intercept_[0]),
        },
    }
    OUT.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print("=== MODEL LAIN vs SPLINK (eval 690 pasangan, split yang sama) ===")
    print(f"{'metrik':20s} {'splink':>12s} {'recordlinkage+LR':>16s} {'selisih':>10s}")
    for name, sp, rl in [
        ("PR-AUC", pr_sp, pr_rl),
        ("ROC-AUC", roc_sp, roc_rl),
        ("ECE", ece_sp, ece_rl),
        ("Brier", brier_sp, brier_rl),
    ]:
        diff = (rl - sp) if (sp is not None and rl is not None) else None
        print(f"{name:20s} {sp if sp is not None else 'n/a':>12} {rl if rl is not None else 'n/a':>16} {diff if diff is not None else 'n/a':>10}")
    print("\nPrecision@k / Recall@k:")
    for k in ("k=100", "k=500", "k=1000"):
        sp = at_k_sp[k]; rl = at_k_rl[k]
        print(f"  {k}: Splink prec={sp['precision_at_k']:.3f} rec={sp['recall_at_k']:.3f} | "
              f"RL+LR prec={rl['precision_at_k']:.3f} rec={rl['recall_at_k']:.3f}")
    print("\nKoefisien LR (fitur teratas):")
    coef = sorted(zip(X.columns, clf.coef_[0]), key=lambda t: -abs(t[1]))
    for col, c in coef[:10]:
        print(f"  {col:28s} {c:+.4f}")
    print(f"\nSimpan: {OUT}")


if __name__ == "__main__":
    main()
