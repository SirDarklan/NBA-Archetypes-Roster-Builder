"""Select salary-limited NBA rosters with and without a GMM lineup constraint.

The 2025-26 roster is selected using 2024-25 adjusted lineup impact, 2024-25
hard GMM clusters, and 2025-26 salaries. SciPy's mixed-integer optimizer solves
the binary player-selection problem to optimality for its minutes-weighted
impact objective and stated constraints.
"""

from pathlib import Path
import argparse
import re
import unicodedata

import numpy as np
import pandas as pd
from scipy.optimize import Bounds, LinearConstraint, milp

PROJECT_DIR = Path(__file__).resolve().parent
DATA_DIR = PROJECT_DIR / "data"
RESULTS_DIR = DATA_DIR / "roster_building"
SALARY_FILE = RESULTS_DIR / "nba_salary_per_2025_26.csv"
SALARY_YEAR = 2025  # salary year 2025 is the 2025-26 season in the source project
PRIOR_SEASON = "2024-25"
ROSTER_SIZE = 10
STARTERS = 5
STARTER_MINUTES = 32
BENCH_MINUTES = 16
CLUSTER_COUNT = 6
MIN_LINEUP_MINUTES = 50.0


def normalize_name(value):
    """Normalize punctuation/accents for an exact, auditable name join."""
    value = unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", value.lower())


def make_candidate_pool(salary_file=SALARY_FILE, salary_year=SALARY_YEAR):
    salaries = pd.read_csv(salary_file)
    required_salary_columns = {"player", "salary_year", "salary", "per_24_25"}
    missing = required_salary_columns.difference(salaries.columns)
    if missing:
        raise ValueError(f"Salary/performance file is missing columns: {sorted(missing)}")
    salaries = salaries[pd.to_numeric(salaries["salary_year"], errors="coerce") == salary_year].copy()
    salaries["salary_usd"] = pd.to_numeric(salaries["salary"], errors="coerce")
    salaries["name_key"] = salaries["player"].map(normalize_name)
    if salaries["name_key"].duplicated().any():
        names = salaries.loc[salaries["name_key"].duplicated(False), "player"].tolist()
        raise ValueError(f"Duplicate salary rows for {salary_year}: {names[:10]}")

    totals = pd.read_csv(DATA_DIR / "player_totals.csv", dtype={"PLAYER_ID": str})
    stats = totals[totals["SEASON"].astype(str) == PRIOR_SEASON].copy()
    stats = stats.sort_values("MIN", ascending=False).drop_duplicates("PLAYER_ID")
    stats["name_key"] = stats["PLAYER_NAME"].map(normalize_name)
    stats = stats.drop_duplicates("name_key")

    hard = pd.read_csv(RESULTS_DIR / "player_gmm_hard_clusters.csv", dtype={"PLAYER_ID": str})
    hard = hard[hard["SEASON"].astype(str) == PRIOR_SEASON][
        ["PLAYER_ID", "GMM_CLUSTER", "GMM_CONFIDENCE", "CLUSTER_NAME"]
    ].drop_duplicates("PLAYER_ID")
    impacts = pd.read_csv(RESULTS_DIR / "adjusted_player_impact.csv", dtype={"PLAYER_ID": str})
    impacts = impacts[impacts["SEASON"].astype(str) == PRIOR_SEASON][
        ["PLAYER_ID", "ADJUSTED_LINEUP_IMPACT", "LINEUP_MINUTES"]
    ].drop_duplicates("PLAYER_ID")

    pool = salaries.merge(
        stats[["PLAYER_ID", "PLAYER_NAME", "TEAM_ABBREVIATION", "MIN", "GP", "name_key"]],
        on="name_key", how="left", validate="one_to_one",
    )
    pool = pool.merge(hard, on="PLAYER_ID", how="left", validate="many_to_one")
    pool = pool.merge(impacts, on="PLAYER_ID", how="left", validate="many_to_one")
    pool["GMM_CLUSTER"] = pd.to_numeric(pool["GMM_CLUSTER"], errors="coerce")
    pool["ADJUSTED_LINEUP_IMPACT"] = pd.to_numeric(pool["ADJUSTED_LINEUP_IMPACT"], errors="coerce")
    pool["per_24_25"] = pd.to_numeric(pool["per_24_25"], errors="coerce")
    pool["salary_usd"] = pd.to_numeric(pool["salary_usd"], errors="coerce")
    pool["match_status"] = np.where(
        pool["PLAYER_ID"].notna() & pool["GMM_CLUSTER"].notna() & pool["ADJUSTED_LINEUP_IMPACT"].notna(),
        "matched_stats_cluster_and_impact",
        "excluded_missing_stats_cluster_or_impact",
    )
    return pool


def load_top_mixes(path=RESULTS_DIR / "top_5_archetype_mixes.csv"):
    mixes = pd.read_csv(path).sort_values("rank").head(5).copy()
    cluster_columns = [f"cluster_{k}_count" for k in range(CLUSTER_COUNT)]
    missing = set(cluster_columns).difference(mixes.columns)
    if missing:
        raise ValueError(f"Top-mix file is missing columns: {sorted(missing)}")
    mixes[cluster_columns] = mixes[cluster_columns].apply(pd.to_numeric, errors="raise").astype(int)
    if not (mixes[cluster_columns].sum(axis=1) == 5).all():
        raise ValueError("Each ranked archetype mix must contain exactly five players.")
    return mixes


def solve_roster(candidates, budget, mixes=None):
    """Optimize a 10-player roster and five starters, optionally matching a mix."""
    candidates = candidates.reset_index(drop=True).copy()
    n = len(candidates)
    m = 0 if mixes is None else len(mixes)
    if n < ROSTER_SIZE:
        raise ValueError(f"Only {n} fully matched players are available; need {ROSTER_SIZE}.")

    # x_i selects a player into the 10-player roster, y_i assigns them to the
    # 32-minute starting lineup, and z_j selects a required GMM mix.
    var_count = 2 * n + m
    objective = np.zeros(var_count)
    impact = candidates["ADJUSTED_LINEUP_IMPACT"].to_numpy(dtype=float)
    objective[:n] = -(BENCH_MINUTES / 48) * impact
    objective[n : 2 * n] = -(STARTER_MINUTES - BENCH_MINUTES) / 48 * impact
    integrality = np.ones(var_count, dtype=int)
    lower_bounds = np.zeros(var_count)
    upper_bounds = np.ones(var_count)
    matrix = []
    lower = []
    upper = []

    roster_row = np.zeros(var_count)
    roster_row[:n] = 1
    matrix.append(roster_row)
    lower.append(ROSTER_SIZE)
    upper.append(ROSTER_SIZE)

    salary_row = np.zeros(var_count)
    salary_row[:n] = candidates["salary_usd"].to_numpy(dtype=float)
    matrix.append(salary_row)
    lower.append(-np.inf)
    upper.append(float(budget))

    starter_row = np.zeros(var_count)
    starter_row[n : 2 * n] = 1
    matrix.append(starter_row)
    lower.append(STARTERS)
    upper.append(STARTERS)

    # A player can only be assigned starter minutes if selected on the roster.
    for i in range(n):
        membership_row = np.zeros(var_count)
        membership_row[i] = -1
        membership_row[n + i] = 1
        matrix.append(membership_row)
        lower.append(-np.inf)
        upper.append(0)

    if mixes is not None:
        choose_mix_row = np.zeros(var_count)
        choose_mix_row[2 * n :] = 1
        matrix.append(choose_mix_row)
        lower.append(1)
        upper.append(1)
        for cluster in range(CLUSTER_COUNT):
            cluster_row = np.zeros(var_count)
            cluster_row[n : 2 * n] = (candidates["GMM_CLUSTER"].to_numpy() == cluster).astype(float)
            cluster_row[2 * n :] = -mixes[f"cluster_{cluster}_count"].to_numpy(dtype=float)
            matrix.append(cluster_row)
            lower.append(0)
            upper.append(np.inf)

    result = milp(
        c=objective,
        integrality=integrality,
        bounds=Bounds(lower_bounds, upper_bounds),
        constraints=LinearConstraint(np.vstack(matrix), np.asarray(lower), np.asarray(upper)),
        options={"mip_rel_gap": 0.0},
    )
    if not result.success:
        raise ValueError(
            f"Roster optimization failed (status {result.status}): {result.message}. "
            "Check the budget and the available player/cluster coverage."
        )

    selected = candidates.loc[result.x[:n] > 0.5].copy()
    starters = set(candidates.index[result.x[n : 2 * n] > 0.5])
    chosen_mix = None
    if mixes is not None:
        mix_index = int(np.argmax(result.x[2 * n :]))
        chosen_mix = mixes.iloc[mix_index]
        selected["lineup_starter"] = selected.index.isin(starters)
        selected["selected_mix_rank"] = int(chosen_mix["rank"])
        selected["selected_mix"] = str(chosen_mix["cluster_mix"])
    else:
        selected["lineup_starter"] = selected.index.isin(starters)
        selected["selected_mix_rank"] = np.nan
        selected["selected_mix"] = ""

    selected["roster_role"] = np.where(selected["lineup_starter"], "Starter", "Bench")
    selected["planned_minutes"] = np.where(
        selected["lineup_starter"], STARTER_MINUTES, BENCH_MINUTES
    )
    selected["minutes_weighted_impact"] = (
        selected["ADJUSTED_LINEUP_IMPACT"] * selected["planned_minutes"] / 48
    )
    selected["roster_salary_total"] = selected["salary_usd"].sum()
    selected["salary_budget_usd"] = float(budget)
    selected["salary_budget_remaining_usd"] = float(budget) - selected["roster_salary_total"]
    selected["solver_status"] = result.message
    selected["solver_objective_score"] = -float(result.fun)
    return selected.sort_values(["lineup_starter", "ADJUSTED_LINEUP_IMPACT"], ascending=[False, False]), chosen_mix


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget", type=float, required=True, help="Maximum roster salary in dollars")
    parser.add_argument("--salary-file", type=Path, default=SALARY_FILE)
    parser.add_argument("--salary-year", type=int, default=SALARY_YEAR)
    parser.add_argument(
        "--min-lineup-minutes", type=float, default=MIN_LINEUP_MINUTES,
        help="Minimum prior-season lineup minutes used to trust a player impact estimate",
    )
    args = parser.parse_args()

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    pool = make_candidate_pool(args.salary_file, args.salary_year)
    fully_matched = pool.dropna(
        subset=["PLAYER_ID", "GMM_CLUSTER", "ADJUSTED_LINEUP_IMPACT", "salary_usd"]
    ).copy()
    candidates = fully_matched[
        fully_matched["LINEUP_MINUTES"] >= args.min_lineup_minutes
    ].copy()
    candidates = candidates[(candidates["salary_usd"] > 0) & (candidates["salary_usd"] <= args.budget)]
    pool["eligible_for_optimization"] = pool.index.isin(candidates.index)
    pool["eligibility_note"] = np.select(
        [
            pool["PLAYER_ID"].isna(),
            pool["GMM_CLUSTER"].isna(),
            pool["ADJUSTED_LINEUP_IMPACT"].isna(),
            pool["LINEUP_MINUTES"].fillna(-np.inf) < args.min_lineup_minutes,
            pool["salary_usd"].isna() | (pool["salary_usd"] <= 0),
            pool["salary_usd"] > args.budget,
        ],
        [
            "no_prior_season_stats_match",
            "no_prior_season_GMM_cluster",
            "no_prior_season_adjusted_impact",
            "too_few_prior_lineup_minutes",
            "salary_missing_or_nonpositive",
            "salary_exceeds_budget",
        ],
        default="included",
    )
    pool.to_csv(RESULTS_DIR / "roster_candidate_pool.csv", index=False)
    mixes = load_top_mixes()

    baseline, _ = solve_roster(candidates, args.budget)
    baseline["roster_type"] = "Impact-only baseline"
    archetype_rosters = []
    for _, mix in mixes.iterrows():
        archetype, _ = solve_roster(candidates, args.budget, mixes.loc[[mix.name]])
        archetype["roster_type"] = f"Impact + GMM lineup mix #{int(mix['rank'])}"
        archetype_rosters.append(archetype)
    result = pd.concat([baseline, *archetype_rosters], ignore_index=True)
    output = RESULTS_DIR / "roster_comparison.csv"
    result.to_csv(output, index=False)

    summary = result.groupby("roster_type", as_index=False).agg(
        players=("PLAYER_NAME", "count"),
        total_salary_usd=("salary_usd", "sum"),
        total_prior_adjusted_impact=("ADJUSTED_LINEUP_IMPACT", "sum"),
        minutes_weighted_adjusted_impact=("minutes_weighted_impact", "sum"),
        mean_prior_PER=("per_24_25", "mean"),
        total_player_minutes=("planned_minutes", "sum"),
    )
    summary.to_csv(RESULTS_DIR / "roster_comparison_summary.csv", index=False)
    unmatched = pool[pool["PLAYER_ID"].isna()]["player"].tolist()
    print(
        f"Salary-year rows: {len(pool)}; matched to prior stats, cluster, and impact: "
        f"{len(fully_matched)}; within budget: {len(candidates)}"
    )
    print(f"Minimum prior lineup exposure: {args.min_lineup_minutes:g} minutes")
    print(
        "Excluded for low lineup exposure: "
        f"{int((fully_matched['LINEUP_MINUTES'] < args.min_lineup_minutes).sum())}"
    )
    print(f"2025-26 salary budget: ${args.budget:,.0f}")
    print(summary.to_string(index=False))
    if unmatched:
        print(f"Salary names without a 2024-25 NBA player match: {len(unmatched)}")
    print(f"Saved candidate audit and roster comparison under {RESULTS_DIR}")


if __name__ == "__main__":
    main()
