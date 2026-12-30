# PWHL Game Day

PWHL game-day sheet generator. Makes a printable three-page sheet for a San Jose Sea Lions game:

1. Game details, both teams' records, player stats, officials and that day's PWHL schedule
2. Both rosters, injured players and active scoring streaks
3. Both teams' season schedules and results (no pre-season games)

Sample PDF game-day sheet:

<img alt="Sample game-day PDF for Sea Lions" src="image.png" width="700" />

## Usage

Needs Python 3.11 or newer and nothing else to install. The PDF is made with Google Chrome (or
Brave or Edge); without one of them you still get the HTML file to print yourself.

```
python gamesheet.py                    # next game
python gamesheet.py --date 2027-01-03  # game on a date
python gamesheet.py --game 406         # game by PWHL ID
python gamesheet.py --no-pdf           # HTML only
```

Files are written to `output/`, for example `output/2026-12-30-BOS-at-SJ.pdf`.

Run it close to game time. Page 1 lists the dressed lineup once the league posts it, and the full
active roster before that.

## Reading the sheet

- Records use the PWHL order: regulation wins, OT/shootout wins, OT/shootout losses, regulation losses.
- A goalie's OT column includes shootout losses.
- Streaks are two or more games in a row; games a player missed don't end a streak.
- For past games, the lineup and streaks are from that game, but stats, records, rosters,
  injuries and schedules are current.

## Data sources

- Everything except injuries comes from the HockeyTech JSON feed behind thepwhl.com. It has no
  player weights or assistant coaches.
- Injuries are read from the [magicsheet.ca](https://magicsheet.ca/pwhl/injuries) web page. If that
  fails, the sheet says the list is unavailable.

Finished box scores are kept in `.cache/`, which is safe to delete.

## Tests

```
python -m unittest
```

## Credits

Built with [Claude Code](https://claude.com/claude-code) using Claude Opus 5.6.
