# nba-archetypes-roster-builder

## Setup

If you are planning to run this **locally** and you are using macOS, first make sure that you have Homebrew and `pyenv` installed. You can quickly verify their prescence by running
```
which brew pyenv
```
in the terminal/command line.
#### Installing Homebrew and `pyenv`

Skip this stage if you have Homebrew and `pyenv` installed.

First, install Homebrew from https://brew.sh/, which is a package manager that helps you easily download packages in macOS/Linux/WSL environments.

Next, use Homebrew to install `pyenv`:
```
brew update
brew install openssl readline sqlite3 xz zlib tcl-tk
brew install pyenv
```
and then run the following in your terminal. Replace `~/.zshrc` with `~/.bash_profile` if your Mac is running `bash` rather than `zsh`. 
```
echo 'export PYENV_ROOT="$HOME/.pyenv"' >> ~/.zshrc
echo '[[ -d $PYENV_ROOT/bin ]] && export PATH="$PYENV_ROOT/bin:$PATH"' >> ~/.zshrc
echo 'eval "$(pyenv init - zsh)"' >> ~/.zshrc
```
#### Setting up the virtual environment
Then, run
```
python3 -m venv .venv      
# create a new virtual environment named .venv
```
for a clean environment. Then, **activate** your environment:
```
source .venv/bin/activate
```
and install the required packages from requirements.txt.
```
pip install -r requirements.txt
```

## Archetype performance analysis

The initial analysis estimates player impact from five-player lineup net ratings,
then checks whether six-component GMM archetype mix improves prediction of team
winning percentage after accounting for prior-season player impact. The final
season (2025-26) is held out. GMM posterior probabilities are used as soft role
membership, weighted by each player's share of team minutes.

From this project directory, fetch five-player lineup summaries and salary data,
then run the analysis:

```bash
python fetch_roster_data.py
python evaluate_archetypes.py
```

The lineup fetch makes one request per team and season, so it can take a few
minutes. The combined fetch also downloads the salary/performance CSV used by
the roster builder.
The analysis writes adjusted player-impact estimates, hard GMM assignments,
conditional cluster associations, and 2025-26 holdout predictions
under `data/roster_building/`. These outputs are predictive associations; they do not establish
that an archetype causes wins. The GMM is fit using the standardized feature file
for all included seasons, and the team holdout uses actual season playing-time
shares. This evaluates an unseen season retrospectively, not a preseason
forecast; a stricter holdout would fit GMM and standardization on earlier seasons
only, then assign 2025-26 players to those learned components.

## Hard-cluster lineup model

To predict lineup net rating from hard GMM assignments, run:

```bash
python lineup_archetype_model.py
```

Each player is assigned to their most likely GMM cluster. A lineup is represented
by the number of its five players in each of the six clusters. A random forest
predicts lineup net rating from those counts and prior-season adjusted player
impact. It trains on 2022-23 through 2024-25 and evaluates on 2025-26. The script
also ranks five-player archetype mixes that have enough historical support.

Outputs include hard player-cluster assignments, held-out lineup predictions and
metrics, and the top five supported archetype mixes under `data/roster_building/`. The current
GMM assignments were produced from a GMM fit across all included seasons, so this
first version's lineup holdout is not fully strict. Lineups containing any
player without a GMM assignment are omitted; this mostly excludes low-minute
player-seasons filtered out of the clustering input. Treat the ranked mixes as
exploratory: the model's holdout results should be checked before using them to
select a roster.
You can **deactivate** your environment by running:
```
deactivate
```

## Roster builder

The roster builder uses real NBA data to compare an impact-only baseline with
five 10-player rosters under the same salary budget:

1. An impact-only baseline that maximizes 2024-25 adjusted lineup impact
   weighted by the planned 32/16 player minutes.
2. Five archetype-constrained rosters. Each maximizes the same minutes-weighted
   impact measure while assigning its five starters to one particular ranked
   GMM lineup mix.

The solver uses binary integer optimization, so it finds the best roster for the
stated additive impact objective and constraints instead of relying on a greedy
search. It solves the archetype roster once for each of the five mixes, requiring
enough players in the 10-player roster to form that mix. Five players are tagged
as the corresponding starter lineup, with the other five on the bench. The
baseline tags its five highest-impact players as starters. Each team plan assigns
32 minutes to each starter and 16 to each bench player (240 total player
minutes). Bench players are not yet assigned to specific shared lineups.

The linked salary/performance data is downloaded by `fetch_roster_data.py` in
the analysis setup above. Its source is [joker7216's CSV](https://github.com/joker7216/NBA-Salary-PER-2025-26/blob/main/nba_player_per_vs_salary.csv).

The builder filters to salary year 2025 (the source's 2025-26 season) and joins
salary rows to 2024-25 player totals, hard GMM clusters, and adjusted impact by
normalized player name. It uses 2024-25 cluster and impact inputs to avoid using
2025-26 performance to select the 2025-26 roster. PER is retained as a secondary
comparison metric; it is not the optimization objective.

Run with the salary budget in dollars:

```bash
python build_rosters.py --budget 154647000
```

By default, players need at least 50 minutes in the qualifying historical
lineup samples used to estimate their adjusted impact. This avoids letting a
very sparse estimate dominate the optimizer. You can change that sensitivity
rule with `--min-lineup-minutes`.

The example budget is the [NBA's published 2025-26 salary cap](https://pr.nba.com/nba-salary-cap-2025-26-season/); change it to compare other
budget levels. This is a simplified cap constraint for a 10-player rotation,
not a full NBA payroll/CBA model. Outputs include the joined candidate audit,
the baseline and five archetype rosters, their 32/16 minute assignments, the
chosen mix for each, solver status, and a summary under `data/roster_building/`. Names without matched player
statistics, GMM cluster, or adjusted impact are excluded so all rosters use the
same pool. Results remain exploratory because the held-out lineup model
currently has weak predictive performance, and the GMM was fit using all
included seasons.

## 2025-26 season simulation

After building the rosters, simulate each one against the completed 2025-26
league data:

```bash
python simulate_season.py --iterations 5000
```

The simulator estimates each custom roster's neutral-court margin from its
32/16-minute-weighted 2024-25 player NET_RATING. A linear calibration maps that
roster measure to team points per game margin; it is trained on 2022-23 through
2024-25 team seasons and checked on the 30 teams in 2025-26. It then plays 82
games using each of the 30 actual 2025-26 team schedules as a schedule template.
Opponent strength comes from each opponent's final 2025-26 point margin, and
home-court effect and game-to-game score noise are estimated from the 1,230
actual 2025-26 regular-season games. The default run simulates 5,000 seasons for
each of the 30 schedules per roster.

Outputs are `data/roster_building/simulation_win_summary.csv`,
`data/roster_building/simulation_schedule_results.csv`, and
`data/roster_building/simulation_calibration_metrics.csv`. The run also creates
`figures/preliminary_roster_simulation_top_comparison.png`. The 2025-26 holdout calibration has a
3.46-point-per-game MAE and R-squared of 0.44 across 30 teams. This is a
retrospective what-if simulation: opponent strengths and game noise use final
2025-26 results, and the calibration features for historical teams use their
realized season minutes. It is not a preseason forecast, and the projected wins
are estimates rather than actual wins.

## Data folders

Raw NBA tables stay in `data/`. Feature-preparation outputs stay in
`data/processed/`. Lineup, salary, roster-optimization, archetype-model, and
simulation CSVs are grouped in `data/roster_building/`.
