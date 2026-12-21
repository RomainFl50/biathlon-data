"""Collecte les résultats publics de Coupe du monde au format de saison v1."""

import argparse
import gzip
import hashlib
import json
import os
import re
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


SOURCE = "https://bw.biathlonresults.com/modules/sportapi/api"
DATA = Path(__file__).resolve().parent / "data"

# Only these fields from the official sporting responses enter the public archive.
EVENT = """SeasonId Trimester EventId StartDate EndDate FirstCompetitionDate Description
EventSeriesNr ShortDescription Altitude OrganizerId Organizer OrganizerColor Nat NatLong
MedalSetId EventClassificationId Level UTCOffset IsActual IsCurrent EventStatusId EventStatus"""
RACE = """RaceId km catId DisciplineId StatusId StatusText ScheduleStatus ResultStatus
HasLiveData IsLive StartTime Description ShortDescription Location HasAnalysis StartMode
NrShootings NrSpareRounds HasSpareRounds PenaltySeconds NrLegs ShootingPositions
LocalUTCOffset RSC GenderOrder PointsValid"""
RESULT = """StartOrder ResultOrder IRM IBUId IsTeam Name ShortName FamilyName GivenName Nat
Bib Leg Rank Shootings ShootingTotal RunTime TotalTime WC NC NOC StartTime StartInfo
StartRow StartLane BibColor Behind StartGroup TeamId PursuitStartDistance Result
LegRank TeamRankAfterLeg StartConfirmed RankingPoints"""
CUP = "CupId Description ShortDescription Level DisplayOrder CatId SeasonId DisciplineId Status"
STANDINGS = "CupId CupName CupShortName CupInfo AsOf RaceCount TotalRaces MaxPossiblePoints"
CUP_ROW = "Rank ResultOrder IBUId Name ShortName FamilyName GivenName Nat Score Scrachable Diff RnkDiff Groups"


def api_url(resource, **params):
    return f"{SOURCE}/{resource}?{urlencode(params)}"


def fetch(resource, **params):
    request = Request(api_url(resource, **params), headers={
        "User-Agent": "biathlon-data/1.0 (public sports data)",
        "Accept": "application/json",
    })
    for attempt in range(3):
        try:
            with urlopen(request, timeout=20) as response:
                return json.load(response)
        except (URLError, TimeoutError) as error:
            if attempt == 2:
                raise RuntimeError(f"IBU unavailable at {request.full_url}") from error
            time.sleep(2**attempt)


def fields(row, names):
    if not isinstance(row, dict):
        raise ValueError("Expected an IBU object")
    selected = {name: row[name] for name in names.split() if name in row}
    if any(isinstance(v, (list, dict)) for v in selected.values()):
        raise ValueError("Unexpected nested value in an IBU public field")
    return selected


def rows(items, names):
    if not isinstance(items, list):
        raise ValueError("Expected an IBU list")
    return [fields(item, names) for item in items]


def catalog(request, season, resource, names, key, archive=False):
    items = rows(request(resource, SeasonId=season), names)
    items = [item for item in items if str(item["Level"]) == "1"]
    if any(item["SeasonId"] != season for item in items):
        raise ValueError(f"Unexpected season in {resource}")
    # Some older IBU cups (nations cups, qualifications) carry the season without the BT prefix.
    check_ids([item[key] for item in items], ("BT" + season, season) if archive else "BT" + season)
    return sorted(items, key=lambda item: item[key])


def check_ids(ids, prefix):
    prefix = prefix if isinstance(prefix, tuple) else (prefix,)
    if len(set(ids)) != len(ids) or any(
        not isinstance(value, str) or not value.startswith(prefix) for value in ids
    ):
        raise ValueError(f"Duplicate or unexpected identifier under {'/'.join(prefix)}")


def race_data(request, entry, previous, refresh_final, fetched_at, archive=False):
    race = entry["race"]
    race_id = race["RaceId"]
    team = race["DisciplineId"] in {"RL", "SR"} or (race.get("NrLegs") or 0) > 1
    if previous and not refresh_final and (team or previous["course_times"]):
        return {**previous, **entry}, True
    result = request("Results", RaceId=race_id)
    if result.get("RaceId") != race_id or result.get("IsResult") is not True:
        raise ValueError(f"Missing official result for {race_id}")
    finishers = rows(result["Results"], RESULT)
    if not finishers:
        if archive:
            # Some historical races are marked final but the IBU never published their rankings.
            return None, False
        raise ValueError(f"Empty final result for {race_id}")
    course_times = []
    timing_url = api_url("AnalyticResults", RaceId=race_id, TypeId="CRST")
    if not team:
        timing = request("AnalyticResults", RaceId=race_id, TypeId="CRST")
        if timing.get("IsResult"):
            if timing.get("RaceId") != race_id:
                raise ValueError(f"Mismatched course times for {race_id}")
            course_times = rows(timing["Results"], RESULT)
        if previous and previous["course_times"] and not course_times:
            raise ValueError(f"Previously published course times disappeared for {race_id}")
    return {
        **entry, "results": finishers, "course_times": course_times,
        "analytics": {"CRST": course_times} if course_times else {},
        "sources": {"collected_at": fetched_at, "results": api_url("Results", RaceId=race_id),
                    "course_times": timing_url, "analytics": {"CRST": timing_url} if course_times else {}},
    }, False


def race_map(snapshot, group):
    return {entry["race"]["RaceId"]: entry for entry in snapshot.get(group, [])}


def is_final(race):
    return race["StatusText"].casefold() == "final"


def cup_map(snapshot):
    return {entry["cup"]["CupId"]: entry["standings"]["Rows"] for entry in snapshot.get("cups", [])}


def collect(season, previous=None, refresh_final=False, *, request=fetch, archive=False):
    if not re.fullmatch(r"[0-9]{4}", season):
        raise ValueError("Expected a four-digit season")
    if previous and (previous["season_id"] != season or previous["level"] != 1):
        raise ValueError("Previous snapshot belongs to another season or circuit")
    now = datetime.now(timezone.utc).isoformat()
    events = catalog(request, season, "Events", EVENT, "EventId")
    # Some archived seasons only kept their final cup standings (1979-1980): no event, no race.
    if not events and not archive:
        raise ValueError("Empty event calendar")
    calendar = []
    for event in events:
        event_id = event["EventId"]
        races = rows(request("Competitions", EventId=event_id), RACE)
        check_ids([race["RaceId"] for race in races], event_id)
        calendar.extend({"event_id": event_id, "race": race} for race in races)
    check_ids([item["race"]["RaceId"] for item in calendar], "BT" + season)
    if events and not calendar:
        raise ValueError("No competitions returned")
    calendar.sort(key=lambda item: (item["race"].get("StartTime") or "", item["race"]["RaceId"]))
    finals = [item for item in calendar if is_final(item["race"])]
    old_races = race_map(previous or {}, "races")
    if not old_races.keys() <= {item["race"]["RaceId"] for item in finals}:
        raise ValueError("Previously published final missing from calendar")
    cups = catalog(request, season, "Cups", CUP, "CupId", archive)
    cups.sort(key=lambda cup: (cup.get("DisplayOrder") or 999, cup["CupId"]))
    old_cups = cup_map(previous or {})

    def standings(cup):
        cup_id = cup["CupId"]
        result = request("CupResults", CupId=cup_id)
        if result.get("CupId") != cup_id:
            raise ValueError(f"Unexpected cup results for {cup_id}")
        ranked = rows(result["Rows"], CUP_ROW)
        for target, source in zip(ranked, result["Rows"]):
            if source.get("Bibs"):
                target["Bibs"] = rows(source["Bibs"], "Code Color Description")
        table = {**fields(result, STANDINGS), "Rows": ranked}
        if old_cups.get(cup_id) and not table["Rows"]:
            raise ValueError(f"Previously published standings disappeared for {cup_id}")
        return {"cup": cup, "standings": table, "source": api_url("CupResults", CupId=cup_id)}

    if not events and not cups:
        raise ValueError("Empty season: no event and no cup")
    if not {key for key, table in old_cups.items() if table} <= {cup["CupId"] for cup in cups}:
        raise ValueError("Previously published cup missing from catalog")
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(lambda item: race_data(
            request, item, old_races.get(item["race"]["RaceId"]), refresh_final, now, archive,
        ), finals))
        tables = list(pool.map(standings, cups))
    unpublished = sorted(item["race"]["RaceId"] for item, (entry, _) in zip(finals, results) if entry is None)
    results = [(entry, cached) for entry, cached in results if entry is not None]
    reused = sum(was_cached for _, was_cached in results)
    scheduled = sum((item["race"].get("StatusText") or item["race"].get("ScheduleStatus") or "")
                    .casefold() not in {"cancelled", "canceled"} for item in calendar)
    return {
        "schema_version": 1, "season_id": season, "level": 1, "fetched_at": now,
        "api_base_url": SOURCE, "events": events, "calendar": calendar,
        "races": [entry for entry, _ in results], "cup_catalog": cups, "cups": tables,
        "sync": {"synced_at": now, "scheduled_races": scheduled, "final_races": len(finals),
                 "reused_races": reused, "downloaded_races": len(results) - reused,
                 "include_course_times": True, "include_all_analytics": False,
                 **({"finals_without_results": unpublished} if archive else {})},
    }


def sporting_content(snapshot):
    cups = []
    for cup in snapshot["cups"]:
        table = cup["standings"]
        if not table["Rows"]:
            # IBU stamps empty standings with the request time before the first race.
            table = {key: value for key, value in table.items() if key != "AsOf"}
        cups.append({**cup, "standings": table})
    return {key: snapshot[key] for key in ("events", "calendar", "cup_catalog")} | {
        "cups": cups,
        "races": [{key: value for key, value in race.items() if key != "sources"}
                  for race in snapshot["races"]]
    }


def changes(previous, snapshot):
    items = []
    totals = dict.fromkeys(("new_results", "corrected_results", "course_time_corrections",
                            "calendar_changes", "leader_changes"), 0)

    def record(counter, kind, message, severity, **details):
        totals[counter] += 1
        items.append({"type": kind, "message": message, "severity": severity, **details})

    if previous:
        old = race_map(previous, "races")
        for race_id, entry in race_map(snapshot, "races").items():
            if race_id not in old:
                record("new_results", "new_result", f"Nouveau résultat final : {race_id}", "important", race_id=race_id)
                continue
            if old[race_id]["results"] != entry["results"]:
                record("corrected_results", "corrected_result", f"Résultat corrigé : {race_id}", "warning", race_id=race_id)
            if old[race_id]["course_times"] != entry["course_times"]:
                record("course_time_corrections", "corrected_course_times", f"Temps de piste corrigés : {race_id}", "warning", race_id=race_id)
        before, after = race_map(previous, "calendar"), race_map(snapshot, "calendar")
        for race_id in sorted(before.keys() | after.keys()):
            if before.get(race_id) != after.get(race_id):
                kind = "updated" if race_id in before and race_id in after else ("added" if race_id in after else "removed")
                record("calendar_changes", f"calendar_{kind}", f"Calendrier modifié : {race_id}", "info", race_id=race_id)
        old_cups = cup_map(previous)
        for cup_id, table in cup_map(snapshot).items():
            old_table = old_cups.get(cup_id)
            if old_table and table and old_table[0].get("Name") != table[0].get("Name"):
                record("leader_changes", "leader_changed", f"Nouveau leader : {table[0]['Name']}", "important", cup_id=cup_id)
    return {"baseline": previous is None, "previous_fetched_at": previous["fetched_at"] if previous else None,
            "items": items, "summary": totals}


def write_atomic(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(data)
            handle.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def publish(season, directory, refresh_final=False, *, request=fetch, archive=False):
    if not re.fullmatch(r"[0-9]{4}", season):
        raise ValueError("Expected a four-digit season")
    path = directory / f"{season}.json.gz"
    index = directory / f"{season}.meta.json"
    previous = json.loads(gzip.decompress(path.read_bytes())) if path.exists() else None
    current = collect(season, previous, refresh_final, request=request, archive=archive)
    directory.mkdir(parents=True, exist_ok=True)
    updated = previous is None or sporting_content(previous) != sporting_content(current)
    if updated:
        current["changes"] = changes(previous, current)
        raw = json.dumps(current, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
        write_atomic(path, gzip.compress(raw, mtime=0))
    else:
        current = previous
    meta = {"season_id": season, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "completed_races": len(current["races"]), "fetched_at": current["fetched_at"]}
    metadata = (json.dumps(meta, indent=2) + "\n").encode()
    if not index.exists() or index.read_bytes() != metadata:
        write_atomic(index, metadata)
    return updated, meta


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--season", required=True)
    parser.add_argument("--refresh-final", action="store_true", help="Relire les résultats finalisés")
    parser.add_argument("--archive", action="store_true",
                        help="Saison terminée : ignorer les courses finales dont l'IBU n'a publié aucun classement")
    args = parser.parse_args()
    updated, meta = publish(args.season, DATA, args.refresh_final, archive=args.archive)
    print(f"{meta['completed_races']} courses finales. Données {'actualisées' if updated else 'inchangées'}.")
