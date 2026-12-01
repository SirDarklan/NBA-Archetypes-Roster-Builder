"""Simulate the roster options against the completed 2025-26 NBA season.

The roster's neutral-court point margin is calibrated from prior-season player
NET_RATING and historical team outcomes. Each roster then plays 82 games using
each of the 30 real 2025-26 team schedules as a schedule template. Opponent
strength, home-court effect, and game-to-game margin noise come from 2025-26
team/game data. Results are retrospective model estimates, not actual games.
"""

from pathlib import Path
import argparse

import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from scipy.stats import norm
from sklearn.linear_model import LinearRegression
from sklearn.metrics import mean_absolute_error, r2_score


PROJECT_DIR = Path(__file__).resolve().parent
DATA_DIR = PROJECT_DIR / "data"
RESULTS_DIR = DATA_DIR / "roster_building"
ROSTER_FILE = RESULTS_DIR / "roster_comparison.csv"
GAME_LOG_FILE = DATA_DIR / "game_logs.csv"
PLAYER_ADV_FILE = DATA_DIR / "player_advanced.csv"
TEAM_STATS_FILE = DATA_DIR / "team_stats.csv"
SIM_SEASON = "2025-26"
TRAIN_SEASONS = ["2022-23", "2023-24", "2024-25"]
PRIOR_SEASON = "2024-25"
EXPECTED_GAMES = 82


def previous_season(season):
    start = int(season[:4]) - 1
    return f"{start}-{(start + 1) % 100:02d}"


def load_player_net_ratings(path=PLAYER_ADV_FILE):
    players = pd.read_csv(path, dtype={"PLAYER_ID": str, "TEAM_ID": str})
    players["SEASON"] = players["SEASON"].astype(str)
    players["MIN"] = pd.to_numeric(players["MIN"], errors="coerce")
    players["NET_RATING"] = pd.to_numeric(players["NET_RATING"], errors="coerce")
    players = players[players["TEAM_ID"].str.startswith("16106127", na=False)].copy()
    players = players.dropna(subset=["PLAYER_ID", "MIN", "NET_RATING"])
    # A traded player can have multiple team rows; combine their estimates by
    # minutes so every player has one value per season.
    player_season = players.groupby(["SEASON", "PLAYER_ID"], as_index=False).apply(
        lambda group: pd.Series({
            "PLAYER_NET_RATING": np.average(group["NET_RATING"], weights=group["MIN"]),
            "PLAYER_MINUTES": group["MIN"].sum(),
        }),
        include_groups=False,
    ).reset_index(drop=True)
    return players, player_season


def team_prior_features(players, player_season, team_stats):
    rows = []
    seasons = TRAIN_SEASONS + [SIM_SEASON]
    for season in seasons:
        prior = previous_season(season)
        current = players[players["SEASON"] == season].copy()
        prior_values = player_season[player_season["SEASON"] == prior][
            ["PLAYER_ID", "PLAYER_NET_RATING"]
        ]
        current = current.merge(prior_values, on="PLAYER_ID", how="left")
        for team_id, group in current.groupby("TEAM_ID"):
            total_minutes = group["MIN"].sum()
            available = group.dropna(subset=["PLAYER_NET_RATING"])
            available_minutes = available["MIN"].sum()
            if total_minutes <= 0 or available_minutes <= 0:
                continue
            rows.append({
                "SEASON": season,
                "TEAM_ID": str(team_id),
                "prior_team_net_rating": np.average(
                    available["PLAYER_NET_RATING"], weights=available["MIN"]
                ),
                "prior_rating_coverage": available_minutes / total_minutes,
            })
    features = pd.DataFrame(rows)
    outcomes = team_stats[["SEASON", "TEAM_ID", "GP", "PLUS_MINUS"]].copy()
    outcomes["SEASON"] = outcomes["SEASON"].astype(str)
    outcomes["TEAM_ID"] = outcomes["TEAM_ID"].astype(str)
    outcomes["team_margin_per_game"] = pd.to_numeric(outcomes["PLUS_MINUS"], errors="coerce") / pd.to_numeric(outcomes["GP"], errors="coerce")
    return features.merge(
        outcomes[["SEASON", "TEAM_ID", "team_margin_per_game"]],
        on=["SEASON", "TEAM_ID"], how="inner", validate="one_to_one",
    )


def make_team_game_rows(game_logs):
    logs = game_logs[game_logs["SEASON"].astype(str) == SIM_SEASON].copy()
    logs["TEAM_ID"] = logs["TEAM_ID"].astype(str)
    logs["PTS"] = pd.to_numeric(logs["PTS"], errors="coerce")
    team_games = logs.groupby(["GAME_ID", "TEAM_ID"], as_index=False).agg(
        TEAM_ABBREVIATION=("TEAM_ABBREVIATION", "first"),
        GAME_DATE=("GAME_DATE", "first"),
        MATCHUP=("MATCHUP", "first"),
        POINTS=("PTS", "sum"),
    )
    records = []
    for game_id, group in team_games.groupby("GAME_ID", sort=False):
        if len(group) != 2:
            continue
        first, second = group.iloc[0], group.iloc[1]
        neutral = not ("vs." in first["MATCHUP"] or "vs." in second["MATCHUP"])
        for team, opponent in ((first, second), (second, first)):
            venue = 0 if neutral else (1 if "vs." in team["MATCHUP"] else -1)
            records.append({
                "GAME_ID": str(game_id),
                "GAME_DATE": team["GAME_DATE"],
                "TEAM_ID": team["TEAM_ID"],
                "TEAM_ABBREVIATION": team["TEAM_ABBREVIATION"],
                "OPPONENT_ID": opponent["TEAM_ID"],
                "POINTS_FOR": float(team["POINTS"]),
                "POINTS_AGAINST": float(opponent["POINTS"]),
                "ACTUAL_MARGIN": float(team["POINTS"] - opponent["POINTS"]),
                "VENUE_FACTOR": int(venue),
            })
    result = pd.DataFrame(records)
    if result.empty or result["GAME_ID"].nunique() != 1230:
        raise ValueError("Expected complete 2025-26 game logs for all 1,230 regular-season games.")
    games_per_team = result.groupby("TEAM_ID")["GAME_ID"].nunique()
    if len(games_per_team) != 30 or not games_per_team.eq(EXPECTED_GAMES).all():
        raise ValueError("The 2025-26 schedule does not contain 30 teams with 82 games each.")
    return result


def game_margin_model(team_games):
    # Team season margins estimate neutral strength; the residuals are the
    # empirical game-to-game randomness around that matchup expectation.
    team_margin = team_games.groupby("TEAM_ID")["ACTUAL_MARGIN"].mean()
    team_games = team_games.copy()
    team_games["TEAM_SEASON_MARGIN"] = team_games["TEAM_ID"].map(team_margin)
    team_games["OPP_SEASON_MARGIN"] = team_games["OPPONENT_ID"].map(team_margin)
    home_games = team_games[team_games["VENUE_FACTOR"] == 1]
    home_advantage = float(home_games["ACTUAL_MARGIN"].mean())
    team_games["EXPECTED_ACTUAL_MARGIN"] = (
        team_games["TEAM_SEASON_MARGIN"] - team_games["OPP_SEASON_MARGIN"]
        + home_advantage * team_games["VENUE_FACTOR"]
    )
    # Keep one row per game. Either team's perspective gives the same residual
    # distribution after changing sign.
    residuals = team_games.drop_duplicates("GAME_ID").assign(
        residual=lambda frame: frame["ACTUAL_MARGIN"] - frame["EXPECTED_ACTUAL_MARGIN"]
    )["residual"].to_numpy(dtype=float)
    residuals = residuals - residuals.mean()
    return team_margin, home_advantage, residuals


def project_roster_margins(rosters, player_season, training_features):
    prior = player_season[player_season["SEASON"] == PRIOR_SEASON][
        ["PLAYER_ID", "PLAYER_NET_RATING"]
    ]
    train = training_features[training_features["SEASON"].isin(TRAIN_SEASONS)].dropna(
        subset=["prior_team_net_rating", "prior_rating_coverage", "team_margin_per_game"]
    )
    holdout = training_features[training_features["SEASON"] == SIM_SEASON].dropna(
        subset=["prior_team_net_rating", "prior_rating_coverage", "team_margin_per_game"]
    )
    features = ["prior_team_net_rating", "prior_rating_coverage"]
    model = LinearRegression().fit(train[features], train["team_margin_per_game"])
    validation_prediction = model.predict(holdout[features])
    calibration = {
        "train_team_seasons": len(train),
        "holdout_teams": len(holdout),
        "holdout_mae_points": mean_absolute_error(holdout["team_margin_per_game"], validation_prediction),
        "holdout_r2": r2_score(holdout["team_margin_per_game"], validation_prediction),
        "intercept": model.intercept_,
        "prior_net_rating_coefficient": model.coef_[0],
        "coverage_coefficient": model.coef_[1],
    }

    roster_rows = []
    for roster_type, group in rosters.groupby("roster_type", sort=False):
        data = group.merge(prior, on="PLAYER_ID", how="left", validate="many_to_one")
        if data["PLAYER_NET_RATING"].isna().any():
            missing_names = data.loc[data["PLAYER_NET_RATING"].isna(), "PLAYER_NAME"].tolist()
            raise ValueError(f"Missing prior NET_RATING for {roster_type}: {missing_names}")
        minutes = data["planned_minutes"].to_numpy(dtype=float)
        feature_row = pd.DataFrame({
            "prior_team_net_rating": [np.average(data["PLAYER_NET_RATING"], weights=minutes)],
            "prior_rating_coverage": [1.0],
        })
        roster_rows.append({
            "roster_type": roster_type,
            "prior_minute_weighted_player_net_rating": feature_row.iloc[0, 0],
            "projected_neutral_margin_per_game": float(model.predict(feature_row)[0]),
            "roster_salary_usd": float(group["salary_usd"].sum()),
            "roster_players": int(len(group)),
        })
    return pd.DataFrame(roster_rows), calibration


def run_simulations(roster_projections, team_games, team_margins, home_advantage, residuals, iterations, seed):
    rng = np.random.default_rng(seed)
    schedules = {
        team_id: group.sort_values(["GAME_DATE", "GAME_ID"])
        for team_id, group in team_games.groupby("TEAM_ID")
    }
    summaries = []
    schedule_rows = []
    for projection in roster_projections.itertuples(index=False):
        all_wins = []
        mean_expected_wins = []
        opponent_strengths = []
        team_margin = float(projection.projected_neutral_margin_per_game)
        for template_team, schedule in schedules.items():
            opponent_margin = schedule["OPPONENT_ID"].map(team_margins).to_numpy(dtype=float)
            venue_factor = schedule["VENUE_FACTOR"].to_numpy(dtype=float)
            expected_margin = team_margin - opponent_margin + home_advantage * venue_factor
            # Empirical residual resampling uses the observed 2025-26 margin
            # spread and tails instead of assuming a fixed scoring variance.
            draws = expected_margin[None, :] + rng.choice(
                residuals, size=(iterations, EXPECTED_GAMES), replace=True
            )
            simulated_wins = (draws > 0).sum(axis=1)
            win_probabilities = np.mean(residuals[None, :] > -expected_margin[:, None], axis=1)
            all_wins.append(simulated_wins)
            mean_expected_wins.append(float(win_probabilities.sum()))
            opponent_strengths.append(float(opponent_margin.mean()))
            schedule_rows.append({
                "roster_type": projection.roster_type,
                "schedule_template_team": schedule["TEAM_ABBREVIATION"].iloc[0],
                "games": len(schedule),
                "mean_opponent_2025_26_margin": float(opponent_margin.mean()),
                "expected_wins": float(win_probabilities.sum()),
                "simulated_mean_wins": float(simulated_wins.mean()),
                "simulated_p10_wins": float(np.percentile(simulated_wins, 10)),
                "simulated_p90_wins": float(np.percentile(simulated_wins, 90)),
            })
        wins = np.concatenate(all_wins)
        summaries.append({
            "roster_type": projection.roster_type,
            "players": projection.roster_players,
            "roster_salary_usd": projection.roster_salary_usd,
            "prior_minute_weighted_player_net_rating": projection.prior_minute_weighted_player_net_rating,
            "projected_neutral_margin_per_game": team_margin,
            "avg_82_game_wins": float(wins.mean()),
            "median_82_game_wins": float(np.median(wins)),
            "p10_82_game_wins": float(np.percentile(wins, 10)),
            "p90_82_game_wins": float(np.percentile(wins, 90)),
            "mean_schedule_expected_wins": float(np.mean(mean_expected_wins)),
            "schedule_templates": len(schedules),
            "simulated_seasons": len(wins),
        })
    return pd.DataFrame(summaries), pd.DataFrame(schedule_rows)


def plot_top_roster_comparison(summary, output_path):
    """Plot the two leading GMM archetype mixes against the impact-only baseline."""
    comparison_order = [
        "Impact + GMM lineup mix #2",
        "Impact-only baseline",
        "Impact + GMM lineup mix #1",
    ]
    plot_data = summary.set_index("roster_type").loc[comparison_order].reset_index()
    colors = ["#D66B1F", "#2878A8", "#718096"]

    fig, ax = plt.subplots(figsize=(12, 3.25), dpi=160)
    for y, (row, color) in enumerate(zip(plot_data.iloc[::-1].itertuples(index=False), colors[::-1])):
        mean_wins = row.avg_82_game_wins
        lower = row.p10_82_game_wins
        upper = row.p90_82_game_wins
        ax.errorbar(
            mean_wins,
            y,
            xerr=[[mean_wins - lower], [upper - mean_wins]],
            fmt="o",
            color=color,
            markersize=8,
            elinewidth=3,
            capsize=7,
            capthick=2,
        )
        ax.text(mean_wins + 0.35, y, f"{mean_wins:.1f}", va="center", ha="left",
                fontsize=12, color="#24384B", fontweight="bold")

    ax.set_yticks(
        range(len(plot_data)),
        ["GMM mix #1", "Impact-only baseline", "GMM mix #2"],
    )
    ax.set_xlim(46, 64)
    ax.set_xticks(range(46, 65, 2))
    ax.tick_params(axis="both", labelsize=11)
    ax.set_xlabel("Wins in an 82-game simulated season", fontsize=12, labelpad=7)
    ax.set_title("Average wins and simulated P10–P90 range", loc="left",
                 fontsize=15, fontweight="bold", pad=13)
    ax.grid(axis="x", color="#D8E0E8", linewidth=0.8)
    ax.set_axisbelow(True)
    for spine in ["top", "right", "left"]:
        ax.spines[spine].set_visible(False)
    ax.spines["bottom"].set_color("#91A0AE")
    ax.tick_params(axis="y", length=0, pad=10)
    ax.tick_params(axis="x", colors="#52657A")

    fig.tight_layout(pad=1.4)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, bbox_inches="tight", facecolor="white")
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iterations", type=int, default=5000, help="Simulated seasons per schedule template")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--roster-file", type=Path, default=ROSTER_FILE)
    args = parser.parse_args()

    rosters = pd.read_csv(args.roster_file, dtype={"PLAYER_ID": str})
    players, player_season = load_player_net_ratings()
    team_stats = pd.read_csv(TEAM_STATS_FILE, dtype={"TEAM_ID": str})
    historical_features = team_prior_features(players, player_season, team_stats)
    roster_projections, calibration = project_roster_margins(rosters, player_season, historical_features)

    game_logs = pd.read_csv(GAME_LOG_FILE, usecols=["SEASON", "GAME_ID", "GAME_DATE", "TEAM_ID", "TEAM_ABBREVIATION", "MATCHUP", "PTS"])
    team_games = make_team_game_rows(game_logs)
    team_margins, home_advantage, residuals = game_margin_model(team_games)
    summary, schedule_results = run_simulations(
        roster_projections, team_games, team_margins, home_advantage,
        residuals, args.iterations, args.seed,
    )

    calibration["home_court_advantage_points"] = home_advantage
    calibration["game_margin_residual_sd_points"] = float(np.std(residuals, ddof=1))
    calibration["observed_2025_26_games"] = int(team_games["GAME_ID"].nunique())
    calibration["iterations_per_schedule"] = args.iterations
    calibration["random_seed"] = args.seed
    summary = summary.sort_values("avg_82_game_wins", ascending=False)
    summary.to_csv(RESULTS_DIR / "simulation_win_summary.csv", index=False)
    schedule_results.to_csv(RESULTS_DIR / "simulation_schedule_results.csv", index=False)
    pd.DataFrame([calibration]).to_csv(RESULTS_DIR / "simulation_calibration_metrics.csv", index=False)
    figure_path = PROJECT_DIR / "figures" / "preliminary_roster_simulation_top_comparison.png"
    plot_top_roster_comparison(summary, figure_path)

    print("Forecast calibration (trained on 2022-23 through 2024-25; held out 2025-26):")
    print(
        f"teams={calibration['holdout_teams']}, MAE={calibration['holdout_mae_points']:.2f} points/game, "
        f"R2={calibration['holdout_r2']:.3f}"
    )
    print(
        f"Simulating {len(team_margins)} actual teams, 30 schedule templates, "
        f"{args.iterations:,} seasons/template, {int(team_games['GAME_ID'].nunique())} game results for noise calibration."
    )
    print(f"Home-court effect={home_advantage:.2f} points; residual SD={np.std(residuals, ddof=1):.2f} points.")
    print("\nEstimated 82-game wins:")
    print(summary[["roster_type", "projected_neutral_margin_per_game", "avg_82_game_wins", "p10_82_game_wins", "p90_82_game_wins"]].to_string(index=False))
    print(f"\nSaved simulation results under {RESULTS_DIR}")
    print(f"Saved roster comparison graph to {figure_path}")


if __name__ == "__main__":
    main()
