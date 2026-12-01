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

From this project directory, fetch five-player lineup summaries and run the
analysis:

```bash
python fetch_lineups.py
python evaluate_archetypes.py
```

The fetch makes one request per team and season, so it can take a few minutes.
The analysis writes adjusted player-impact estimates, GMM membership
probabilities, conditional cluster associations, and 2025-26 holdout predictions
under `data/`. These outputs are predictive associations; they do not establish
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
metrics, and the top five supported archetype mixes under `data/`. The current
GMM assignments were produced from a GMM fit across all included seasons, so this
first version's lineup holdout is not fully strict. Lineups containing any
player without a GMM assignment are omitted; this mostly excludes low-minute
player-seasons filtered out of the clustering input. Treat the ranked mixes as
exploratory: the model's holdout results should be checked before using them to
select a roster.
This will give you a clean environment in which to work, so that everyone is working on the same thing. 

You can **deactivate** your environment by running:
```
deactivate
```
