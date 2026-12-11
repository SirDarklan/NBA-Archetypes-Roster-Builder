"""Estimate lineup-adjusted player impact and test archetype value.

Inputs:
  data/roster_building/lineup_stats.csv (created by fetch_roster_data.py)
  data/processed/clustering_features_standardized.csv
  data/player_totals.csv and data/team_stats.csv

The primary player metric is a ridge-regressed lineup net-rating contribution.
Each 5-player lineup is an observation; player indicators are estimated jointly
with team-season fixed effects and weighted by possessions. It is a shrunken
adjusted-plus-minus estimate, not a causal effect or a substitute for possession
stint data with explicit opponents.

The final season (2025-26) is held out for team-level evaluation. Run this script
from any directory with the project dependencies installed.
"""

from pathlib import Path
import re

import numpy as np
import pandas as pd
from scipy.sparse import csr_matrix, hstack
from sklearn.linear_model import Ridge
from sklearn.metrics import mean_absolute_error, mean_squared_error
from sklearn.mixture import GaussianMixture
from sklearn.preprocessing import OneHotEncoder


PROJECT_DIR = Path(__file__).resolve().parent
DATA_DIR = PROJECT_DIR / "data"
RESULTS_DIR = DATA_DIR / "roster_building"
HOLDOUT_SEASON = "2025-26"
RAPM_ALPHA = 100.0
GMM_FEATURES = [
    "USG_PCT_player_advanced",
    "AST_PCT_player_advanced",
    "OREB_PCT_player_advanced",
    "DREB_PCT_player_advanced",
    "PCT_PTS_FT_player_scoring",
    "PCT_PTS_FB_player_scoring",
    "SHOT_SHARE_PAINT_NON_RA",
    "SHOT_SHARE_MID_RANGE",
    "SHOT_SHARE_CORNER_3",
    "SHOT_SHARE_ABOVE_BREAK_3",
    "PCT_LOOSE_BALLS_RECOVERED_DEF_hustle",
    "PCT_BOX_OUTS_DEF_hustle",
    "FREQ_defend_rim",
    "SCREEN_ASSISTS_PER36",
]
GMM_NAMES = {
    0: "Slashers",
    1: "3-and-D",
    2: "Stretch Bigs",
    3: "Interior Bigs",
    4: "Versatile Forward/Bigs",
    5: "Guards/Playmakers",
}
SEASON_LAG = {
    "2022-23": "2021-22",
    "2023-24": "2022-23",
    "2024-25": "2023-24",
    "2025-26": "2024-25",
}


def find_col(df, candidates):
    lookup = {c.lower(): c for c in df.columns}
    for candidate in candidates:
        if candidate.lower() in lookup:
            return lookup[candidate.lower()]
    raise ValueError(f"Missing one of columns {candidates}; found {list(df.columns)}")


def player_ids(group_id):
    # NBA Stats has used more than one delimiter for GROUP_ID over time.
    return re.findall(r"\d+", str(group_id))


def estimate_lineup_impact(lineups):
    """Fit player effects after removing shared team-season strength."""
    group_col = find_col(lineups, ["GROUP_ID"])
    team_col = find_col(lineups, ["TEAM_ID"])
    season_col = find_col(lineups, ["SEASON"])
    rating_col = find_col(lineups, ["NET_RATING"])
    poss_col = find_col(lineups, ["POSS", "POSS_EST"])
    minutes_col = find_col(lineups, ["MIN"])

    frame = lineups.copy()
    frame["_players"] = frame[group_col].map(player_ids)
    frame = frame[frame["_players"].map(len).eq(5)].copy()
    frame[rating_col] = pd.to_numeric(frame[rating_col], errors="coerce")
    frame[poss_col] = pd.to_numeric(frame[poss_col], errors="coerce")
    frame[minutes_col] = pd.to_numeric(frame[minutes_col], errors="coerce")
    frame = frame.dropna(subset=[rating_col, poss_col, minutes_col])
    # Exclude very small lineup samples, where rating estimates are unstable.
    frame = frame[(frame[poss_col] >= 50) & (frame[minutes_col] >= 20)].copy()
    if frame.empty:
        raise ValueError("No lineups remain after the minimum-sample filter.")

    player_keys, team_keys, row_idx, player_cols = [], [], [], []
    for row, (season, team, ids) in enumerate(
        zip(frame[season_col], frame[team_col], frame["_players"])
    ):
        for pid in ids:
            player_keys.append(f"{season}:{pid}")
            row_idx.append(row)
        team_keys.append(f"{season}:{team}")
    players = sorted(set(player_keys))
    player_index = {key: j for j, key in enumerate(players)}
    player_cols = [player_index[key] for key in player_keys]
    player_design = csr_matrix(
        (np.ones(len(row_idx)), (row_idx, player_cols)),
        shape=(len(frame), len(players)),
    )

    team_encoder = OneHotEncoder(handle_unknown="ignore", sparse_output=True)
    team_design = team_encoder.fit_transform(np.asarray(team_keys).reshape(-1, 1))
    design = hstack([player_design, team_design], format="csr")
    weights = frame[poss_col].to_numpy(dtype=float)
    model = Ridge(alpha=RAPM_ALPHA, fit_intercept=True)
    model.fit(
        design,
        frame[rating_col].to_numpy(dtype=float),
        sample_weight=weights,
    )

    impacts = pd.DataFrame({
        "PLAYER_ID": [key.split(":", 1)[1] for key in players],
        "SEASON": [key.split(":", 1)[0] for key in players],
        "ADJUSTED_LINEUP_IMPACT": model.coef_[: len(players)],
    })
    minutes_by_player = {}
    for _, row in frame.iterrows():
        for pid in row["_players"]:
            key = (row[season_col], pid)
            minutes_by_player[key] = minutes_by_player.get(key, 0.0) + row[minutes_col] / 5
    impacts["LINEUP_MINUTES"] = [
        minutes_by_player.get((season, pid), 0.0)
        for season, pid in zip(impacts["SEASON"], impacts["PLAYER_ID"])
    ]
    return impacts


def team_features(roles, player_stats, impacts):
    prob_cols = [f"GMM_PROB_{k}" for k in range(6)]
    role_table = roles[["PLAYER_ID", "SEASON"] + prob_cols].copy()
    role_table["PLAYER_ID"] = role_table["PLAYER_ID"].astype(str)
    stats = player_stats.copy()
    stats["PLAYER_ID"] = stats["PLAYER_ID"].astype(str)
    stats["TEAM_ID"] = stats["TEAM_ID"].astype(str)
    minute_col = find_col(stats, ["MIN"])
    if "SEASON" not in stats:
        raise ValueError("player_totals.csv needs a SEASON column")

    merged = stats.merge(role_table, on=["PLAYER_ID", "SEASON"], how="inner")
    # Only use impact estimates from the prior season when predicting this
    # season's team results. This prevents the target-season lineup outcomes
    # from leaking into the player-impact predictor.
    merged["IMPACT_SEASON"] = merged["SEASON"].map(SEASON_LAG)
    prior_impacts = impacts.rename(columns={"SEASON": "IMPACT_SEASON"})
    merged = merged.merge(
        prior_impacts[["PLAYER_ID", "IMPACT_SEASON", "ADJUSTED_LINEUP_IMPACT"]],
        on=["PLAYER_ID", "IMPACT_SEASON"], how="left",
    )
    merged["impact_available"] = merged["ADJUSTED_LINEUP_IMPACT"].notna().astype(float)
    merged["ADJUSTED_LINEUP_IMPACT"] = merged["ADJUSTED_LINEUP_IMPACT"].fillna(0)
    merged[minute_col] = pd.to_numeric(merged[minute_col], errors="coerce").fillna(0)
    merged["TEAM_SEASON"] = merged["TEAM_ID"] + ":" + merged["SEASON"]

    total_minutes = merged.groupby("TEAM_SEASON")[minute_col].sum().replace(0, np.nan)
    probability_minutes = merged[prob_cols].multiply(merged[minute_col], axis=0)
    probability_minutes["TEAM_SEASON"] = merged["TEAM_SEASON"].values
    role_shares = probability_minutes.groupby("TEAM_SEASON")[prob_cols].sum().div(total_minutes, axis=0)
    role_shares.columns = [f"gmm_minute_share__{k}" for k in range(6)]
    merged["impact_minutes"] = merged["ADJUSTED_LINEUP_IMPACT"] * merged[minute_col]
    merged["impact_available_minutes"] = merged["impact_available"] * merged[minute_col]
    impact = merged.groupby("TEAM_SEASON").agg(
        impact_minutes=("impact_minutes", "sum"),
        impact_available_minutes=("impact_available_minutes", "sum"),
        total_minutes=(minute_col, "sum"),
        SEASON=("SEASON", "first"),
        TEAM_ID=("TEAM_ID", "first"),
    )
    impact["mean_adjusted_impact"] = impact["impact_minutes"] / impact["total_minutes"].replace(0, np.nan)
    impact["prior_impact_coverage"] = impact["impact_available_minutes"] / impact["total_minutes"].replace(0, np.nan)
    return impact.join(role_shares, how="left").fillna(0).reset_index()


def score_holdout(features, target, predictors, label):
    train = features[features["SEASON"] != HOLDOUT_SEASON].dropna(subset=[target])
    test = features[features["SEASON"] == HOLDOUT_SEASON].dropna(subset=[target])
    if test.empty:
        raise ValueError(f"No {HOLDOUT_SEASON} observations in merged team data.")
    x_train = train[predictors].to_numpy(dtype=float)
    x_test = test[predictors].to_numpy(dtype=float)
    y_train = train[target].to_numpy(dtype=float)
    y_test = test[target].to_numpy(dtype=float)
    model = Ridge(alpha=10.0)
    model.fit(x_train, y_train)
    prediction = model.predict(x_test)
    print(f"\n{label} | holdout={HOLDOUT_SEASON} | n={len(test)}")
    print(f"MAE={mean_absolute_error(y_test, prediction):.4f}")
    print(f"RMSE={np.sqrt(mean_squared_error(y_test, prediction)):.4f}")
    return model, test.assign(observed=y_test, predicted=prediction)


def main():
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    lineups = pd.read_csv(RESULTS_DIR / "lineup_stats.csv")
    # Reproduce the project's selected six-component, full-covariance GMM and
    # retain posterior probabilities as soft archetype memberships.
    cluster_data = pd.read_csv(DATA_DIR / "processed" / "clustering_features_standardized.csv")
    gmm = GaussianMixture(
        n_components=6, covariance_type="full", n_init=20,
        max_iter=500, reg_covar=1e-6, random_state=42,
    )
    gmm.fit(cluster_data[GMM_FEATURES].to_numpy(dtype=float))
    probabilities = gmm.predict_proba(cluster_data[GMM_FEATURES].to_numpy(dtype=float))
    roles = cluster_data[["PLAYER_ID", "SEASON"]].copy()
    roles["PLAYER_ID"] = roles["PLAYER_ID"].astype(str)
    for k in range(6):
        roles[f"GMM_PROB_{k}"] = probabilities[:, k]
    roles["GMM_CLUSTER"] = probabilities.argmax(axis=1)
    roles["GMM_CONFIDENCE"] = probabilities.max(axis=1)
    hard_roles = roles[["PLAYER_ID", "SEASON", "GMM_CLUSTER", "GMM_CONFIDENCE"]].copy()
    hard_roles["CLUSTER_NAME"] = hard_roles["GMM_CLUSTER"].map(GMM_NAMES)
    hard_roles.to_csv(RESULTS_DIR / "player_gmm_hard_clusters.csv", index=False)
    print(f"Fitted six-cluster GMM (converged={gmm.converged_}; BIC={gmm.bic(cluster_data[GMM_FEATURES].to_numpy(dtype=float)):.1f}).")
    print("GMM cluster names:", GMM_NAMES)
    player_stats = pd.read_csv(DATA_DIR / "player_totals.csv")
    team_stats = pd.read_csv(DATA_DIR / "team_stats.csv")

    impacts = estimate_lineup_impact(lineups)
    impacts.to_csv(RESULTS_DIR / "adjusted_player_impact.csv", index=False)
    print(f"Saved adjusted impact estimates for {len(impacts):,} player-seasons.")

    team = team_features(roles, player_stats, impacts)
    team = team[team["SEASON"].isin(SEASON_LAG)].copy()
    target_col = find_col(team_stats, ["W_PCT"])
    season_col = find_col(team_stats, ["SEASON"])
    team_id_col = find_col(team_stats, ["TEAM_ID"])
    actual = team_stats[[team_id_col, season_col, target_col]].copy()
    actual[team_id_col] = actual[team_id_col].astype(str)
    actual["TEAM_SEASON"] = actual[team_id_col] + ":" + actual[season_col]
    actual = actual.rename(columns={target_col: "W_PCT"})
    team = team.merge(actual[["TEAM_SEASON", "W_PCT"]], on="TEAM_SEASON", how="inner")

    role_cols = [c for c in team.columns if c.startswith("gmm_minute_share__")]
    score_holdout(
        team, "W_PCT", ["mean_adjusted_impact", "prior_impact_coverage"], "Impact-only baseline"
    )
    score_holdout(
        team, "W_PCT", ["mean_adjusted_impact", "prior_impact_coverage"] + role_cols,
        "Impact plus archetype composition",
    )

    # Report conditional archetype associations after accounting for adjusted
    # impact. Coefficients are descriptive, not causal, and are estimated on
    # training seasons only.
    train = team[team["SEASON"] != HOLDOUT_SEASON].dropna(subset=["W_PCT"])
    assoc = Ridge(alpha=10.0).fit(
        train[["mean_adjusted_impact", "prior_impact_coverage"] + role_cols], train["W_PCT"]
    )
    results = pd.DataFrame({
        "feature": ["mean_adjusted_impact", "prior_impact_coverage"] + role_cols,
        "coefficient": assoc.coef_,
    })
    results.to_csv(RESULTS_DIR / "gmm_cluster_win_associations.csv", index=False)
    print(f"\nSaved training-season conditional associations to {RESULTS_DIR / 'gmm_cluster_win_associations.csv'}")

    # Holdout output is useful for later roster-model calibration.
    _, holdout = score_holdout(
        team, "W_PCT", ["mean_adjusted_impact", "prior_impact_coverage"] + role_cols,
        "Final archetype model",
    )
    holdout.to_csv(RESULTS_DIR / "team_win_predictions_holdout.csv", index=False)


if __name__ == "__main__":
    main()
