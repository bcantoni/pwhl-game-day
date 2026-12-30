# PWHL game-day sheet

## Goal

Create a game-day sheet for the San Jose Sea Lions PWHL hockey team.

## Inspiration

I want something similar to what the San Jose Sharks men’s team provides. See sharks-game-note-short.pdf which has two pages:

1. Game header, players from each team with short stats
2. Roster for each team

## Data Sources

Here are several web pages which have this data. Examine the data to see if some direct JSON requests can provide the information without the need to web scrape.

### thepwhl.com

San Jose roster: https://www.thepwhl.com/en/stats/roster/13/11?league=1
San Jose skater stats: https://www.thepwhl.com/en/stats/player-stats/13/11?sort=gaa&playertype=skater&rookie=no&statstype=standard&page=1&league=1&order_direction=normal&position=skaters
San Jose goalie stats: https://www.thepwhl.com/en/stats/player-stats/13/11?sort=gaa&playertype=goalie&rookie=no&statstype=standard&page=1&league=1&qualified=qualified&order_direction=normal

### magicsheet.ca

This website gets its data from the PWHL website, but I’m including it here in case it’s an easier place to fetch from.

San Jose roster: https://magicsheet.ca/pwhl/sanjose/roster
San Jose stats (skater and goalie combined): https://magicsheet.ca/pwhl/sanjose/stats

## Output format

Ultimately I’d like this in PDF format, but as a starting point we can create a static HTML page which I could then “print to PDF” if I wanted to.

If it’s better to just go direct to PDF, we can evaluate that too.

## Implementation

Create a Python script which I can run for a given game.
