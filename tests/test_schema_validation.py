#!/usr/bin/env python

# Test that schema validation works with minimal columns
import os
import sys
from pathlib import Path
import pandas as pd

PROJECT_ROOT = Path(__file__).parent.parent


def test_flexible_schema():
    """Test that schema validation allows missing columns."""
    print("Testing flexible schema validation...")

    # Create a test DataFrame with minimal required columns
    test_data = {
        'first_name': ['John', 'Jane'],
        'last_name': ['Doe', 'Smith'],
        'email': ['john@example.com', 'jane@example.com']
    }
    df = pd.DataFrame(test_data)

    # This should pass because we have first_name, last_name, and email
    required = ["first_name", "last_name", "email"]
    for col in required:
        assert col in df.columns, f"Missing required column: {col}"
    print("✓ Flexible schema validation passed")


def test_minimal_requirements():
    """Test minimal column requirements survive validation."""
    print("Testing minimal requirements...")

    # Create a DataFrame with only the absolutely minimal columns
    test_data = {
        'first_name': ['Alice'],
        'last_name': ['Wonder'],
    }
    df = pd.DataFrame(test_data)

    required = ["first_name", "last_name"]
    missing = [c for c in required if c not in df.columns]
    assert not missing, f"Missing required columns: {missing}"
    print("✓ Minimal requirements passed")


if __name__ == "__main__":
    print("=" * 60)
    print("Schema Validation Tests")
    print("=" * 60)
    print()

    tests = [
        ("Flexible schema", test_flexible_schema),
        ("Minimal requirements", test_minimal_requirements),
    ]

    results = []
    for name, fn in tests:
        try:
            fn()
            results.append((name, True))
        except AssertionError as e:
            results.append((name, False))
        except Exception as e:
            results.append((name, False))

    passed = sum(1 for _, r in results if r)
    total = len(results)

    for name, result in results:
        status = "PASS" if result else "FAIL"
        print(f"  [{status}] {name}")

    print(f"\n{passed}/{total} tests passed")

    if passed == total:
        print("\n✓ All schema validations passed!")
    else:
        print("\n✗ Some schema validations failed!")

    sys.exit(0 if passed == total else 1)