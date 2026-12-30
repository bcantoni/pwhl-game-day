#!/usr/bin/env python3
"""Build a printable three-page game-day sheet for a San Jose Sea Lions (PWHL) game.

    python gamesheet.py                     next Sea Lions game
    python gamesheet.py --date 2027-01-03   the game on that date
    python gamesheet.py --game 406          a specific game ID

Uses only the standard library. See README.md for the data sources.
"""

import argparse
import base64
import html
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
CACHE_DIR = ROOT / ".cache"
PACIFIC = ZoneInfo("America/Los_Angeles")
TEAM_ID = "13"  # San Jose Sea Lions

FEED_URL = "https://lscluster.hockeytech.com/feed/index.php"
FEED_AUTH = {"key": "446521baf8c38984", "client_code": "pwhl"}  # public key used by thepwhl.com
INJURIES_URL = "https://magicsheet.ca/pwhl/injuries"

# Team ID -> (bar color, accent color), taken from the team logos.
TEAM_COLORS = {
    "1": ("#305551", "#AED9D1"),  # Boston Fleet
    "2": ("#282363", "#9E7DB8"),  # Minnesota Frost
    "3": ("#872A37", "#0E2343"),  # Montréal Victoire
    "4": ("#01B7B1", "#D9892E"),  # New York Sirens
    "5": ("#A51D30", "#CF9B32"),  # Ottawa Charge
    "6": ("#F8C114", "#1C2838"),  # Toronto Sceptres
    "8": ("#0A5357", "#8CB7C9"),  # Seattle Torrent
    "9": ("#10457F", "#B28D5F"),  # Vancouver Goldeneyes
    "10": ("#1A1A1A", "#B8383A"),  # Detroit Clutch
    "11": ("#52121B", "#D1942F"),  # Hamilton Havoc
    "12": ("#676F34", "#EDB02B"),  # Vegas Vanguards
    "13": ("#0A233E", "#F7941E"),  # San Jose Sea Lions
}
DEFAULT_COLORS = ("#444444", "#999999")

COUNTRY_CODES = {
    "Austria": "AUT", "Canada": "CAN", "China": "CHN", "Czechia": "CZE", "Czech Republic": "CZE",
    "Denmark": "DEN", "Finland": "FIN", "France": "FRA", "Germany": "GER", "Hungary": "HUN",
    "Italy": "ITA", "Japan": "JPN", "Norway": "NOR", "Russia": "RUS", "Slovakia": "SVK",
    "Sweden": "SWE", "Switzerland": "SUI", "United Kingdom": "GBR", "United States": "USA",
}

INJURY_STATUSES = {"DTD", "IR", "IR+", "LTIR"}
MIN_LINEUP_SKATERS = 10  # fewer than this means the lineup is still being entered

CHROME_PATHS = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
]


class SheetError(Exception):
    """A problem that stops the sheet from being built."""


def warn(message):
    print(f"warning: {message}", file=sys.stderr)


# ---------------------------------------------------------------- fetching

def fetch(url, attempts=3):
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (gamesheet)"})
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.read()
        except OSError as err:  # includes URLError and timeouts
            client_error = isinstance(err, urllib.error.HTTPError) and err.code < 500
            if attempt == attempts or client_error:
                raise
            time.sleep(attempt)


def feed(name, **params):
    """Call the HockeyTech feed and return the decoded JSON."""
    query = {"feed": name, **FEED_AUTH, "fmt": "json", "lang": "en", **params}
    try:
        text = fetch(f"{FEED_URL}?{urllib.parse.urlencode(query)}").decode("utf-8").strip()
        if text.startswith("("):  # statviewfeed wraps its JSON in parentheses
            text = text[1:].rstrip(";").removesuffix(")")
        return json.loads(text)
    except (OSError, ValueError) as err:
        if params.get("view") == "gameSummary" and getattr(err, "code", None) == 404:
            raise SheetError(f"game {params['game_id']} was not found") from err
        raise SheetError(f"PWHL feed request failed ({params.get('view')}): {err}") from err


def modulekit(section, **params):
    data = feed("modulekit", **params).get("SiteKit", {})
    if section not in data:
        raise SheetError(f"PWHL feed returned no {section} data")
    return data[section]


def get_schedule(season_id):
    games = modulekit("Schedule", view="schedule", season_id=season_id)
    return sorted(games, key=lambda g: (g["GameDateISO8601"], int(g["id"])))


def get_standings(season_id):
    rows = modulekit("Statviewtype", view="statviewtype", stat="conference",
                     type="standings", season_id=season_id)
    return {r["team_id"]: r for r in rows if "team_id" in r}


def get_teams(season_id):
    rows = modulekit("Teamsbyseason", view="teamsbyseason", season_id=season_id)
    return {r["id"]: r for r in rows}


def get_roster(team_id, season_id):
    """Return (active players, staff). Staff arrive as a list nested among the players."""
    rows = modulekit("Roster", view="roster", team_id=team_id, season_id=season_id)
    players = [r for r in rows if isinstance(r, dict) and r.get("active") == "1"]
    staff = [person for r in rows if isinstance(r, list) for person in r]
    return players, staff


def get_stats(team_id, season_id, position):
    """Season stats by player ID, without the 'Empty Net' and 'Totals' rows."""
    data = feed("statviewfeed", view="players", season=season_id, team=team_id, position=position,
                rookies=0, statsType="standard", sort="points", qualified="all",
                league_id=1, site_id=0, first=0, limit=500)
    try:
        rows = [item["row"] for item in data[0]["sections"][0]["data"]]
    except (KeyError, IndexError, TypeError) as err:
        raise SheetError(f"unexpected {position} stats format from the PWHL feed") from err
    return {r["player_id"]: r for r in rows if r.get("player_id")}


def get_summary(game_id):
    return feed("statviewfeed", view="gameSummary", game_id=game_id, league_id=1, site_id=0)


def get_final_summary(game):
    """Box score of a finished game, cached until the league modifies the game."""
    stamp = re.sub(r"\D", "", game.get("last_modified") or "")
    path = CACHE_DIR / f"game-{game['id']}-{stamp}.json"
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            pass  # damaged cache file: fetch it again
    summary = get_summary(game["id"])
    if stamp and str(summary.get("details", {}).get("final")) == "1":
        CACHE_DIR.mkdir(exist_ok=True)
        path.write_text(json.dumps(summary), encoding="utf-8")
    return summary


def get_injuries():
    """Injured players from magicsheet.ca, or None if they can't be read."""
    try:
        injuries = parse_injuries(fetch(INJURIES_URL).decode("utf-8"))
    except (OSError, ValueError) as err:
        warn(f"could not load injuries from magicsheet.ca: {err}")
        return None
    if not injuries:
        warn("found no injuries on magicsheet.ca; the page layout may have changed")
        return None
    return injuries


def get_logo(url):
    """Logo as a data URI so the HTML file stands alone, or None."""
    try:
        data = fetch(url)
    except (OSError, ValueError) as err:
        warn(f"could not load logo {url}: {err}")
        return None
    # The feed serves some PNGs with a .jpg name, so check the bytes.
    kind = "png" if data.startswith(b"\x89PNG") else "jpeg"
    return f"data:image/{kind};base64,{base64.b64encode(data).decode('ascii')}"


# ---------------------------------------------------------------- parsing and formatting

def parse_injuries(page):
    """Read the injury cards by their text order, so styling changes don't matter."""
    injuries = []
    for card in page.split('class="inj-card"')[1:]:
        link = re.search(r'href="/pwhl/player/(\d+)/[^"]*"[^>]*>(.*?)</a>', card, re.S)
        if not link:
            continue
        name = html.unescape(re.sub(r"<[^>]+>", "", link.group(2))).strip()
        # Drop the card's own unfinished tag, then split what is left into text pieces.
        text = card.split(">", 1)[-1]
        pieces = [html.unescape(p).strip() for p in re.split(r"<[^>]*>", text)]
        pieces = [p for p in pieces if p]
        if name not in pieces:
            continue
        at = pieces.index(name)
        status = next((p for p in pieces[:at] if p in INJURY_STATUSES), None)
        if status is None or len(pieces) < at + 5:
            continue
        position, team, _abbreviation, injury = pieces[at + 1:at + 5]
        outlook = ""
        if len(pieces) > at + 6 and pieces[at + 5] == "\N{CLOCK FACE ONE OCLOCK}":
            outlook = pieces[at + 6].split(". ")[0].rstrip(".")  # first sentence fits one line
        injuries.append({"id": link.group(1), "name": name, "position": position, "team": team,
                         "status": status, "injury": injury, "outlook": outlook})
    return injuries


def format_result(game, team_id):
    """'W 5-3' or 'L 2-3 SO' for a finished game, otherwise the Pacific start time."""
    if game["final"] != "1":
        return start_time(game)
    ours, theirs = int(game["home_goal_count"]), int(game["visiting_goal_count"])
    if game["visiting_team"] == team_id:
        ours, theirs = theirs, ours
    extra = game["game_status"].removeprefix("Final")  # '', ' OT' or ' SO'
    return f"{'W' if ours > theirs else 'L'} {ours}-{theirs}{extra}"


def plain(text):
    """Lowercase without accents, for comparing names across sites."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower().strip()


def height_inches(text):
    match = re.match(r"\s*(\d+)\D+(\d+)", text or "")
    return int(match[1]) * 12 + int(match[2]) if match else None


def format_height(inches):
    return "" if inches is None else f"{inches // 12}' {inches % 12}\""


def format_birthplace(town, province, country):
    """'Menomonie, WI' + 'United States' -> 'Menomonie, WI, USA'."""
    code = COUNTRY_CODES.get(country, country)
    parts = [p.strip() for p in (town or "").split(",") if p.strip()]
    while len(parts) > 1 and parts[-1] in (country, code):
        parts.pop()
    if len(parts) == 1 and province and code in ("USA", "CAN"):
        parts.append(province.strip())
    if code:
        parts.append(code)
    return ", ".join(parts)


def parse_date(text):
    try:
        return date.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def format_date(day):
    return f"{day:%b} {day.day}, {day.year}" if day else ""


def average_age(birthdates, on_day):
    ages = [(on_day - born).days / 365.25 for born in birthdates if born]
    return sum(ages) / len(ages) if ages else None


def start_time(game):
    """Pacific start time such as '7:00 PM', or 'TBD'."""
    if game.get("date_tbd") == "1" or game.get("time_tbd") == "1":
        return "TBD"
    start = datetime.fromisoformat(game["GameDateISO8601"]).astimezone(PACIFIC)
    return f"{start.hour % 12 or 12}:{start:%M %p}"


def format_record(row):
    """PWHL order: regulation wins, OT/SO wins, OT/SO losses, regulation losses."""
    keys = ("regulation_wins", "non_reg_wins", "non_reg_losses", "reg_losses")
    return " - ".join(row[k] for k in keys)


def format_save_pct(value):
    return value[1:] if value.startswith("0.") else value


def text_color(background):
    """Black or white, whichever contrasts better with the background."""
    def linear(channel):
        c = int(channel, 16) / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (linear(background[i:i + 2]) for i in (1, 3, 5))
    luminance = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return "#FFFFFF" if 1.05 / (luminance + 0.05) > (luminance + 0.05) / 0.05 else "#000000"


# ---------------------------------------------------------------- game logic

def involves(game, team_id):
    return team_id in (game["home_team"], game["visiting_team"])


def pick_game(games, on_date=None, today=None):
    """The team's game on a date, or its next unfinished game from today on."""
    for game in games:
        if not involves(game, TEAM_ID):
            continue
        if on_date:
            if game["date_played"] == on_date.isoformat():
                return game
        elif game["final"] != "1" and game["date_played"] >= today.isoformat():
            return game
    return None


def find_game(args):
    """Return (game, season, league schedule for that season)."""
    seasons = modulekit("Seasons", view="seasons")
    today = datetime.now(PACIFIC).date()

    if args.game:
        details = get_summary(args.game).get("details") or {}
        season = next((s for s in seasons if s["season_id"] == str(details.get("seasonId"))), None)
        if season is None:
            raise SheetError(f"game {args.game} was not found")
        schedule = get_schedule(season["season_id"])
        game = next((g for g in schedule if g["id"] == str(args.game)), None)
        if game is None or not involves(game, TEAM_ID):
            raise SheetError(f"game {args.game} is not a Sea Lions game")
        return game, season, schedule

    first_day = (args.date or today).isoformat()
    upcoming = sorted((s for s in seasons if s["end_date"] >= first_day),
                      key=lambda s: s["start_date"])
    for season in upcoming:
        if args.date and season["start_date"] > first_day:
            continue
        schedule = get_schedule(season["season_id"])
        game = pick_game(schedule, args.date, today)
        if game:
            return game, season, schedule

    if not args.date:
        raise SheetError("no upcoming Sea Lions game is scheduled")
    message = f"no Sea Lions game on {args.date}"
    for season in upcoming:
        later = pick_game(get_schedule(season["season_id"]), today=max(args.date, today))
        if later:
            message += (f"; the next one is {later['date_played']} "
                        f"({later['visiting_team_code']} at {later['home_team_code']})")
            break
    raise SheetError(message)


def game_numbers(schedule, game, team_id):
    """(team game number, home or road game number) for this game."""
    at_home = game["home_team"] == team_id
    total = same_side = 0
    for g in schedule:
        if involves(g, team_id):
            total += 1
            same_side += (g["home_team"] == team_id) == at_home
        if g["id"] == game["id"]:
            break
    return total, same_side


def compute_streaks(box_scores, minimum=2):
    """Active goal, assist and point streaks.

    box_scores runs newest first; each is {player_id: (goals, assists)} for the
    skaters who dressed. A game the player missed neither extends nor ends a streak.
    """
    streaks = {"goals": [], "assists": [], "points": []}
    tests = {"goals": lambda g, a: g, "assists": lambda g, a: a, "points": lambda g, a: g + a}
    for player_id in {pid for box in box_scores for pid in box}:
        played = [box[player_id] for box in box_scores if player_id in box]
        for kind, scored in tests.items():
            run = []
            for goals, assists in played:
                if not scored(goals, assists):
                    break
                run.append((goals, assists))
            if len(run) >= minimum:
                streaks[kind].append({"id": player_id, "games": len(run),
                                      "goals": sum(g for g, _ in run),
                                      "assists": sum(a for _, a in run)})
    return streaks


def side_of(summary, team_id):
    for side in ("homeTeam", "visitingTeam"):
        if str(summary.get(side, {}).get("info", {}).get("id")) == team_id:
            return summary[side]
    raise SheetError(f"team {team_id} is missing from a game summary")


def team_streaks(schedule, game, team_id):
    before = []
    for g in schedule:
        if g["id"] == game["id"]:
            break
        if involves(g, team_id) and g["final"] == "1":
            before.append(g)
    with ThreadPoolExecutor(4) as pool:
        summaries = list(pool.map(get_final_summary, reversed(before)))
    return compute_streaks([
        {str(p["info"]["id"]): (int(p["stats"]["goals"]), int(p["stats"]["assists"]))
         for p in side_of(summary, team_id)["skaters"]}
        for summary in summaries])


def lineup_ids(side):
    """IDs of dressed players, or None until the lineup is posted."""
    skaters, goalies = side.get("skaters") or [], side.get("goalies") or []
    if len(skaters) < MIN_LINEUP_SKATERS or not goalies:
        return None
    return {str(p["info"]["id"]) for p in skaters + goalies}


def split_roster(players, injuries, dressed):
    """Return (active players, injured list). Dressed players always count as active."""
    injured = [i for i in injuries if i["id"] not in (dressed or ())]
    injured_ids = {i["id"] for i in injured}
    return [p for p in players if p["id"] not in injured_ids], injured


def player_from_roster(row):
    return {"id": row["id"], "number": row["tp_jersey_number"], "name": row["name"].strip(),
            "position": row["position"], "height": height_inches(row["height"]),
            "shoots": row["shoots"], "born": parse_date(row["birthdate"]),
            "birthplace": format_birthplace(row["birthtown"], row["birthprov"], row["birthcntry"])}


def player_from_lineup(entry):
    info = entry["info"]
    return {"id": str(info["id"]), "number": str(info["jerseyNumber"]),
            "name": f"{info['firstName']} {info['lastName']}".strip(), "position": info["position"]}


def by_number(player):
    number = str(player.get("number") or "")
    return (int(number) if number.isdigit() else 999, player["name"])


def build_team(team_id, game, season_id, schedule, summary, info, standing, injuries):
    side = side_of(summary, team_id)
    rows, staff = get_roster(team_id, season_id)
    roster = sorted(map(player_from_roster, rows), key=by_number)
    by_id = {p["id"]: p for p in roster}

    team_injuries = [i for i in injuries or [] if plain(i["team"]) == plain(info["name"])]
    dressed = lineup_ids(side)
    active, injured = split_roster(roster, team_injuries, dressed)
    injured = sorted(({**i, "number": by_id.get(i["id"], {}).get("number", "")} for i in injured),
                     key=by_number)

    if dressed:
        # Roster details win, but a late call-up may only be in the lineup.
        listed = [by_id.get(p["id"], p)
                  for p in map(player_from_lineup, side["skaters"] + side["goalies"])]
        listed.sort(key=by_number)
    else:
        listed = active

    streaks = team_streaks(schedule, game, team_id)
    for kind, entries in streaks.items():
        entries = [{**s, "name": by_id[s["id"]]["name"]} for s in entries if s["id"] in by_id]
        streaks[kind] = sorted(entries, key=lambda s: (-s["games"], -s["goals"] - s["assists"],
                                                       s["name"]))

    team_game, side_game = game_numbers(schedule, game, team_id)
    return {
        "id": team_id, "name": info["name"], "code": info["code"],
        "logo": get_logo(info["team_logo_url"]),
        "colors": TEAM_COLORS.get(team_id, DEFAULT_COLORS),
        "home": game["home_team"] == team_id,
        "team_game": team_game, "side_game": side_game, "standing": standing,
        "lineup_posted": bool(dressed), "listed": listed,
        "active": active, "injured": injured, "streaks": streaks,
        "games": [g for g in schedule if involves(g, team_id)],
        "staff": [(s["role"], s["name"]) for s in staff],
        "skater_stats": get_stats(team_id, season_id, "skaters"),
        "goalie_stats": get_stats(team_id, season_id, "goalies"),
    }


def build_sheet(game, season, schedule):
    season_id = season["season_id"]
    with ThreadPoolExecutor(8) as pool:
        summary_job = pool.submit(get_summary, game["id"])
        standings_job = pool.submit(get_standings, season_id)
        teams_job = pool.submit(get_teams, season_id)
        injuries_job = pool.submit(get_injuries)
        summary, info = summary_job.result(), teams_job.result()
        injuries = injuries_job.result()
        try:
            standings = standings_job.result()
        except SheetError as err:
            warn(f"records unavailable: {err}")
            standings = {}

        opponent = game["visiting_team"] if game["home_team"] == TEAM_ID else game["home_team"]
        jobs = [pool.submit(build_team, team_id, game, season_id, schedule, summary,
                            info[team_id], standings.get(team_id), injuries)
                for team_id in (TEAM_ID, opponent)]
        teams = [job.result() for job in jobs]

    return {
        "game": game, "season": season, "teams": teams,
        "day": date.fromisoformat(game["date_played"]),
        "day_games": [g for g in schedule if g["date_played"] == game["date_played"]],
        "referees": summary.get("referees") or [], "linespersons": summary.get("linesmen") or [],
        "injuries_loaded": injuries is not None,
        "made": datetime.now(PACIFIC),
    }


# ---------------------------------------------------------------- HTML

CSS = """
@page { size: letter portrait; margin: 0.4in; }
* { box-sizing: border-box; }
html { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
body { margin: 0; color: #111; font: 8.5pt/1.25 Arial, Helvetica, sans-serif; }
.page { position: relative; width: 7.7in; height: 10.15in; margin: 0 auto; }
.page + .page { break-before: page; }
@media screen {
  body { background: #ddd; padding: 0.25in 0; }
  .page { width: 8.5in; height: 11in; padding: 0.4in; margin-bottom: 0.25in; background: #fff; }
}
table { width: 100%; border-collapse: collapse; table-layout: fixed; }
th, td { padding: 0 3pt; text-align: center; white-space: nowrap; overflow: hidden;
  text-overflow: ellipsis; font-variant-numeric: tabular-nums; }
th { font-weight: 700; }
td { border-bottom: 0.5pt solid #bbb; }
.l { text-align: left; }
.bar { background: var(--bar); color: var(--on-bar); font-weight: 700; }
.cols { display: grid; grid-template-columns: 1fr 1fr; gap: 0.12in; }

.masthead { display: grid; grid-template-columns: 1.1in 1fr 1.1in; align-items: center;
  text-align: center; height: 1in; }
.masthead img { max-width: 1in; max-height: 0.95in; }
.masthead h1 { margin: 0; font-size: 17pt; line-height: 1.2; }
.masthead p { margin: 2pt 0 0; font-size: 9.5pt; }
.gameline { display: flex; justify-content: space-between; margin-top: 5pt; padding: 4pt 8pt;
  border-top: 1.5pt solid #111; background: #d4d4d4; font-size: 11pt; font-weight: 700; }
.record { display: flex; justify-content: space-between; min-height: 0.68in; padding: 5pt 8pt;
  background: #eee; border-top: 4pt solid var(--bar); border-bottom: 2pt solid var(--accent);
  font-weight: 700; font-size: 8pt; line-height: 1.4; }
.record strong { display: block; font-size: 11.5pt; }
.record div + div { text-align: right; }
.label { margin: 5pt 0 2pt; font-weight: 700; font-size: 8.5pt; }
.stats { margin-bottom: 5pt; }
.stats th, .stats td { height: 12.6pt; }
.people { margin-top: 3pt; }
.people td { height: 12.6pt; }
.people td:last-child { text-align: right; }
.block { margin-top: 7pt; --bar: #d4d4d4; --on-bar: #111; }
.block .bar { padding: 2pt 6pt; }
.officials { display: grid; grid-template-columns: 1fr 1fr; gap: 0.12in; padding: 3pt 6pt; }
.games { display: grid; grid-template-columns: repeat(4, 1fr); }
.games div { padding: 2pt; border: 0.5pt solid #999; margin: 0 -0.5pt -0.5pt 0; text-align: center; }
footer { position: absolute; left: 0; right: 0; bottom: 0; color: #555; font-size: 6.5pt;
  text-align: center; }
@media screen { footer { bottom: 0.3in; } }

/* Table borders add to the row height, so the text line is a little shorter than the row. */
.rosters { font-size: calc(var(--row) * 0.74); line-height: calc(var(--row) - 1pt); }
.rosters footer { line-height: 1.25; }
.rosters section + section { margin-top: 7pt; }
.rosters h2, .schedules h2 { display: flex; align-items: center; gap: 6pt; height: 19pt; margin: 0;
  font-size: 12.5pt; border-bottom: 2pt solid var(--accent); }
.rosters h2 img, .schedules h2 img { height: 17pt; }
.rosters th, .rosters td { height: var(--row); }
.head, .total td { background: #e4e4e4; font-weight: 700; }
.streaks { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 0.12in; margin-top: 3pt; }
.streaks > div > div { padding: 0 4pt; white-space: nowrap; overflow: hidden;
  text-overflow: ellipsis; }
.streaks .bar { background: #e4e4e4; color: #111; }

.schedules th, .schedules td { height: 17pt; }
.schedules .this-game td { background: #e4e4e4; font-weight: 700; }
"""


def esc(value):
    return html.escape(str(value if value is not None else ""))


def cells(values, left=(), tag="td"):
    return "".join(f'<{tag}{" class=l" if i in left else ""}>{esc(v)}</{tag}>'
                   for i, v in enumerate(values))


def table(headers, rows, widths, left=(), css="stats"):
    columns = "".join(f'<col style="width:{w}">' if w else "<col>" for w in widths)
    body = "".join(f"<tr>{cells(r, left)}</tr>" for r in rows)
    return (f'<table class="{css}"><colgroup>{columns}</colgroup>'
            f'<tr class="bar">{cells(headers, left, "th")}</tr>{body}</table>')


def team_style(team):
    bar, accent = team["colors"]
    return f"--bar:{bar};--on-bar:{text_color(bar)};--accent:{accent}"


def logo_img(team):
    return f'<img src="{team["logo"]}" alt="{esc(team["name"])} logo">' if team["logo"] else ""


def goalie_row(player, stats):
    s = stats.get(player["id"])
    if not s or s.get("games_played") in (None, "", "0"):
        return [player["number"], player["name"], 0, 0, 0, 0, "-", "-"]
    overtime = int(s.get("ot_losses") or 0) + int(s.get("shootout_losses") or 0)
    return [player["number"], player["name"], s["games_played"], s["wins"], s["losses"], overtime,
            s["goals_against_average"], format_save_pct(s["save_percentage"])]


def skater_row(player, stats):
    s = stats.get(player["id"], {})
    keys = ("games_played", "goals", "assists", "points", "plus_minus", "penalty_minutes")
    return [player["number"], player["position"], player["name"], *(s.get(k) or "0" for k in keys)]


def record_html(team):
    side = "Home" if team["home"] else "Road"
    record = ""
    row = team["standing"]
    if row:
        home, road = (row[k].replace("-", " - ") for k in ("home_record", "visiting_record"))
        record = (f"<strong>{esc(format_record(row))} ({esc(row['points'])} pts)</strong>"
                  f"{esc(home)} (Home)<br>{esc(road)} (Road)")
    return (f'<div class="record"><div><strong>{esc(team["name"])}</strong>'
            f'Team Game: {team["team_game"]}<br>{side} Game: {team["side_game"]}</div>'
            f"<div>{record}</div></div>")


def team_stats_html(team):
    goalies = [p for p in team["listed"] if p["position"] == "G"]
    skaters = [p for p in team["listed"] if p["position"] != "G"]
    staff = "".join(f"<tr><td class=l><b>{esc(role)}</b></td><td>{esc(name)}</td></tr>"
                    for role, name in team["staff"])
    label = "Game lineup" if team["lineup_posted"] else "Active roster (lineup not posted yet)"
    number = "0.26in"
    return (
        f'<div style="{team_style(team)}">{record_html(team)}<div class="label">{label}</div>'
        + table(["#", "Goalie", "GP", "W", "L", "OT", "GAA", "SV%"],
                [goalie_row(p, team["goalie_stats"]) for p in goalies],
                [number, None, "0.3in", "0.26in", "0.26in", "0.28in", "0.42in", "0.42in"], {1})
        + table(["#", "P", "Skater", "GP", "G", "A", "P", "+/-", "PIM"],
                [skater_row(p, team["skater_stats"]) for p in skaters],
                [number, "0.32in", None, "0.3in", "0.27in", "0.27in", "0.27in", "0.32in", "0.36in"],
                {2})
        + f'<table class="people">{staff}</table></div>')


def officials_text(people):
    return ", ".join(f"{p['firstName']} {p['lastName']} ({p['jerseyNumber']})"
                     for p in people) or "Not posted yet"


def tv_networks(game):
    groups = game.get("broadcasters")
    if not isinstance(groups, dict):
        return []
    names = [b["name"] for kind, group in groups.items() if "video" in kind for b in group]
    return list(dict.fromkeys(names))


def page_one(sheet):
    game, day, teams = sheet["game"], sheet["day"], sheet["teams"]
    clock = start_time(game)
    details = [f"{clock} Pacific" if clock != "TBD" else "Time TBD",
               game["venue_name"].replace(" | ", ", ")]
    networks = tv_networks(game)
    if networks:
        details.append("TV: " + ", ".join(networks))
    games = "".join(f"<div>{esc(g['visiting_team_code'])} @ {esc(g['home_team_code'])} : "
                    f"{esc(start_time(g))}</div>" for g in sheet["day_games"])
    return f"""<div class="page">
<div class="masthead"><div>{logo_img(teams[0])}</div>
<div><h1>San Jose Sea Lions<br>Game Day Sheet</h1><p>{esc("  |  ".join(details))}</p></div>
<div>{logo_img(teams[1])}</div></div>
<div class="gameline"><span>{day:%a}, {format_date(day)}</span>
<span>{esc(sheet["season"]["season_name"])}, Game #{esc(game["game_number"])}</span></div>
<div class="cols">{"".join(map(team_stats_html, teams))}</div>
<div class="block"><div class="bar">Officials</div><div class="officials">
<div><b>Referees</b> {esc(officials_text(sheet["referees"]))}</div>
<div><b>Linespersons</b> {esc(officials_text(sheet["linespersons"]))}</div></div></div>
<div class="block"><div class="bar">PWHL schedule for {day:%b} {day.day} (Pacific)</div>
<div class="games">{games}</div></div>
{footer(sheet, "Records are regulation wins - OT/SO wins - OT/SO losses - regulation losses.")}
</div>"""


def footer(sheet, note):
    made = sheet["made"]
    stamp = f"{format_date(made.date())}, {made.hour % 12 or 12}:{made:%M %p} Pacific"
    return (f"<footer>{esc(note)} Data as of {stamp}.<br>Unofficial sheet. Official statistics "
            "provided by Professional Women's Hockey League, powered by HockeyTech.com. "
            "Injuries: magicsheet.ca.<br>Created by <strong>Brian Cantoni</strong> brian@cantoni.org.</footer>")


def streak_lines(entries, kind):
    lines = []
    for s in entries:
        if kind == "points":
            total = f"{s['goals']}-{s['assists']}-{s['goals'] + s['assists']}"
        else:
            total = f"{s[kind]} {kind.capitalize()}"
        lines.append(f"{s['name']} ({s['games']} Games / {total})")
    return lines or ["No active streaks"]


def roster_line_count(team):
    """Text rows a team needs on page two, besides its title."""
    streaks = max(len(streak_lines(team["streaks"][k], k)) for k in team["streaks"])
    return 3 + len(team["active"]) + 1 + max(1, len(team["injured"])) + 1 + streaks


def roster_html(team, day, injuries_loaded):
    active = team["active"]
    widths = ["0.35in", "1.75in", "0.5in", "0.6in", "0.6in", "1.1in", None]
    left = {1, 6}
    columns = "".join(f'<col style="width:{w}">' if w else "<col>" for w in widths)
    rows = "".join("<tr>" + cells([p["number"], p["name"], p["position"],
                                   format_height(p["height"]), p["shoots"] or "-",
                                   format_date(p["born"]), p["birthplace"]], left) + "</tr>"
                   for p in active)
    heights = [p["height"] for p in active if p["height"]]
    height = format_height(round(sum(heights) / len(heights))) if heights else ""
    age = average_age([p["born"] for p in active], day)
    total = cells(["", f"{len(active)} players", "Avg:", height, "",
                   f"Age: {age:.1f}" if age else "", ""], left)

    if not injuries_loaded:
        injured = '<tr><td colspan="7" class=l>Injury list unavailable</td></tr>'
    elif not team["injured"]:
        injured = '<tr><td colspan="7" class=l>None listed</td></tr>'
    else:
        injured = "".join(
            f'<tr>{cells([i["number"], i["name"], i["position"], i["status"]], {1})}'
            f'<td colspan="3" class=l>{esc(i["injury"])}'
            f'{esc(". " + i["outlook"]) if i["outlook"] else ""}</td></tr>'
            for i in team["injured"])
    injured_count = f" ({len(team['injured'])})" if team["injured"] else ""

    streaks = "".join(
        f'<div><div class="bar">{title}</div>'
        + "".join(f"<div>{esc(line)}</div>" for line in streak_lines(team["streaks"][kind], kind))
        + "</div>"
        for title, kind in (("Goal Streak", "goals"), ("Assist Streak", "assists"),
                            ("Point Streak", "points")))
    return f"""<section style="{team_style(team)}"><h2>{logo_img(team)}{esc(team["name"])}: Roster</h2>
<table><colgroup>{columns}</colgroup>
<tr class="bar"><th colspan="7" class=l>Active ({len(active)} players)</th></tr>
<tr class="head">{cells(["#", "Name", "Pos", "Ht.", "S/C", "Born", "Birthplace"], left, "th")}</tr>
{rows}<tr class="total">{total}</tr>
<tr class="bar"><th colspan="7" class=l>Injured / unavailable{injured_count}</th></tr>
{injured}</table>
<div class="streaks">{streaks}</div></section>"""


def page_two(sheet):
    # Shrink the rows as needed so both rosters always fit on one page.
    lines = sum(map(roster_line_count, sheet["teams"]))
    row = min(12.0, 655 / lines)
    sections = "".join(roster_html(t, sheet["day"], sheet["injuries_loaded"])
                       for t in sheet["teams"])
    return (f'<div class="page rosters" style="--row:{row:.2f}pt">{sections}'
            + footer(sheet, "S/C = shoots/catches. Streaks are entering this game.") + "</div>")


def schedule_html(team, sheet):
    rows = ""
    for g in team["games"]:
        day = date.fromisoformat(g["date_played"])
        home = g["home_team"] == team["id"]
        values = [f"{day:%a}, {day:%b} {day.day}", "Home" if home else "Road",
                  g["visiting_team_name" if home else "home_team_name"],
                  format_result(g, team["id"])]
        css = ' class="this-game"' if g["id"] == sheet["game"]["id"] else ""
        rows += f"<tr{css}>{cells(values, {0, 2})}</tr>"
    return f"""<section style="{team_style(team)}"><h2>{logo_img(team)}{esc(team["name"])}: Schedule</h2>
<table><colgroup><col style="width:0.85in"><col style="width:0.5in"><col><col style="width:0.8in"></colgroup>
<tr class="bar"><th colspan="4" class=l>{esc(sheet["season"]["season_name"])} ({len(team["games"])} games)</th></tr>
<tr class="head">{cells(["Date", "H/R", "Opponent", "Result"], {0, 2}, "th")}</tr>
{rows}</table></section>"""


def page_three(sheet):
    columns = "".join(schedule_html(t, sheet) for t in sheet["teams"])
    return (f'<div class="page schedules"><div class="cols">{columns}</div>'
            + footer(sheet, "Scores list the named team first. Start times are Pacific. "
                            "This game is shaded.") + "</div>")


def render(sheet):
    game = sheet["game"]
    title = f"{game['visiting_team_code']} at {game['home_team_code']}, {format_date(sheet['day'])}"
    pages = [page_one(sheet), page_two(sheet)]
    if sheet["season"]["career"] == "1":  # pre-season games have no schedule page
        pages.append(page_three(sheet))
    return (f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8"><title>{esc(title)}'
            f"</title><style>{CSS}</style></head>\n<body>" + "\n".join(pages)
            + "</body></html>\n")


# ---------------------------------------------------------------- PDF

def find_chrome():
    for path in CHROME_PATHS:
        if Path(path).exists():
            return path
    return next(filter(None, map(shutil.which, ("google-chrome", "chromium", "chrome"))), None)


def write_pdf(html_path, pdf_path):
    """Print the HTML with headless Chrome. Returns True on success."""
    chrome = find_chrome()
    if not chrome:
        warn("Chrome was not found, so no PDF was made; print the HTML file instead")
        return False
    pdf_path.unlink(missing_ok=True)  # never leave an old PDF beside new HTML
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        command = [chrome, "--headless", "--disable-gpu", "--no-first-run",
                   f"--user-data-dir={profile}", "--no-pdf-header-footer",
                   f"--print-to-pdf={pdf_path}", html_path.as_uri()]
        try:
            subprocess.run(command, capture_output=True, timeout=60, check=True)
        except (OSError, subprocess.SubprocessError) as err:
            warn(f"Chrome could not make the PDF: {err}")
            return False
    if not pdf_path.exists():
        warn("Chrome finished without writing a PDF; print the HTML file instead")
        return False
    return True


# ---------------------------------------------------------------- command line

def main():
    parser = argparse.ArgumentParser(description="Make a Sea Lions game-day sheet.")
    which = parser.add_mutually_exclusive_group()
    which.add_argument("--date", type=date.fromisoformat, metavar="YYYY-MM-DD",
                       help="game date (default: the next game)")
    which.add_argument("--game", type=int, metavar="ID", help="PWHL game ID")
    parser.add_argument("--no-pdf", action="store_true", help="only write the HTML file")
    parser.add_argument("--output", type=Path, default=ROOT / "output", metavar="DIR",
                        help="output folder (default: output/)")
    args = parser.parse_args()

    try:
        game, season, schedule = find_game(args)
        print(f"{game['date_played']}: {game['visiting_team_name']} at {game['home_team_name']} "
              f"(game ID {game['id']})")
        sheet = build_sheet(game, season, schedule)
    except SheetError as err:
        sys.exit(f"error: {err}")

    for team in sheet["teams"]:
        print(f"  {team['name']}: "
              + ("lineup posted" if team["lineup_posted"] else "lineup not posted, using roster"))

    folder = args.output.resolve()
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{game['date_played']}-{game['visiting_team_code']}-at-{game['home_team_code']}"
    html_path, pdf_path = folder / f"{stem}.html", folder / f"{stem}.pdf"
    html_path.write_text(render(sheet), encoding="utf-8")
    print(f"wrote {html_path}")
    if not args.no_pdf and write_pdf(html_path, pdf_path):
        print(f"wrote {pdf_path}")


if __name__ == "__main__":
    main()
