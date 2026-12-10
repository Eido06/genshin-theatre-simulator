# Genshin Theatre Simulator

A simulation engine for analyzing team compositions and gameplay strategies in the mobile game Genshin Impact's "Theatre" mode.

### Overview
This project implements a Monte Carlo simulation framework that models the core mechanics of Genshin Impact's Theatre mode, including:
- Elemental reaction tiering and synergy bonuses
- Character-specific kit effects and elemental locks
- Shop economy with Brilliant Blessings and recruitment decisions
- Opponent matchup awareness and team composition scoring
- Arcana challenge integration

### Key Features
- Team Selection Engine: Greedy policy-based team selection that evaluates compositions based on elemental reactions, character kits, and synergy bonuses
- Economy Model: Simulates the shop phase with Fantasia Flowers, event cards, and reaction upgrades
- Performance Optimized: Parallel execution capable of running ~5 runs/sec on modern hardware
- Data-Driven: Uses character data from data/characters.json and season information from data/season.json
Technical Details

The simulator uses a combination of:
- Invariant 8 reaction tiering system with hard gates and soft bonuses
- Lookahead policies for team and economy decisions
- CRN-based deterministic simulation ensuring reproducible results
- Combinatorial search for optimal team compositions
- Statistical anchoring to validate model behavior

### Usage
Run simulations using python main.py with options:
- --run: Execute a single simulation run
- --many: Run multiple simulations with statistical output
- --editor: Launch the season and character editors
- --test: Run unit tests

The project includes:
- main.py: Entry point for running simulations
- models.py: Core data structures and game models
- policies.py: Decision-making logic for team, recruit, and economy choices
- economy.py: Shop phase simulation and resource management
- tools/: Character data validation and roster building utilities

### Repository Structure

├── main.py                # Main entry point
├── models.py              # Game model definitions
├── policies.py            # Decision-making policies
├── economy.py             # Economy and shop simulation
├── data/                  # Data files (characters, season)
├── tools/                 # Utility scripts
├── docs/                  # Documentation and history
└── test_anchors.py        # Validation tests

### Performance
- Single-threaded: ~591ms/run
- Parallel (6-core): ~203ms/run (~4.9 runs/sec)
- Optimized with memoization, incremental team evaluation, and CRN-based determinism

### Dependencies
Python 3.10+, standard library modules only. Uses numpy for performance optimization where beneficial.