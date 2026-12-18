from __future__ import annotations
import argparse
import hashlib
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import (
    average_precision_score,
    brier_score_loss,
    roc_auc_score,
)

ROOT = Path(__file__).resolve().parents[1]
PRED = ROOT / "outputs/splink_predictions.parquet"
GOLD = ROOT / "data/labels/gold_labels.csv"
MODEL_LATEST = ROOT / "models/latest.json"
OUT = ROOT / "outputs/eval_full.json"
DRIFT_BASE = ROOT / "outputs/drift_baseline.json"
DRIFT_REPORT = ROOT / "outputs/drift_report.json"
HIST = ROOT / "outputs/eval_history.jsonl"
BASELINE_PRED = ROOT / "outputs/splink_predictions_sample.parquet"
RAW_SCORE = "match_probability"
SCORE = "_score"


def pair_split(pair_key: str) -> str:
    bucket = int(hashlib.sha256(f"gold-label-v1:{pair_key}".encode()).hexdigest()[:8], 16) % 10
    return "eval" if bucket < 2 else "train"


def load_eval_split():
    gold = pd.read_csv(GOLD)
    gold = gold[gold["label"].isin(["match", "no_match"])].copy()
    gold["is_positive"] = (gold["label"] == "match").astype(int)
    gold["split"] = [pair_split(f"{l}|{r}") for l, r in zip(gold.record_id_l, gold.record_id_r)]
    pred_cols = [
        "record_id_l", "record_id_r", RAW_SCORE, "decision", "match_weight",
        "gamma_name", "gamma_contact", "gamma_location", "gamma_dob",
    ]
    pred = pd.read_parquet(PRED, columns=pred_cols)
    merged = pred.merge(
        gold, on=["record_id_l", "record_id_r"], how="inner", suffixes=("_pred", "_gold")
    )
    merged[SCORE] = merged[f"{RAW_SCORE}_pred"] if f"{RAW_SCORE}_pred" in merged.columns else merged[RAW_SCORE]
    return merged[merged["split"] == "eval"].copy(), merged, gold


def aucs(y, score):
    y = np.asarray(y)
    if len(np.unique(y)) < 2:
        return {"roc_auc": None, "pr_auc": None, "note": "only one class"}
    return {
        "roc_auc": float(roc_auc_score(y, score)),
        "pr_auc": float(average_precision_score(y, score)),
    }


def precision_recall_at_k(df, ks):
    d = df.sort_values(SCORE, ascending=False).reset_index(drop=True)
    y = d["is_positive"].to_numpy()
    total_pos = int(y.sum())
    out = {}
    for k in ks:
        top = y[: min(k, len(y))]
        tp = int(top.sum())
        out[f"k={k}"] = {
            "precision_at_k": float(tp / len(top)) if len(top) else 0.0,
            "recall_at_k": float(tp / total_pos) if total_pos else 0.0,
            "tp": tp, "k_eff": int(len(top)), "total_pos_eval": total_pos,
        }
    return out


def ece_calibration(df, n_bins=10):
    d = df.copy()
    bins = np.linspace(0.0, 1.0, n_bins + 1)
    d["bin"] = pd.cut(d[SCORE], bins=bins, include_lowest=True)
    rows, ece, total = [], 0.0, len(d)
    for b, g in d.groupby("bin", observed=True):
        n = len(g)
        conf = float(g[SCORE].mean())
        obs = float(g["is_positive"].mean())
        gap = abs(obs - conf)
        ece += (n / total) * gap if total else 0.0
        rows.append({"bin": str(b), "n": int(n), "mean_prob": conf, "observed_match_rate": obs, "gap": gap})
    brier = float(brier_score_loss(d["is_positive"], d[SCORE])) if len(d) else None
    return {"ece": float(ece), "brier": brier, "bins": rows}


def segment_auc(df, col, min_n=20, min_pos=5, min_neg=5):
    out = {}
    for val, g in df.groupby(col, dropna=False):
        y = g["is_positive"].to_numpy()
        pos, neg = int(y.sum()), int(len(y) - y.sum())
        entry = {"n": int(len(g)), "positives": pos, "negatives": neg}
        if len(g) >= min_n and pos >= min_pos and neg >= min_neg:
            entry.update(aucs(y, g[SCORE].to_numpy()))
            cal = ece_calibration(g, n_bins=5)
            entry["ece"] = cal["ece"]
            entry["brier"] = cal["brier"]
        else:
            entry.update({"roc_auc": None, "pr_auc": None, "ece": None, "note": "insufficient class support"})
        out[str(val)] = entry
    return out


def bootstrap(df, n=200, seed=42):
    rng = np.random.default_rng(seed)
    y = df["is_positive"].to_numpy()
    s = df[SCORE].to_numpy()
    rocs, prs = [], []
    for _ in range(n):
        idx = rng.integers(0, len(y), size=len(y))
        yy, ss = y[idx], s[idx]
        if len(np.unique(yy)) < 2:
            continue
        rocs.append(roc_auc_score(yy, ss))
        prs.append(average_precision_score(yy, ss))

    def summ(arr):
        a = np.asarray(arr)
        return {
            "mean": float(a.mean()), "std": float(a.std(ddof=1)),
            "ci95_lo": float(np.quantile(a, 0.025)), "ci95_hi": float(np.quantile(a, 0.975)),
            "n": int(len(a)),
        }

    return {"roc_auc": summ(rocs), "pr_auc": summ(prs), "bootstrap_n": n, "seed": seed}


def gamma_bf(model):
    """gamma value -> bayes factor m/u per comparison (null -> 1)."""
    prior = model["probability_two_random_records_match"]
    prior_odds = prior / (1 - prior)
    out = {}
    for c in model.get("comparisons", []):
        name = c["output_column_name"]
        levels = c.get("comparison_levels", [])
        non_null = [lv for lv in levels if not lv.get("is_null_level", False)]
        n = len(non_null)
        mapping = {-1: {"bf": 1.0, "label": "null"}}
        for rank, lv in enumerate(non_null):
            gamma = n - 1 - rank
            m, u = lv.get("m_probability"), lv.get("u_probability")
            bf = 1.0 if (m is None or u is None or u <= 0) else float(m / u)
            mapping[gamma] = {
                "bf": bf, "m": m, "u": u,
                "label": lv.get("label_for_charts"),
                "sql": lv.get("sql_condition", "")[:60],
            }
        out[name] = {"mapping": mapping, "n_non_null": n}
    return out, prior_odds


def score_from_gammas(df, bfmap, prior_odds):
    log_odds = np.full(len(df), math.log(prior_odds))
    for comp, info in bfmap.items():
        col = f"gamma_{comp}"
        if col not in df.columns:
            continue
        vals = df[col].to_numpy()
        bfs = np.ones(len(df))
        for gamma, rec in info["mapping"].items():
            bfs[vals == gamma] = rec["bf"]
        bfs = np.where((bfs > 0) & np.isfinite(bfs), bfs, 1.0)
        log_odds += np.log(bfs)
    odds = np.exp(np.clip(log_odds, -500, 500))
    return odds / (1 + odds)


def permutation_importance(df_eval, bfmap, prior_odds, base_pr, n_repeats=10, seed=42):
    rng = np.random.default_rng(seed)
    y = df_eval["is_positive"].to_numpy()
    res = {}
    for comp in bfmap:
        col = f"gamma_{comp}"
        drops = []
        for _ in range(n_repeats):
            d = df_eval.copy()
            d[col] = rng.permutation(d[col].to_numpy())
            scores = score_from_gammas(d, bfmap, prior_odds)
            drops.append(base_pr - float(average_precision_score(y, scores)))
        a = np.asarray(drops)
        res[col] = {
            "mean_pr_auc_drop": float(a.mean()),
            "std": float(a.std(ddof=1)) if len(a) > 1 else 0.0,
            "n_repeats": n_repeats,
        }
    return dict(sorted(res.items(), key=lambda kv: kv[1]["mean_pr_auc_drop"], reverse=True))


def drift_report(current, baseline):
    feats = ["gamma_name", "gamma_contact", "gamma_location", "gamma_dob", RAW_SCORE]
    report = {}
    for col in feats:
        cur = current[col].dropna()
        base = baseline[col].dropna()
        if col == RAW_SCORE:
            bins = np.linspace(0, 1, 11)
            cur_counts, _ = np.histogram(cur, bins=bins)
            base_counts, _ = np.histogram(base, bins=bins)
            c_mean, b_mean = float(cur.mean()), float(base.mean())
        else:
            cats = sorted(set(cur.unique().tolist()) | set(base.unique().tolist()))
            cur_counts = np.array([(cur == c).sum() for c in cats])
            base_counts = np.array([(base == c).sum() for c in cats])
            c_mean, b_mean = float(cur.mean()), float(base.mean())
        cp = np.clip(cur_counts / cur_counts.sum() if cur_counts.sum() else cur_counts, 1e-6, 1)
        bp = np.clip(base_counts / base_counts.sum() if base_counts.sum() else base_counts, 1e-6, 1)
        cp, bp = cp / cp.sum(), bp / bp.sum()
        psi = float(np.sum((cp - bp) * np.log(cp / bp)))
        report[col] = {
            "psi": psi, "mean_current": c_mean, "mean_baseline": b_mean,
            "mean_shift": c_mean - b_mean,
            "status": "DRIFT" if psi > 0.2 else ("WARN" if psi > 0.1 else "OK"),
        }
    overall = "DRIFT" if any(v["status"] == "DRIFT" for v in report.values()) else (
        "WARN" if any(v["status"] == "WARN" for v in report.values()) else "OK"
    )
    return {
        "overall": overall, "features": report,
        "n_current": int(len(current)), "n_baseline": int(len(baseline)),
        "note": "baseline = outputs/splink_predictions_sample.parquet (run lama) vs predictions aktif",
    }


def save_baseline(current):
    stats = {}
    for col in ["gamma_name", "gamma_contact", "gamma_location", "gamma_dob", RAW_SCORE]:
        s = current[col].dropna()
        stats[col] = {"mean": float(s.mean()), "std": float(s.std()), "n": int(len(s))}
    DRIFT_BASE.write_text(
        json.dumps({"created_from": "current_run", "n": int(len(current)), "stats": stats}, indent=2),
        encoding="utf-8",
    )


def retrain_decision(summary, prev):
    reasons = []
    ev = summary["overall_eval"]
    pr, roc = ev.get("pr_auc"), ev.get("roc_auc")
    ece = summary["calibration"]["ece"]
    if pr is not None and pr < 0.90:
        reasons.append(f"PR-AUC rendah ({pr:.4f} < 0.90)")
    if roc is not None and roc < 0.95:
        reasons.append(f"ROC-AUC rendah ({roc:.4f} < 0.95)")
    if ece is not None and ece > 0.05:
        reasons.append(f"ECE tinggi ({ece:.4f} > 0.05) -> kalibrasi buruk")
    if prev:
        last = prev[-1]
        if pr is not None and last.get("pr_auc") is not None and last["pr_auc"] - pr >= 0.02:
            reasons.append(f"PR-AUC turun >=0.02 vs run terakhir ({last['pr_auc']:.4f} -> {pr:.4f})")
        try:
            fb_n = len(pd.read_csv(ROOT / "data/labels/feedback.csv"))
            delta = fb_n - last.get("feedback_rows", 0)
            if delta >= 100:
                reasons.append(f"label/feedback baru sejak run terakhir: +{delta} (>=100)")
        except Exception:
            pass
    return {"decision": "RETRAIN" if reasons else "TETAP", "reasons": reasons}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--drift", action="store_true")
    ap.add_argument("--bootstrap-n", type=int, default=200)
    args = ap.parse_args()

    eval_df, merged, gold = load_eval_split()
    y = eval_df["is_positive"].to_numpy()
    s = eval_df[SCORE].to_numpy()

    overall = aucs(y, s)
    overall.update({
        "n_eval": int(len(eval_df)), "positives": int(y.sum()),
        "negatives": int(len(y) - y.sum()),
    })
    at_k = precision_recall_at_k(eval_df, [100, 500, 1000])
    cal = ece_calibration(eval_df, 10)
    stab = bootstrap(eval_df, n=args.bootstrap_n, seed=42)
    by_stratum = segment_auc(eval_df, "stratum")
    by_segment = {
        flag: segment_auc(eval_df, flag)
        for flag in ["agree_email", "agree_phone", "agree_dob", "agree_name", "agree_city"]
        if flag in eval_df.columns
    }

    model = json.loads((Path(json.loads(MODEL_LATEST.read_text())["path"]) / "model.json").read_text())
    bfmap, prior_odds = gamma_bf(model)
    recomp = score_from_gammas(eval_df, bfmap, prior_odds)
    corr = float(np.corrcoef(recomp, s)[0, 1]) if len(s) > 1 else None
    base_pr = float(average_precision_score(y, recomp)) if len(np.unique(y)) > 1 else None
    perm = permutation_importance(eval_df, bfmap, prior_odds, base_pr) if base_pr is not None else {}

    drift = None
    if args.drift:
        cur = pd.read_parquet(PRED, columns=["gamma_name", "gamma_contact", "gamma_location", "gamma_dob", RAW_SCORE])
        if BASELINE_PRED.exists():
            base = pd.read_parquet(BASELINE_PRED, columns=["gamma_name", "gamma_contact", "gamma_location", "gamma_dob", RAW_SCORE])
            drift = drift_report(cur, base)
        else:
            drift = {"overall": "BASELINE_SAVED", "note": "baseline pertama disimpan"}
        save_baseline(cur)
        DRIFT_REPORT.write_text(json.dumps(drift, indent=2), encoding="utf-8")

    prev = []
    if HIST.exists():
        for line in HIST.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    prev.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    fb_rows = 0
    try:
        fb_rows = len(pd.read_csv(ROOT / "data/labels/feedback.csv"))
    except Exception:
        pass

    summary = {
        "model_version": json.loads(MODEL_LATEST.read_text()).get("version"),
        "gold_total": int(len(gold)),
        "gold_eval_n": int(len(eval_df)),
        "gold_train_n": int(len(merged) - len(eval_df)),
        "overall_eval": overall,
        "precision_recall_at_k": at_k,
        "calibration": {"ece": cal["ece"], "brier": cal["brier"], "n_bins": 10, "bins": cal["bins"]},
        "stability_bootstrap": stab,
        "per_stratum": by_stratum,
        "per_segment_agreement": by_segment,
        "permutation_importance": {
            "note": "delta PR-AUC saat satu gamma diacak; skor dihitung ulang dari m/u model.json (tanpa retrain)",
            "recompute_score_corr_with_original": corr,
            "base_pr_auc_recomputed": base_pr,
            "importances": perm,
        },
        "drift": drift,
    }
    summary["retrain_decision"] = retrain_decision(summary, prev)
    OUT.write_text(json.dumps(summary, indent=2, default=str), encoding="utf-8")

    with open(HIST, "a", encoding="utf-8") as f:
        f.write(json.dumps({
            "ts": pd.Timestamp.utcnow().isoformat(),
            "model_version": summary["model_version"],
            "pr_auc": overall.get("pr_auc"), "roc_auc": overall.get("roc_auc"),
            "ece": cal["ece"], "brier": cal["brier"], "feedback_rows": fb_rows,
            "decision": summary["retrain_decision"]["decision"],
        }) + "\n")

    print("=== EVALUASI MODEL (split eval deterministik 80/20) ===")
    print(f"Model : {summary['model_version']}")
    print(f"Gold  : {summary['gold_total']} | eval={summary['gold_eval_n']} (pos={overall['positives']}, neg={overall['negatives']}) | train={summary['gold_train_n']}")
    print("\n-- Metrik utama --")
    print(f"PR-AUC : {overall.get('pr_auc'):.6f}")
    print(f"ROC-AUC: {overall.get('roc_auc'):.6f}")
    print("\n-- Precision@k / Recall@k --")
    for k, v in at_k.items():
        print(f"  {k}: precision={v['precision_at_k']:.4f} recall={v['recall_at_k']:.4f} (tp={v['tp']}/{v['k_eff']}, total_pos={v['total_pos_eval']})")
    print("\n-- Kalibrasi --")
    print(f"ECE(10-bin)={cal['ece']:.6f} | Brier={cal['brier']:.6f}")
    for b in cal["bins"]:
        if b["n"]:
            print(f"  {b['bin']}: n={b['n']} mean_p={b['mean_prob']:.4f} observed={b['observed_match_rate']:.4f} gap={b['gap']:.4f}")
    print("\n-- Stabilitas bootstrap --")
    for name in ("pr_auc", "roc_auc"):
        v = stab[name]
        print(f"  {name}: mean={v['mean']:.6f} std={v['std']:.6f} CI95=[{v['ci95_lo']:.6f}, {v['ci95_hi']:.6f}] (n={v['n']})")
    print("\n-- Per-stratum --")
    for k, v in by_stratum.items():
        if v.get("pr_auc") is not None:
            print(f"  {k}: n={v['n']} pos={v['positives']} neg={v['negatives']} PR-AUC={v['pr_auc']:.4f} ROC-AUC={v['roc_auc']:.4f} ECE={v['ece']:.4f}")
        else:
            print(f"  {k}: n={v['n']} pos={v['positives']} neg={v['negatives']} (kelas kurang)")
    print("\n-- Per-agreement --")
    for flag, segs in by_segment.items():
        for k, v in segs.items():
            if v.get("pr_auc") is not None:
                print(f"  {flag}={k}: n={v['n']} pos={v['positives']} neg={v['negatives']} PR-AUC={v['pr_auc']:.4f} ROC-AUC={v['roc_auc']:.4f} ECE={v['ece']:.4f}")
    print("\n-- Permutation importance (delta PR-AUC) --")
    print(f"  korelasi skor-ulang vs asli={corr:.4f} | base PR-AUC (recomputed)={base_pr:.6f}")
    for k, v in perm.items():
        print(f"  {k}: drop={v['mean_pr_auc_drop']:.6f} std={v['std']:.6f}")
    print("\n-- Drift --")
    if drift:
        print(f"  status: {drift.get('overall')} ({drift.get('note','')})")
        for k, v in drift.get("features", {}).items():
            print(f"  {k}: PSI={v['psi']:.6f} status={v['status']} mean_cur={v['mean_current']:.4f} mean_base={v['mean_baseline']:.4f}")
    print("\n-- Keputusan retrain --")
    d = summary["retrain_decision"]
    print(f"  {d['decision']}")
    for r in d["reasons"]:
        print(f"  - {r}")
    if not d["reasons"]:
        print("  - tidak ada pemicu (AUC/kalibrasi stabil, feedback baru <100)")
    print(f"\nTersimpan: {OUT}")
    if drift:
        print(f"Tersimpan: {DRIFT_REPORT}")
    print(f"History: {HIST}")


if __name__ == "__main__":
    main()
