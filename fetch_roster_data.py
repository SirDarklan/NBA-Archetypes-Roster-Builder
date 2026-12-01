"""Fetch lineup and salary inputs for the roster-building workflow."""

import argparse
from pathlib import Path
import shutil
import time

import pandas as pd
import requests
from nba_api.stats.endpoints import LeagueDashLineups


PROJECT_DIR = Path(__file__).resolve().parent
DATA_DIR = PROJECT_DIR / "data"
RESULTS_DIR = DATA_DIR / "roster_building"
TEAM_STATS_FILE = DATA_DIR / "team_stats.csv"
LINEUP_FILE = RESULTS_DIR / "lineup_stats.csv"
LINEUP_PARTIAL_FILE = RESULTS_DIR / "lineup_stats_partial.csv"
SALARY_FILE = RESULTS_DIR / "nba_salary_per_2025_26.csv"
SOURCE_URL = (
    "https://raw.githubusercontent.com/joker7216/NBA-Salary-PER-2025-26/"
    "main/nba_player_per_vs_salary.csv"
)
SEASONS = ["2021-22", "2022-23", "2023-24", "2024-25", "2025-26"]


def fetch_salary_data():
    """Download source salary and prior-season PER data."""
    response = requests.get(SOURCE_URL, timeout=30)
    response.raise_for_status()
    if not response.text.startswith("player,salary_year,salary,"):
        raise ValueError("The salary source columns changed; inspect the downloaded file before using it.")
    SALARY_FILE.write_bytes(response.content)
    print(f"Saved salary and performance data to {SALARY_FILE}")


def fetch_lineup_data():
    """Download five-player lineup summaries, resuming completed team-seasons."""
    teams = pd.read_csv(TEAM_STATS_FILE, dtype={"TEAM_ID": str})
    existing_path = LINEUP_PARTIAL_FILE if LINEUP_PARTIAL_FILE.exists() else LINEUP_FILE
    completed = set()
    if existing_path.exists():
        old = pd.read_csv(existing_path, usecols=["SEASON", "TEAM_ID"], dtype={"TEAM_ID": str})
        completed = set(zip(old["SEASON"].astype(str), old["TEAM_ID"].astype(str)))
        print(f"Resuming after {len(completed)} completed team-seasons.")

    # Seed the partial file with the completed download so a resumed run keeps
    # earlier rows when it replaces the final CSV.
    if existing_path == LINEUP_FILE and LINEUP_FILE.exists():
        shutil.copy2(LINEUP_FILE, LINEUP_PARTIAL_FILE)

    for season in SEASONS:
        season_teams = teams.loc[
            teams["SEASON"].astype(str) == season, "TEAM_ID"
        ].dropna().unique()
        for raw_team_id in season_teams:
            team_id = int(float(raw_team_id))
            key = (season, str(team_id))
            if key in completed:
                continue

            print(f"Downloading {season} team {team_id} five-player lineups...")
            for attempt in range(1, 4):
                try:
                    endpoint = LeagueDashLineups(
                        season=season,
                        season_type_all_star="Regular Season",
                        group_quantity=5,
                        measure_type_detailed_defense="Advanced",
                        per_mode_detailed="Totals",
                        team_id_nullable=team_id,
                        timeout=25,
                    )
                    frame = endpoint.get_data_frames()[0]
                    break
                except Exception as error:
                    if attempt == 3:
                        raise RuntimeError(
                            f"Request failed for {season}, team {team_id}. "
                            f"Progress is saved in {LINEUP_PARTIAL_FILE}."
                        ) from error
                    print(f"Request failed (attempt {attempt}/3); retrying shortly.")
                    time.sleep(2 * attempt)

            frame["SEASON"] = season
            frame.to_csv(
                LINEUP_PARTIAL_FILE,
                mode="a" if LINEUP_PARTIAL_FILE.exists() else "w",
                header=not LINEUP_PARTIAL_FILE.exists(),
                index=False,
            )
            completed.add(key)
            time.sleep(1.2)

    LINEUP_PARTIAL_FILE.replace(LINEUP_FILE)
    print(f"Saved lineup data to {LINEUP_FILE}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--lineups-only", action="store_true", help="Fetch lineup data without downloading salaries")
    mode.add_argument("--salary-only", action="store_true", help="Download salary data without fetching lineups")
    args = parser.parse_args()

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    if not args.lineups_only:
        fetch_salary_data()
    if not args.salary_only:
        fetch_lineup_data()


if __name__ == "__main__":
    main()
