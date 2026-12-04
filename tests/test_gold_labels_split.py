"""Aturan split gold label: deterministik dan konsisten antar modul."""

import api.app as nexus_api
from src.labels import pair_split


def test_pair_key_is_order_independent():
    assert nexus_api._pair_key("b", "a") == "a|b"
    assert nexus_api._pair_key("a", "b") == "a|b"


def test_split_is_deterministic_and_matches_between_modules():
    for left, right in [("r1", "r2"), ("r9", "r3"), ("rec_1", "rec_2")]:
        key = nexus_api._pair_key(left, right)
        assert nexus_api._label_split(key)[0] == pair_split(key)


def test_manual_split_override_wins():
    assert nexus_api._label_split("a|b", "eval") == ("eval", "manual")
    assert nexus_api._label_split("a|b", "train") == ("train", "manual")


def test_split_is_roughly_eighty_twenty():
    splits = [nexus_api._label_split(f"pair-{i}")[0] for i in range(2000)]
    eval_rate = splits.count("eval") / len(splits)
    assert 0.15 < eval_rate < 0.25


def test_review_decision_never_becomes_gold():
    assert nexus_api._save_gold_label({
        "record_id_l": "a",
        "record_id_r": "b",
        "decision": "REVIEW",
    }) is None
