"""Download five-player lineup summaries needed for adjusted player impact.

Run from this project directory after installing requirements.txt. The NBA Stats
endpoint is rate limited in practice, so requests are spaced out and saved by
season in one reproducible CSV.
"""

from pathlib import Path
import time

import pandas as pd
from nba_api.stats.endpoints import LeagueDashLineups


PROJECT_DIR = Path(__file__).resolve().parent
SEASONS = ["2021-22", "2022-23", "2023-24", "2024-25", "2025-26"]


def main():
    teams = pd.read_csv(PROJECT_DIR / "data" / "team_stats.csv")
    output = PROJECT_DIR / "data" / "lineup_stats.csv"
    partial = PROJECT_DIR / "data" / "lineup_stats_partial.csv"
    existing_path = partial if partial.exists() else output
    completed = set()
    if existing_path.exists():
        old = pd.read_csv(existing_path, usecols=["SEASON", "TEAM_ID"])
        completed = set(zip(old["SEASON"].astype(str), old["TEAM_ID"].astype(str)))
        print(f"Resuming after {len(completed)} completed team-seasons.")

    for season in SEASONS:
        season_teams = teams.loc[teams["SEASON"] == season, "TEAM_ID"].dropna().unique()
        for team_id in season_teams:
            key = (season, str(int(team_id)))
            if key in completed:
                continue
            print(f"Downloading {season} team {team_id} five-player lineups...")
            frame = None
            for attempt in range(1, 4):
                try:
                    endpoint = LeagueDashLineups(
                        season=season,
                        season_type_all_star="Regular Season",
                        group_quantity=5,
                        measure_type_detailed_defense="Advanced",
                        per_mode_detailed="Totals",
                        team_id_nullable=int(team_id),
                        timeout=25,
                    )
                    frame = endpoint.get_data_frames()[0]
                    break
                except Exception as error:
                    if attempt == 3:
                        raise RuntimeError(
                            f"Request failed for {season}, team {team_id}. "
                            f"Progress is saved in {partial}."
                        ) from error
                    print(f"Request failed (attempt {attempt}/3); retrying shortly.")
                    time.sleep(2 * attempt)
            frame["SEASON"] = season
            frame.to_csv(
                partial,
                mode="a" if partial.exists() else "w",
                header=not partial.exists(),
                index=False,
            )
            completed.add(key)
            time.sleep(1.2)

    partial.replace(output)
    print(f"Saved lineup data to {output}")


if __name__ == "__main__":
    main()
