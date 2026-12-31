# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Train the early weld defect prediction models.

Two kinds of model are trained with scikit-learn and the Intel Extension for
Scikit-learn:

  * a gas check (a small RandomForestClassifier) that scores the idle readings
    before ignition for porosity risk;
  * one RandomForestClassifier for each checkpoint in the weld, which predicts
    the defect class that the finished weld will have.

Whole welding sessions are held out for evaluation. The sessions of the welds
in the simulation-data folder are never used for training.
"""

import argparse
import csv
import datetime
import json
import os
import re
import sys
from pathlib import Path

import numpy as np

try:
    from sklearnex import patch_sklearn
except ImportError as exc:
    raise ImportError(
        "scikit-learn-intelex is required. Install the packages in requirements.txt."
    ) from exc

patch_sklearn()

# pylint: disable=wrong-import-position
import joblib
import sklearn
import sklearnex
from sklearn.ensemble import RandomForestClassifier
from sklearn.model_selection import StratifiedGroupKFold

APP_DIR = Path(__file__).resolve().parent.parent
# The udfs folder is packed into the UDF deployment package, which rejects
# compiled files. Do not write bytecode there.
sys.dont_write_bytecode = True
sys.path.insert(0, str(APP_DIR / "time-series-analytics-config" / "udfs"))
import weld_tracker as wf  # noqa: E402
# pylint: enable=wrong-import-position

MODEL_NAME = "weld_defect_predictor"
GOOD_LABEL = "Good"
GAS_THRESHOLD = 0.5
POROSITY_PREFIX = "Porosity"
SIGNAL_COLUMNS = [i for i, name in enumerate(wf.SENSORS) if name != "Wire Consumed"]
SAMPLE_ID = re.compile(r"(\d{2}-\d{2}-\d{2}-\d{4}-\d{2})$")
FOLDS = 5
SEED = 42


def parse_args():
    """Parse the command line."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", type=Path, default=os.getenv("DATA_DIR"),
                        help="Extracted dataset folder that contains manifest.csv")
    parser.add_argument("--simulation-dir", type=Path, default=APP_DIR / "simulation-data",
                        help="Replay welds; their sessions are held out")
    parser.add_argument("--output-dir", type=Path,
                        default=APP_DIR / "time-series-analytics-config" / "models")
    parser.add_argument("--steel", default="FE410", help="STEEL_TYPE to train on")
    parser.add_argument("--trees", type=int, default=200)
    parser.add_argument("--max-false-alarm", type=float, default=0.05,
                        help="Share of good welds that may raise an early alert")
    args = parser.parse_args()
    if args.data_dir is None:
        parser.error("set --data-dir or the DATA_DIR environment variable")
    return args


def read_manifest(data_dir, steel):
    """Return one record for each weld of the selected steel type."""
    welds = []
    with open(data_dir / "manifest.csv", newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            if row["STEEL_TYPE"].strip().upper() != steel.upper():
                continue
            folder = data_dir / row["SUBDIRS"].strip()
            files = sorted(folder.glob("*.csv"))
            if len(files) != 1:
                raise ValueError(f"Expected one CSV file in {folder}, found {len(files)}")
            welds.append({
                "category": row["CATEGORY"].strip(),
                "session": row["DIRECTORY"].strip(),
                "weld_id": folder.name,
                "path": files[0],
            })
    if not welds:
        raise ValueError(f"No welds with STEEL_TYPE {steel} in {data_dir / 'manifest.csv'}")
    return welds


def held_out_sessions(welds, simulation_dir):
    """Return the sessions of the welds that the simulator replays."""
    by_id = {weld["weld_id"]: weld["session"] for weld in welds}
    sessions = set()
    for path in sorted(simulation_dir.glob("*.csv")):
        match = SAMPLE_ID.search(path.stem)
        if not match or match.group(1) not in by_id:
            raise ValueError(f"{path.name} does not match a weld in the manifest")
        sessions.add(by_id[match.group(1)])
    return sessions


def extract(welds):
    """Run the weld tracker over each file and collect the model inputs.

    Returns {stage: table}. Stage 0 is ignition (gas check); the other stages
    are the checkpoints. Each table has features, the latest single reading
    (for the per-reading baseline), category, session, and a key for the weld.
    """
    tables = {stage: {"x": [], "reading": [], "category": [], "session": [], "weld": []}
              for stage in (0,) + wf.CHECKPOINTS}
    for weld in welds:
        tracker = wf.WeldTracker()
        segment = 0
        for reading in wf.read_csv(weld["path"]):
            for event in tracker.update(reading):
                if event[0] == "weld_end":
                    continue
                if event[0] == "arc_start":
                    segment += 1
                stage = 0 if event[0] == "arc_start" else event[1]
                table = tables[stage]
                table["x"].append(event[-1])
                table["reading"].append([reading[i] for i in SIGNAL_COLUMNS])
                table["category"].append(weld["category"])
                table["session"].append(weld["session"])
                table["weld"].append(f"{weld['weld_id']}#{segment}")
    for table in tables.values():
        table["x"] = np.asarray(table["x"], dtype=np.float32)
        table["reading"] = np.asarray(table["reading"], dtype=np.float32)
        for key in ("category", "session", "weld"):
            table[key] = np.asarray(table[key])
    return tables


def select(table, mask):
    """Return the rows of a table where mask is true."""
    return {key: value[mask] for key, value in table.items()}


def new_forest(trees):
    """Build the checkpoint classifier."""
    return RandomForestClassifier(n_estimators=trees, min_samples_leaf=2,
                                  max_features="sqrt", n_jobs=-1, random_state=SEED)


def new_gas_model():
    """Build the pre-arc gas check."""
    return RandomForestClassifier(n_estimators=50, max_depth=3, min_samples_leaf=5,
                                  n_jobs=-1, random_state=SEED)


def out_of_fold(make_model, features, labels, sessions, class_count):
    """Return class probabilities for each row from session-grouped folds."""
    probabilities = np.zeros((len(labels), class_count))
    folds = StratifiedGroupKFold(n_splits=FOLDS, shuffle=True, random_state=SEED)
    for fit_rows, test_rows in folds.split(features, labels, sessions):
        model = make_model().fit(features[fit_rows], labels[fit_rows])
        probabilities[np.ix_(test_rows, model.classes_)] = model.predict_proba(
            features[test_rows])
    return probabilities


def peak_risk(tables, risks):
    """Highest defect risk seen so far in each weld, at each checkpoint.

    Returns ({checkpoint: array aligned with the table}, {weld: final peak}).
    """
    running = {}
    by_checkpoint = {}
    for checkpoint in wf.CHECKPOINTS:
        welds = tables[checkpoint]["weld"]
        for weld, risk in zip(welds, risks[checkpoint]):
            running[weld] = max(running.get(weld, 0.0), float(risk))
        by_checkpoint[checkpoint] = np.array([running[weld] for weld in welds])
    return by_checkpoint, running


def risk_threshold(tables, risks, max_false_alarm):
    """Lowest threshold that keeps the share of good welds that alert within the limit.

    A weld alerts when its defect risk reaches the threshold at any checkpoint.
    """
    _, final = peak_risk(tables, risks)
    good = {weld for table in tables.values()
            for weld, category in zip(table["weld"], table["category"])
            if category == GOOD_LABEL}
    good_peaks = [final[weld] for weld in good if weld in final]
    threshold = float(np.quantile(good_peaks, 1.0 - max_false_alarm))
    return round(min(max(threshold + 0.001, 0.5), 0.99), 3)


def class_scores(probabilities, labels, classes):
    """Accuracy, macro recall, and recall for each class from top-1 predictions."""
    predicted = probabilities.argmax(axis=1)
    recalls = {name: float((predicted[labels == i] == i).mean())
               for i, name in enumerate(classes) if (labels == i).any()}
    return {"accuracy": float((predicted == labels).mean()),
            "macro_recall": float(np.mean(list(recalls.values()))),
            "recall": recalls}


def evaluate(probabilities, baselines, tables, classes, threshold):
    """Scores for each checkpoint. Alert rates count welds alerted so far."""
    good = classes.index(GOOD_LABEL)
    risks = {c: 1.0 - probabilities[c][:, good] for c in wf.CHECKPOINTS}
    peaks, _ = peak_risk(tables, risks)
    report = {}
    for checkpoint in wf.CHECKPOINTS:
        labels = encode(tables[checkpoint]["category"], classes)
        alerted = peaks[checkpoint] >= threshold
        scores = class_scores(probabilities[checkpoint], labels, classes)
        scores["welds"] = int(len(labels))
        scores["alerted_so_far"] = {
            "defect": float(alerted[labels != good].mean()),
            "good": float(alerted[labels == good].mean()) if (labels == good).any() else None,
            "by_class": {name: float(alerted[labels == i].mean())
                         for i, name in enumerate(classes) if (labels == i).any()}}
        scores["per_reading_baseline"] = {
            key: value for key, value in
            class_scores(baselines[checkpoint], labels, classes).items() if key != "recall"}
        report[checkpoint] = scores
    return report


def evaluate_gas(probability, is_porosity, threshold):
    """Scores for the pre-arc gas check."""
    alerted = probability >= threshold
    return {"welds": int(len(is_porosity)),
            "porosity_alert_rate": float(alerted[is_porosity].mean()),
            "other_alert_rate": float(alerted[~is_porosity].mean())}


def encode(categories, classes):
    """Map class names to their index in classes."""
    index = {name: i for i, name in enumerate(classes)}
    return np.array([index[name] for name in categories])


def train_gas_check(train_table, test_table):
    """Cross-validate and fit the gas check. Return the model and its scores."""
    porosity = np.char.startswith(train_table["category"], POROSITY_PREFIX)
    target = porosity.astype(int)
    oof = out_of_fold(new_gas_model, train_table["x"], target, train_table["session"], 2)
    model = new_gas_model().fit(train_table["x"], target)
    scores = {
        "cross_validation": evaluate_gas(oof[:, 1], porosity, GAS_THRESHOLD),
        "held_out_sessions": evaluate_gas(
            model.predict_proba(test_table["x"])[:, 1],
            np.char.startswith(test_table["category"], POROSITY_PREFIX), GAS_THRESHOLD)}
    return model, scores


def train_checkpoint(train_table, test_table, classes, trees):
    """Cross-validate and fit one checkpoint classifier and its per-reading baseline.

    Returns {"x": result, "reading": result}. Each result has the fitted model
    and its class probabilities for the cross-validation and held-out rows.
    """
    labels = encode(train_table["category"], classes)

    def forest():
        return new_forest(trees)

    results = {}
    for inputs in ("x", "reading"):
        model = forest().fit(train_table[inputs], labels)
        results[inputs] = {
            "model": model,
            "cross_validation": out_of_fold(
                forest, train_table[inputs], labels, train_table["session"], len(classes)),
            "held_out_sessions": model.predict_proba(test_table[inputs])}
    return results


def train(tables, classes, args):
    """Cross-validate on the training sessions, then fit the final models."""
    gas_model, gas_scores = train_gas_check(tables["train"][0], tables["test"][0])
    results = {}
    for checkpoint in wf.CHECKPOINTS:
        results[checkpoint] = train_checkpoint(
            tables["train"][checkpoint], tables["test"][checkpoint], classes, args.trees)
        print(f"checkpoint {checkpoint / wf.SAMPLE_RATE_HZ:.0f} s done")

    good = classes.index(GOOD_LABEL)
    threshold = risk_threshold(
        tables["train"],
        {c: 1.0 - results[c]["x"]["cross_validation"][:, good] for c in wf.CHECKPOINTS},
        args.max_false_alarm)
    report = {}
    for part, split in (("cross_validation", "train"), ("held_out_sessions", "test")):
        report[part] = evaluate(
            {c: results[c]["x"][part] for c in wf.CHECKPOINTS},
            {c: results[c]["reading"][part] for c in wf.CHECKPOINTS},
            tables[split], classes, threshold)
        report[part]["gas_check"] = gas_scores[part]
    bundle = {
        "classifiers": {c: results[c]["x"]["model"] for c in wf.CHECKPOINTS},
        "risk_threshold": threshold,
        "gas_model": gas_model,
        "gas_threshold": GAS_THRESHOLD,
    }
    return bundle, report


def format_report(report, classes, threshold):
    """Render the evaluation as plain text."""
    seconds = [f"{c / wf.SAMPLE_RATE_HZ:.0f}s" for c in wf.CHECKPOINTS]
    lines = ["EARLY WELD DEFECT PREDICTION - EVALUATION REPORT", "=" * 60, "",
             f"Early alert: defect risk (1 - P(Good)) >= {threshold} at any checkpoint.", ""]
    titles = {
        "cross_validation":
            f"Session-grouped {FOLDS}-fold cross-validation (training sessions)",
        "held_out_sessions":
            "Held-out sessions (sessions of the simulator welds, never trained on)"}

    def row(name, values):
        return f"{name:34}" + "".join(
            f"{'n/a' if v is None else format(v, '.3f'):>8}" for v in values)

    for part, title in titles.items():
        scores = report[part]
        gas = scores["gas_check"]
        lines += [title, "-" * len(title),
                  f"Gas check at ignition ({gas['welds']} welds): "
                  f"porosity welds alerted {gas['porosity_alert_rate']:.3f}, "
                  f"other welds alerted {gas['other_alert_rate']:.3f}", "",
                  f"{'':34}" + "".join(f"{s:>8}" for s in seconds),
                  f"{'Welds':34}" + "".join(
                      f"{scores[c]['welds']:>8}" for c in wf.CHECKPOINTS)]
        for label, key in (("Accuracy (12 classes)", "accuracy"),
                           ("Macro recall", "macro_recall")):
            lines.append(row(label, [scores[c][key] for c in wf.CHECKPOINTS]))
        for label, key in (("Per-reading baseline accuracy", "accuracy"),
                           ("Per-reading baseline macro recall", "macro_recall")):
            lines.append(row(label, [scores[c]["per_reading_baseline"][key]
                                     for c in wf.CHECKPOINTS]))
        for label, key in (("Defect welds alerted so far", "defect"),
                           ("Good welds alerted so far", "good")):
            lines.append(row(label, [scores[c]["alerted_so_far"][key]
                                     for c in wf.CHECKPOINTS]))
        lines += ["", "Recall for each class (top-1 prediction):"]
        lines += [row(name, [scores[c]["recall"].get(name) for c in wf.CHECKPOINTS])
                  for name in classes]
        lines += ["", "Share of welds alerted so far, by class:"]
        lines += [row(name, [scores[c]["alerted_so_far"]["by_class"].get(name)
                             for c in wf.CHECKPOINTS]) for name in classes]
        lines.append("")
    lines += ["Per-reading baseline: the same forest trained on the single latest reading",
              "at the same point in the weld.", ""]
    return "\n".join(lines)


def save(bundle, report, classes, data_info, output_dir):
    """Write the model bundle, the evaluation report, and the model metadata."""
    versions = {"python": sys.version.split()[0], "numpy": np.__version__,
                "scikit-learn": sklearn.__version__,
                "scikit-learn-intelex": sklearnex.__version__, "joblib": joblib.__version__}
    bundle.update({
        "format_version": 1,
        "classes": classes,
        "good_label": GOOD_LABEL,
        "checkpoints": list(wf.CHECKPOINTS),
        "feature_names": list(wf.CHECKPOINT_FEATURE_NAMES),
        "pre_arc_feature_names": list(wf.PRE_ARC_FEATURE_NAMES),
        "versions": versions,
    })
    output_dir.mkdir(parents=True, exist_ok=True)
    model_path = output_dir / f"{MODEL_NAME}.pkl"
    joblib.dump(bundle, model_path, compress=3)
    text = format_report(report, classes, bundle["risk_threshold"])
    (output_dir / f"{MODEL_NAME}.txt").write_text(text, encoding="utf-8")
    info = {
        "model_file": model_path.name,
        "trained_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "algorithms": {"gas_check": "RandomForestClassifier",
                       "checkpoint": "RandomForestClassifier"},
        "intel_patched": True,
        "versions": versions,
        "classes": classes,
        "checkpoint_seconds": [c / wf.SAMPLE_RATE_HZ for c in wf.CHECKPOINTS],
        "risk_threshold": bundle["risk_threshold"],
        "gas_threshold": bundle["gas_threshold"],
        "feature_names": bundle["feature_names"],
        "pre_arc_feature_names": bundle["pre_arc_feature_names"],
        "data": data_info,
        "evaluation": {part: {str(k): v for k, v in scores.items()}
                       for part, scores in report.items()},
    }
    (output_dir / f"{MODEL_NAME}.json").write_text(
        json.dumps(info, indent=2) + "\n", encoding="utf-8")
    print(text)
    print(f"Saved {model_path} ({model_path.stat().st_size / 1e6:.1f} MB)")


def main():
    """Train, evaluate, and save the model bundle."""
    args = parse_args()
    welds = read_manifest(args.data_dir, args.steel)
    held_out = held_out_sessions(welds, args.simulation_dir)
    classes = sorted({weld["category"] for weld in welds})
    print(f"{len(welds)} welds, {len(classes)} classes, "
          f"{len(held_out)} sessions held out. Extracting features...")

    tables = extract(welds)
    test_mask = {stage: np.isin(table["session"], sorted(held_out))
                 for stage, table in tables.items()}
    split = {"train": {s: select(t, ~test_mask[s]) for s, t in tables.items()},
             "test": {s: select(t, test_mask[s]) for s, t in tables.items()}}
    bundle, report = train(split, classes, args)
    data_info = {"steel_type": args.steel, "welds": len(welds),
                 "training_welds": int((~test_mask[0]).sum()),
                 "held_out_sessions": sorted(held_out)}
    save(bundle, report, classes, data_info, args.output_dir)


if __name__ == "__main__":
    main()
