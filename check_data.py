"""Contrôle la cohérence des saisons publiées dans data/ et des annotations.

Les erreurs (fichier incohérent, course perdue, métadonnées fausses) font échouer la commande.
Les avertissements signalent des anomalies reprises telles quelles des sources officielles.
"""

import argparse
import gzip
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).resolve().parent
ANNOTATION_STATUSES = {"held", "cancelled", "unconfirmed", "not_listed"}
# The IBU uses this identifier for athletes it never registered.
UNKNOWN_ATHLETE = "BT00000000000000"
SMALL_FIELD = 10


def season_years(season):
    first = int(season[:2])
    first += 1900 if first > 50 else 2000
    return first, first + 1


def is_team(race):
    return race.get("DisciplineId") in {"RL", "SR"} or (race.get("NrLegs") or 0) > 1


def check_season(season, raw, meta, errors, warnings):
    def error(message):
        errors.append(f"{season} : {message}")

    def warn(message):
        warnings.append(f"{season} : {message}")

    if meta.get("season_id") != season:
        error("season_id des métadonnées différent du nom de fichier")
    if meta.get("sha256") != hashlib.sha256(raw).hexdigest():
        error("SHA-256 des métadonnées différent du fichier compressé")
    try:
        snapshot = json.loads(gzip.decompress(raw))
    except (OSError, ValueError) as problem:
        error(f"archive illisible ({problem})")
        return None
    if snapshot.get("season_id") != season or snapshot.get("level") != 1 or snapshot.get("schema_version") != 1:
        error("en-tête inattendu (saison, niveau ou version de schéma)")
    if meta.get("completed_races") != len(snapshot.get("races", [])):
        error("completed_races ne correspond pas au nombre de courses")
    if meta.get("fetched_at") != snapshot.get("fetched_at"):
        error("fetched_at différent entre les métadonnées et l'archive")

    calendar = [entry["race"] for entry in snapshot.get("calendar", [])]
    ids = [race["RaceId"] for race in calendar]
    for race_id, count in Counter(ids).items():
        if count > 1:
            error(f"{race_id} apparaît {count} fois au calendrier")
    if any(not race_id.startswith("BT" + season) for race_id in ids):
        error("identifiant de course hors saison au calendrier")
    events = {event["EventId"] for event in snapshot.get("events", [])}
    if any(entry["event_id"] not in events for entry in snapshot.get("calendar", [])):
        error("course rattachée à une étape absente")

    finals = {race["RaceId"] for race in calendar if (race.get("StatusText") or "").casefold() == "final"}
    published = [entry["race"]["RaceId"] for entry in snapshot.get("races", [])]
    unpublished = set(snapshot.get("sync", {}).get("finals_without_results", []))
    if len(set(published)) != len(published):
        error("course publiée en double")
    if not set(published) <= finals:
        error(f"résultat sans course finale au calendrier : {sorted(set(published) - finals)}")
    if set(published) & unpublished:
        error("course à la fois publiée et listée sans classement")
    if finals - set(published) - unpublished:
        error(f"course finale sans résultat ni explication : {sorted(finals - set(published) - unpublished)}")
    if unpublished - finals:
        error(f"finals_without_results cite une course non finale : {sorted(unpublished - finals)}")
    sync = snapshot.get("sync", {})
    if sync.get("final_races") != len(finals):
        error("sync.final_races ne correspond pas au calendrier")
    if (sync.get("reused_races") or 0) + (sync.get("downloaded_races") or 0) != len(published):
        error("sync.reused_races + downloaded_races ne correspond pas aux courses publiées")

    first, second = season_years(season)
    for race in calendar:
        start = (race.get("StartTime") or "")[:10]
        if start and not f"{first}-07-01" <= start <= f"{second}-06-30":
            warn(f"{race['RaceId']} daté du {start}, hors de la saison")

    for entry in snapshot.get("races", []):
        race, results = entry["race"], entry["results"]
        if not results:
            error(f"{race['RaceId']} publié sans classement")
            continue
        if is_team(race):
            continue
        if len(results) < SMALL_FIELD:
            warn(f"{race['RaceId']} ne compte que {len(results)} classé(s)")
        athletes = Counter(row.get("IBUId") for row in results if row.get("IBUId") not in (None, UNKNOWN_ATHLETE))
        repeated = sorted(athlete for athlete, count in athletes.items() if count > 1)
        if repeated:
            warn(f"{race['RaceId']} classe {len(repeated)} athlète(s) plusieurs fois")

    for cup in snapshot.get("cups", []):
        rows = cup["standings"]["Rows"]
        athletes = [row.get("IBUId") for row in rows if row.get("IBUId")]
        if len(athletes) != len(set(athletes)):
            error(f"{cup['cup']['CupId']} classe un athlète plusieurs fois")
    if not snapshot.get("races") and not any(cup["standings"]["Rows"] for cup in snapshot.get("cups", [])):
        error("saison vide : ni course publiée ni classement de coupe")
    return snapshot


def check_annotations(path, unpublished, errors):
    if not path.exists():
        if unpublished:
            errors.append(f"{path.name} absent alors que des courses n'ont pas de classement")
        return
    document = json.loads(path.read_text())
    seen = Counter()
    for entry in document.get("races", []):
        race_id = entry.get("race_id")
        seen[race_id] += 1
        if entry.get("status") not in ANNOTATION_STATUSES:
            errors.append(f"annotation {race_id} : statut inconnu {entry.get('status')!r}")
        if entry.get("status") == "held" and len(entry.get("podium") or []) != 3:
            errors.append(f"annotation {race_id} : course disputée sans podium complet")
        if not str(entry.get("source", "")).startswith("https://"):
            errors.append(f"annotation {race_id} : source manquante")
        if unpublished.get(race_id) not in (None, entry.get("season_id")):
            errors.append(f"annotation {race_id} : saison incohérente")
    errors.extend(f"annotation {race_id} en double" for race_id, count in seen.items() if count > 1)
    if seen.keys() - unpublished.keys():
        errors.append(f"annotation sans course correspondante : {sorted(seen.keys() - unpublished.keys())}")
    if unpublished.keys() - seen.keys():
        errors.append(f"course sans classement non annotée : {sorted(unpublished.keys() - seen.keys())}")


def check(root=ROOT):
    errors, warnings = [], []
    data = root / "data"
    archives = {path.name[:4] for path in data.glob("*.json.gz")}
    metas = {path.name[:4] for path in data.glob("*.meta.json")}
    for season in sorted(archives ^ metas):
        errors.append(f"{season} : fichier de données ou de métadonnées manquant")
    readme = (root / "README.md").read_text()
    listed = set(re.findall(r"\(data/([0-9]{4})\.json\.gz\)", readme))
    for season in sorted(archives ^ listed):
        errors.append(f"{season} : saison {'absente du' if season in archives else 'inconnue citée dans le'} README")
    unpublished = {}
    for season in sorted(archives & metas):
        raw = (data / f"{season}.json.gz").read_bytes()
        meta = json.loads((data / f"{season}.meta.json").read_text())
        snapshot = check_season(season, raw, meta, errors, warnings)
        if snapshot:
            unpublished.update(dict.fromkeys(snapshot.get("sync", {}).get("finals_without_results", []), season))
    check_annotations(root / "annotations" / "finals_without_results.json", unpublished, errors)
    return errors, warnings, len(archives)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quiet", action="store_true", help="Ne pas lister les avertissements")
    args = parser.parse_args()
    errors, warnings, seasons = check()
    if warnings and not args.quiet:
        print(f"{len(warnings)} avertissement(s), repris des sources officielles :")
        print("\n".join(f"  - {line}" for line in warnings))
    if errors:
        print(f"{len(errors)} erreur(s) :", file=sys.stderr)
        print("\n".join(f"  - {line}" for line in errors), file=sys.stderr)
        sys.exit(1)
    print(f"{seasons} saisons contrôlées, aucune erreur.")
