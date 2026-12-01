"""Simple hard-cluster lineup model for roster-building.

Each player is assigned to their highest-probability GMM cluster. A lineup is
represented by counts of its five players in the six clusters. Random forests
predict historical lineup NET_RATING from these counts, with prior-season
adjusted player impact as a quality control. The final season is held out.

Run from the project directory with:
    python lineup_archetype_model.py
"""

from pathlib import Path
import re

import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score


PROJECT_DIR = Path(__file__).resolve().parent
DATA_DIR = PROJECT_DIR / "data"
HOLDOUT_SEASON = "2025-26"
TRAIN_SEASONS = {"2022-23", "2023-24", "2024-25"}
CLUSTER_NAMES = {
    0: "Slashers",
    1: "3-and-D",
    2: "Stretch Bigs",
    3: "Interior Bigs",
    4: "Versatile Forward/Bigs",
    5: "Guards/Playmakers",
}
COUNT_COLUMNS = [f"cluster_{k}_count" for k in range(6)]
MIN_PATTERN_LINEUPS = 25
MIN_PATTERN_POSSESSIONS = 2500


def season_before(season):
    start = int(season[:4]) - 1
    end = int(season[-2:]) - 1
    return f"{start}-{end:02d}"


def make_lineup_features(lineups, player_clusters):
    cluster_map = {
        (str(row.SEASON), str(row.PLAYER_ID)): int(row.GMM_CLUSTER)
        for row in player_clusters.itertuples(index=False)
    }
    records = []
    missing = 0
    for row in lineups.itertuples(index=False):
        ids = re.findall(r"\d+", str(row.GROUP_ID))
        if len(ids) != 5:
            missing += 1
            continue
        clusters = [cluster_map.get((str(row.SEASON), pid)) for pid in ids]
        if any(cluster is None for cluster in clusters):
            missing += 1
            continue
        record = row._asdict()
        for k in range(6):
            record[COUNT_COLUMNS[k]] = clusters.count(k)
        records.append(record)
    frame = pd.DataFrame(records)
    if frame.empty:
        raise ValueError("No complete lineups matched player GMM clusters.")
    return frame, missing


def attach_prior_impact(frame, impacts):
    impact_map = {
        (str(row.SEASON), str(row.PLAYER_ID)): float(row.ADJUSTED_LINEUP_IMPACT)
        for row in impacts.itertuples(index=False)
    }
    means, coverages = [], []
    for row in frame.itertuples(index=False):
        prior_season = season_before(str(row.SEASON))
        ids = re.findall(r"\d+", str(row.GROUP_ID))
        values = [impact_map.get((prior_season, pid)) for pid in ids]
        observed = [value for value in values if value is not None and np.isfinite(value)]
        means.append(float(np.mean(observed)) if observed else 0.0)
        coverages.append(len(observed) / 5)
    frame = frame.copy()
    frame["prior_impact_mean"] = means
    frame["prior_impact_coverage"] = coverages
    return frame


def fit_forest(x, y, weights):
    model = RandomForestRegressor(
        n_estimators=300,
        min_samples_leaf=10,
        max_features=1.0,
        random_state=42,
        n_jobs=-1,
    )
    model.fit(x, y, sample_weight=weights)
    return model


def report_metrics(label, actual, predicted, weights):
    weighted_mae = mean_absolute_error(actual, predicted, sample_weight=weights)
    weighted_rmse = np.sqrt(mean_squared_error(actual, predicted, sample_weight=weights))
    weighted_r2 = r2_score(actual, predicted, sample_weight=weights)
    print(
        f"{label}: possession-weighted MAE={weighted_mae:.3f}, "
        f"RMSE={weighted_rmse:.3f}, R2={weighted_r2:.3f}"
    )
    return weighted_mae, weighted_rmse, weighted_r2


def main():
    lineups = pd.read_csv(DATA_DIR / "lineup_stats.csv")
    probabilities = pd.read_csv(DATA_DIR / "player_gmm_probabilities.csv")
    probabilities["PLAYER_ID"] = probabilities["PLAYER_ID"].astype(str)
    probabilities["GMM_CLUSTER"] = pd.to_numeric(
        probabilities["GMM_CLUSTER"], errors="raise"
    ).astype(int)
    impacts = pd.read_csv(DATA_DIR / "adjusted_player_impact.csv")
    impacts["PLAYER_ID"] = impacts["PLAYER_ID"].astype(str)

    hard = probabilities[["PLAYER_ID", "SEASON", "GMM_CLUSTER", "GMM_CONFIDENCE"]].copy()
    hard["CLUSTER_NAME"] = hard["GMM_CLUSTER"].map(CLUSTER_NAMES)
    hard.to_csv(DATA_DIR / "player_gmm_hard_clusters.csv", index=False)

    data, missing_lineups = make_lineup_features(lineups, hard)
    data = attach_prior_impact(data, impacts)
    for col in ["NET_RATING", "POSS"]:
        data[col] = pd.to_numeric(data[col], errors="coerce")
    data = data.dropna(subset=["NET_RATING", "POSS"])
    data = data[data["POSS"] > 0].copy()

    train = data[data["SEASON"].isin(TRAIN_SEASONS)].copy()
    test = data[data["SEASON"] == HOLDOUT_SEASON].copy()
    if train.empty or test.empty:
        raise ValueError("Training or holdout lineups are missing.")

    quality_cols = ["prior_impact_mean", "prior_impact_coverage"]
    y_train = train["NET_RATING"].to_numpy(dtype=float)
    y_test = test["NET_RATING"].to_numpy(dtype=float)
    train_weights = train["POSS"].to_numpy(dtype=float)
    test_weights = test["POSS"].to_numpy(dtype=float)

    impact_model = fit_forest(train[quality_cols], y_train, train_weights)
    impact_prediction = impact_model.predict(test[quality_cols])
    impact_metrics = report_metrics("Impact-only baseline", y_test, impact_prediction, test_weights)

    feature_cols = quality_cols + COUNT_COLUMNS
    archetype_model = fit_forest(train[feature_cols], y_train, train_weights)
    archetype_prediction = archetype_model.predict(test[feature_cols])
    archetype_metrics = report_metrics(
        "Prior impact + hard GMM counts", y_test, archetype_prediction, test_weights
    )

    predictions = test[
        ["SEASON", "TEAM_ID", "TEAM_ABBREVIATION", "GROUP_ID", "GROUP_NAME", "POSS", "NET_RATING"]
        + COUNT_COLUMNS
    ].copy()
    predictions = predictions.rename(columns={"NET_RATING": "observed_net_rating"})
    predictions["predicted_net_rating"] = archetype_prediction
    predictions.to_csv(DATA_DIR / "lineup_model_holdout_predictions.csv", index=False)

    # Rank observed archetype mixes, scoring each at average prior-impact quality.
    # Restrict to mixes with enough historical lineup and possession support.
    patterns = train.groupby(COUNT_COLUMNS, as_index=False).agg(
        training_lineups=("GROUP_ID", "size"),
        training_possessions=("POSS", "sum"),
        observed_mean_net_rating=("NET_RATING", "mean"),
    )
    supported = patterns[
        (patterns["training_lineups"] >= MIN_PATTERN_LINEUPS)
        & (patterns["training_possessions"] >= MIN_PATTERN_POSSESSIONS)
    ].copy()
    if supported.empty:
        raise ValueError("No archetype mixes passed the minimum historical support rules.")
    reference_impact = train[quality_cols].mean()
    for col in quality_cols:
        supported[col] = reference_impact[col]
    supported["predicted_net_rating"] = archetype_model.predict(
        supported[feature_cols]
    )
    supported["cluster_mix"] = supported.apply(
        lambda row: "; ".join(
            f"{int(row[COUNT_COLUMNS[k]])} {CLUSTER_NAMES[k]}" 
            for k in range(6) if row[COUNT_COLUMNS[k]] > 0
        ),
        axis=1,
    )
    top_five = supported.sort_values("predicted_net_rating", ascending=False).head(5)
    top_five.insert(0, "rank", range(1, len(top_five) + 1))
    top_five.to_csv(DATA_DIR / "top_5_archetype_mixes.csv", index=False)

    metrics = pd.DataFrame([
        {"model": "impact_only", "weighted_MAE": impact_metrics[0], "weighted_RMSE": impact_metrics[1], "weighted_R2": impact_metrics[2]},
        {"model": "impact_plus_hard_GMM_counts", "weighted_MAE": archetype_metrics[0], "weighted_RMSE": archetype_metrics[1], "weighted_R2": archetype_metrics[2]},
    ])
    metrics.to_csv(DATA_DIR / "lineup_model_holdout_metrics.csv", index=False)

    print(f"Usable lineups: {len(data):,}; excluded for missing player cluster: {missing_lineups:,}.")
    print(f"Training lineups: {len(train):,}; holdout lineups: {len(test):,}.")
    print(f"Saved top five supported mixes to {DATA_DIR / 'top_5_archetype_mixes.csv'}")
    print(top_five[["rank", "cluster_mix", "predicted_net_rating", "training_lineups", "training_possessions"]].to_string(index=False))


if __name__ == "__main__":
    main()
