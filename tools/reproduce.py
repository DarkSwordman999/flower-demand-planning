"""Recompute published point metrics on the exact archived cashier dataset.

No download, installation, model retraining, or external/production calls.
Frozen ML metrics are checked against the committed report, not re-trained.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import platform
import sys
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "research" / "integration"))
REFERENCE = ROOT / "research/docs/results/cashier-integrated-comparison.json"
FROZEN = ROOT / "research/docs/results/retail-cashier-cutflowers.json"
SOURCE_HASH = "eeedb99ae728600c8e301f7fb33339d52228f8941681eb39ca01ac115e680600"
TOLERANCES = {"wape": 0.0005, "bias": 0.0005, "mae": 0.15, "rmse": 0.25}


def compare_metrics(measured: dict, expected: dict) -> list[str]:
    differences = []
    if measured.get("n") != expected.get("n"):
        differences.append("forecast row count differs")
    for field, tolerance in TOLERANCES.items():
        try:
            a,b = float(measured[field]), float(expected[field])
        except (KeyError, ValueError, TypeError):
            differences.append(f"{field}: missing or invalid metric")
            continue
        if not abs(a-b) <= tolerance:
            differences.append(f"{field}: {a} differs from {b} by more than {tolerance}")
    return differences


def reproduce(source: Path) -> dict:
    if not source.is_file():
        raise ValueError("Provide the original CashierData.csv; no automatic download is performed.")
    if hashlib.sha256(source.read_bytes()).hexdigest() != SOURCE_HASH:
        raise ValueError("Source SHA256 differs from the published dataset; refusing to run.")
    from compare_cashier import compare
    import numpy
    import pandas
    import statsmodels
    expected = json.loads(REFERENCE.read_text(encoding="utf-8"))
    frozen = json.loads(FROZEN.read_text(encoding="utf-8"))
    start = time.perf_counter()
    result = compare(source, FROZEN)
    errors = []
    if result["source_sha256"] != expected["source_sha256"] or result["test"]["unique_target_dates"] != expected["test"]["unique_target_dates"]:
        errors.append("source/cohort reference differs")
    references = {
        "main_statistical": expected["test"]["main_statistical"],
        "basic_moving_average": expected["test"]["basic_moving_average"],
        "seasonal_last": frozen["test"]["seasonal"],
    }
    for name, reference in references.items():
        errors.extend(f"{name}: {err}" for err in compare_metrics(result["test"][name], reference))
    if result["test"]["frozen_ml"] != expected["test"]["frozen_ml"]:
        errors.append("frozen ML record differs from integrated reference")
    try:
        revision = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
        commit = revision.stdout.strip() if revision.returncode == 0 else None
    except OSError:
        commit = None
    result["verification"] = {
        "commit": commit,
        "code_sha256": {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
                        for path in (ROOT/"tools/reproduce.py", ROOT/"research/integration/compare_cashier.py",
                                     ROOT/"backend/floraplan/services/forecasting.py", ROOT/"backend/floraplan/services/tsmodels.py")},
        "status": "pass" if not errors else "fail", "errors": errors,
        "recomputed": list(references), "not_retrained": ["frozen_ml"],
        "reference_sha256": hashlib.sha256(REFERENCE.read_bytes()).hexdigest(),
        "frozen_report_sha256": hashlib.sha256(FROZEN.read_bytes()).hexdigest(),
        "tolerance": TOLERANCES,
        "versions": {"python": platform.python_version(), "numpy": numpy.__version__,
                     "pandas": pandas.__version__, "statsmodels": statsmodels.__version__},
        "elapsed_seconds": round(time.perf_counter()-start, 3),
    }
    return result


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", type=Path, required=True, help="Local original CashierData.csv")
    p.add_argument("--output", type=Path, help="Optional JSON report outside the Git tree")
    args = p.parse_args()
    try:
        result = reproduce(args.source)
    except (OSError, ValueError, ImportError) as exc:
        print(f"Reproduction refused: {exc}", file=sys.stderr)
        return 2
    text = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False)
    if args.output:
        # Never overwrite original dataset or a tracked reference report.
        if args.output.resolve() in (args.source.resolve(), REFERENCE.resolve(), FROZEN.resolve()):
            p.error("Output must not overwrite source or reference")
        args.output.write_text(text+"\n", encoding="utf-8")
    print(text)
    return 0 if result["verification"]["status"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
