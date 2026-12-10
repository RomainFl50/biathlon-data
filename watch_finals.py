"""Déclenche la collecte dès que l'IBU finalise une course de niveau 1."""

import argparse
import json
import os
import subprocess
import time
from datetime import datetime, timedelta, timezone
from urllib.error import URLError
from urllib.request import urlopen

from collect import EVENT, catalog, check_ids, fetch, is_final


REPOSITORY = "RomainFl50/biathlon-data"
WORKFLOW = "collect.yml"
RACING = 30
STANDBY = 300


def instant(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def active_events(events, today):
    # Include the following two days for delayed official classifications.
    return [event["EventId"] for event in events
            if instant(event["StartDate"]).date() <= today
            <= instant(event["EndDate"]).date() + timedelta(days=2)]


def check_interval(races, now):
    delay = STANDBY
    for race in races:
        if is_final(race) or race["StatusText"].casefold() in {"cancelled", "canceled"}:
            continue
        if not race.get("StartTime"):
            continue
        until_start = (instant(race["StartTime"]) - now).total_seconds()
        if -86400 <= until_start <= 0:
            return RACING
        if until_start > 0:
            delay = min(delay, max(1, until_start))
    return delay


def studio_finals(season):
    url = f"https://biathlon-studio.vercel.app/data/seasons/{season}/summary.json?verify={time.time_ns()}"
    with urlopen(url, timeout=10) as response:
        calendar = json.load(response)["calendar"]
    return {row["race_id"] for row in calendar if row["status"].casefold() == "final"}


def plan(season, now):
    """Choose the next race from the official calendar, including a recent unpublished final."""
    events = catalog(fetch, season, "Events", EVENT, "EventId")
    if not events:
        raise ValueError("Calendrier IBU vide")
    try:
        published = studio_finals(season)
    except (URLError, TimeoutError, ValueError, KeyError):
        published = set()
    for event in sorted(events, key=lambda e: e["StartDate"]):
        if instant(event["EndDate"]).date() < now.date() - timedelta(days=2):
            continue
        races = fetch("Competitions", EventId=event["EventId"])
        check_ids([race["RaceId"] for race in races], event["EventId"])
        for race in sorted(races, key=lambda r: r.get("StartTime") or ""):
            if not race.get("StartTime") or race["StatusText"].casefold() in {"cancelled", "canceled"}:
                continue
            start = instant(race["StartTime"])
            if start < now - timedelta(days=2) or (is_final(race) and race["RaceId"] in published):
                continue
            # Keep at least five minutes of margin before the start. Long
            # waits are GitHub environment timers, outside runner execution.
            lead = start - now
            if lead >= timedelta(days=2):
                mode = "ibu-wait-24h"
            elif lead >= timedelta(minutes=65):
                mode = "ibu-wait-1h"
            else:
                mode = "watch"
            return mode, race["RaceId"], start.isoformat()
    return "done", "", ""


def run_gh(*args):
    return subprocess.check_output(["gh", *args, "--repo", REPOSITORY], text=True, timeout=25)


def collection_running():
    history = run_gh("run", "list", "--workflow", WORKFLOW, "--branch", "main",
                     "--limit", "10", "--json", "status")
    return any(run["status"] != "completed" for run in json.loads(history))


def dispatch_collection():
    run_gh("workflow", "run", WORKFLOW, "--ref", "main")


class FinalWatch:
    def __init__(self, season):
        self.season = season
        self.events = []
        self.refresh_events_at = 0
        self.confirmed = set()
        self.requested = set()
        self.retry_dispatch_at = 0

    def check(self, now, clock):
        if clock >= self.refresh_events_at:
            self.events = catalog(fetch, self.season, "Events", EVENT, "EventId")
            if not self.events:
                raise ValueError("Calendrier IBU vide")
            self.refresh_events_at = clock + 3600
        races = []
        for event_id in active_events(self.events, now.date()):
            programme = fetch("Competitions", EventId=event_id)
            check_ids([race["RaceId"] for race in programme], event_id)
            races.extend(programme)

        finals = {race["RaceId"] for race in races if is_final(race)}
        missing = finals - self.confirmed
        if missing:
            try:
                published = studio_finals(self.season)
            except (URLError, TimeoutError, ValueError, KeyError) as error:
                # The Studio can be down while GitHub is still able to collect.
                print(f"Vérification Studio indisponible ({type(error).__name__}).")
            else:
                delivered = self.requested & published
                if delivered:
                    print("Résultat publié par le Studio : " + ", ".join(sorted(delivered)))
                self.confirmed.update(published)
                self.requested.difference_update(published)
                missing -= published
            if missing:
                # A previous race may still be deploying. A newly final race
                # can enter the independent ingestion job immediately.
                if missing - self.requested or (clock >= self.retry_dispatch_at and not collection_running()):
                    dispatch_collection()
                    self.requested.update(missing)
                    print("Collecte demandée pour " + ", ".join(sorted(missing)))
                    # Allow for GitHub's delay exposing a newly accepted dispatch.
                    self.retry_dispatch_at = clock + 120
                return RACING
        return check_interval(races, now)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--season", required=True)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--plan", action="store_true")
    action.add_argument("--race")
    args = parser.parse_args()
    if args.plan:
        mode, race, start = plan(args.season, datetime.now(timezone.utc))
        print(f"Mode {mode} · course {race} · départ {start}")
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                print(f"mode={mode}\nrace={race}", file=output)
        return
    watch = FinalWatch(args.season)
    print(f"Veille IBU démarrée pour {args.race}.")
    last_interval = None
    deadline = time.monotonic() + 3 * 3600
    while time.monotonic() < deadline:
        clock = time.monotonic()
        try:
            delay = watch.check(datetime.now(timezone.utc), clock)
        except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as error:
            print(f"Vérification interrompue ({type(error).__name__}), nouvel essai dans {RACING} s.")
            delay = RACING
        if args.race in watch.confirmed:
            print(f"Résultat vérifié pour {args.race}.")
            return
        if delay != last_interval:
            print(f"Prochaine vérification dans {delay:g} s.")
            last_interval = delay
        time.sleep(max(1, min(clock + delay, deadline) - time.monotonic()))
    print("Fenêtre de trois heures terminée, nouvelle vérification du programme.")


if __name__ == "__main__":
    main()
