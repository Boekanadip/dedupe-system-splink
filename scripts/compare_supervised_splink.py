from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score
from sklearn.calibration import CalibratedClassifierCV

ROOT = Path(__file__).resolve().parents[1]
PRED = ROOT / "outputs/splink_predictions.parquet"
GOLD = ROOT / "data/labels/gold_labels.csv"
OUT = ROOT / "outputs/supervised_on_splink.json"
SPLINK_EVAL = ROOT / "outputs/eval_full.json"


def pair_split(pair_key: str) -> str:
    bucket = int(hashlib.sha256(f"gold-label-v1:{pair_key}".encode()).hexdigest()[:8], 16) % 10
    return "eval" if bucket < 2 else "train"


def agree_float(series):
    return series.map({"True": 1.0, True: 1.0, "False": 0.0, False: 0.0, 1: 1.0, 0: 0.0, "1": 1.0, "0": 0.0}).fillna(0.0).astype(float)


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
    # load gold
    gold = pd.read_csv(GOLD)
    gold = gold[gold["label"].isin(["match", "no_match"])].copy()
    gold["is_positive"] = (gold["label"] == "match").astype(int)
    gold["split"] = [pair_split(f"{l}|{r}") for l, r in zip(gold.record_id_l, gold.record_id_r)]

    # load predictions and merge onto gold
    pred_cols = [
        "record_id_l", "record_id_r", "match_probability",
        "gamma_name", "gamma_contact", "gamma_location", "gamma_dob",
        "decision", "match_weight",
    ]
    pred = pd.read_parquet(PRED, columns=pred_cols)
    merged = pred.merge(gold, on=["record_id_l", "record_id_r"], how="inner", suffixes=("", "_gold"))

    y = merged["is_positive"].to_numpy()
    s_splink = merged["match_probability"].to_numpy()
    split = merged["split"].to_numpy()

    train_mask = split == "train"
    eval_mask = split == "eval"

    X_train = X_eval = None
    if train_mask.any() and eval_mask.any():
        # features: gamma_* (treat as numeric indices) + agree_* from gold
        X_train = pd.DataFrame({
            "gamma_name": merged.loc[train_mask, "gamma_name"].astype(float),
            "gamma_contact": merged.loc[train_mask, "gamma_contact"].astype(float),
            "gamma_location": merged.loc[train_mask, "gamma_location"].astype(float),
            "gamma_dob": merged.loc[train_mask, "gamma_dob"].astype(float),
            "agree_email": agree_float(merged.loc[train_mask, "agree_email"]),
            "agree_phone": agree_float(merged.loc[train_mask, "agree_phone"]),
            "agree_dob": agree_float(merged.loc[train_mask, "agree_dob"]),
            "agree_name": agree_float(merged.loc[train_mask, "agree_name"]),
            "agree_city": agree_float(merged.loc[train_mask, "agree_city"]),
        })
        X_eval = pd.DataFrame({
            "gamma_name": merged.loc[eval_mask, "gamma_name"].astype(float),
            "gamma_contact": merged.loc[eval_mask, "gamma_contact"].astype(float),
            "gamma_location": merged.loc[eval_mask, "gamma_location"].astype(float),
            "gamma_dob": merged.loc[eval_mask, "gamma_dob"].astype(float),
            "agree_email": agree_float(merged.loc[eval_mask, "agree_email"]),
            "agree_phone": agree_float(merged.loc[eval_mask, "agree_phone"]),
            "agree_dob": agree_float(merged.loc[eval_mask, "agree_dob"]),
            "agree_name": agree_float(merged.loc[eval_mask, "agree_name"]),
            "agree_city": agree_float(merged.loc[eval_mask, "agree_city"]),
        })

        y_train = y[train_mask]
        # train LR
        clf = LogisticRegression(max_iter=1000, class_weight="balanced")
        clf.fit(X_train, y_train)

        # predict prob on eval
        s_lr = clf.predict_proba(X_eval)[:, 1]

        # calibration (Platt scaling via CalibratedClassifierCV with cv='prefit' essentially does nothing;
        # we just use raw LR prob; optionally we can fit isotonic or Platt but keep simple)
        # We'll just use raw LR prob for now.

        pr_lr, roc_lr = pr_auc_roc(y[eval_mask], s_lr)
        at_k_lr = pr_recall_at_k(y[eval_mask], s_lr)
        ece_lr, brier_lr = ece(y[eval_mask], s_lr)

        # also try calibrated version (Platt)
        try:
            cal = CalibratedClassifierCV(clf, method="platt", cv=3)
            cal.fit(X_train, y_train)
            s_cal = cal.predict_proba(X_eval)[:, 1]
            pr_cal, roc_cal = pr_auc_roc(y[eval_mask], s_cal)
            ece_cal, brier_cal = ece(y[eval_mask], s_cal)
        except Exception as e:
            s_cal, pr_cal, roc_cal, ece_cal, brier_cal = None, None, None, None, None
            print(f"Calibration failed: {e}")

        # read splink eval metrics
        splink = json.loads(SPLINK_EVAL.read_text())
        s_eval_splink = splink["overall_eval"]["pr_auc"]  # not needed; we have from earlier
        # actually we need the real splink eval metrics from that file:
        # PR-AUC 0.961828, ROC-AUC 0.978300, ECE 0.059622, Brier 0.060189
        # we'll load those directly

    else:
        pr_lr, roc_lr, ece_lr, brier_lr = None, None, None, None
        at_k_lr = {}
        pr_cal, roc_cal, ece_cal, brier_cal = None, None, None, None
        splink_pr, splink_roc, splink_ece, splink_brier = None, None, None, None

    # read splink baseline from eval_full.json
    baseline = json.loads(SPLINK_EVAL.read_text())
    splink_pr = baseline["overall_eval"]["pr_auc"]
    splink_roc = baseline["overall_eval"]["roc_auc"]
    splink_ece = baseline["calibration"]["ece"]
    splink_brier = baseline["calibration"]["brier"]

    report = {
        "note": (
            "Supervised model (Logistic Regression) trained on Splink gamma + agree features "
            "from gold labels, evaluated on the same 690-pair eval split. "
            "Gold split deterministic 80/20 via pair_split."
        ),
        "n_eval": int(eval_mask.sum()) if eval_mask is not None and eval_mask.any() else None,
        "positives_eval": int(y[eval_mask].sum()) if eval_mask is not None and eval_mask.any() else None,
        "splink_baseline": {
            "pr_auc": splink_pr,
            "roc_auc": splink_roc,
            "ece": splink_ece,
            "brier": splink_brier,
        },
        "supervised_lr": None,
    }

    if X_eval is not None and eval_mask is not None and eval_mask.any():
        # compute metrics
        pr_lr, roc_lr = pr_auc_roc(y[eval_mask], s_lr)
        at_k_lr = pr_recall_at_k(y[eval_mask], s_lr)
        ece_lr, brier_lr = ece(y[eval_mask], s_lr)

        report["supervised_lr"] = {
            "model": "Logistic Regression on gamma_name/contact/location/dob + agree_email/phone/dob/name/city",
            "features_used": list(X_eval.columns),
            "n_train": int(train_mask.sum()) if train_mask is not None else None,
            "n_eval": int(eval_mask.sum()),
            "pr_auc": pr_lr,
            "roc_auc": roc_lr,
            "ece": ece_lr,
            "brier": brier_lr,
            "precision_recall_at_k": at_k_lr,
        }

        if pr_cal is not None:
            report["supervised_lr"]["calibrated"] = {
                "platt": {"pr_auc": pr_cal, "roc_auc": roc_cal, "ece": ece_cal, "brier": brier_cal},
            }

    # diff vs baseline
    if report["supervised_lr"]:
        lr = report["supervised_lr"]
        report["diff_vs_splink"] = {
            "pr_auc_delta": lr["pr_auc"] - splink_pr if lr["pr_auc"] is not None and splink_pr is not None else None,
            "roc_auc_delta": lr["roc_auc"] - splink_roc if lr["roc_auc"] is not None and splink_roc is not None else None,
            "ece_delta": lr["ece"] - splink_ece if lr["ece"] is not None and splink_ece is not None else None,
            "brier_delta": lr["brier"] - splink_brier if lr["brier"] is not None and splink_brier is not None else None,
        }

    OUT.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print("=== SUPERVISED LR ON TOP OF SPLINK FEATURES ===")
    print(f"Gold eval n: {report['n_eval']} (pos={report['positives_eval']})")
    print()
    print("-- Baseline Splink --")
    print(f"PR-AUC : {splink_pr:.6f}")
    print(f"ROC-AUC: {splink_roc:.6f}")
    print(f"ECE    : {splink_ece:.6f}")
    print(f"Brier  : {splink_brier:.6f}")
    print()
    print("-- Supervised LR --")
    if report["supervised_lr"]:
        lr = report["supervised_lr"]
        print(f"PR-AUC : {lr['pr_auc']:.6f}")
        print(f"ROC-AUC: {lr['roc_auc']:.6f}")
        print(f"ECE    : {lr['ece']:.6f}")
        print(f"Brier  : {lr['brier']:.6f}")
        print(f"Features: {lr['features_used']}")
        for k, v in lr["precision_recall_at_k"].items():
            print(f"  {k}: precision={v['precision_at_k']:.4f} recall={v['recall_at_k']:.4f} (tp={v['tp']}/{v['k_eff']})")
        if "calibrated" in lr:
            print(f"Calibrated (Platt): PR-AUC={lr['calibrated']['platt']['pr_auc']:.6f} "
                  f"ROC-AUC={lr['calibrated']['platt']['roc_auc']:.6f} "
                  f"ECE={lr['calibrated']['platt']['ece']:.6f}")
    print()
    print("-- Diff vs Splink --")
    if report.get("diff_vs_splink"):
        d = report["diff_vs_splink"]
        print(f"PR-AUC delta: {d['pr_auc_delta']:.6f}")
        print(f"ROC-AUC delta: {d['roc_auc_delta']:.6f}")
        print(f"ECE delta: {d['ece_delta']:.6f}")
        print(f"Brier delta: {d['brier_delta']:.6f}")
    print(f"\nTersimpan: {OUT}")


if __name__ == "__main__":
    main()
