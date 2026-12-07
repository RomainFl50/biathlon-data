"""Vérifie que la production sert le relevé publié et demande sa reconstruction si nécessaire."""

import json
import os
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen


MANIFEST = "https://biathlon-studio.vercel.app/data/manifest.json"


def published(digest):
    try:
        with urlopen(f"{MANIFEST}?verify={time.time_ns()}", timeout=15) as response:
            manifest = json.load(response)
        return manifest.get("public_snapshot", {}).get("sha256") == digest
    except (URLError, TimeoutError, ValueError):
        return False


def main():
    digest = json.loads(Path("data/2627.meta.json").read_text())["sha256"]
    if published(digest):
        print("Le Studio sert déjà la révision attendue.")
        return
    hook = os.environ.get("STUDIO_DEPLOY_HOOK", "")
    if not hook.startswith("https://api.vercel.com/v1/integrations/deploy/"):
        raise SystemExit("Configurer le secret STUDIO_DEPLOY_HOOK.")
    try:
        with urlopen(Request(hook, data=b"", method="POST"), timeout=20) as response:
            if not 200 <= response.status < 300:
                raise SystemExit("Déclenchement Vercel refusé.")
    except (URLError, TimeoutError):
        raise SystemExit("Vercel n’a pas confirmé le déclenchement.") from None
    print("Reconstruction demandée. Vérification du manifeste de production.", flush=True)
    for _ in range(54):
        time.sleep(20)
        if published(digest):
            print("La production sert la révision attendue.")
            return
    raise SystemExit("Le manifeste public ne correspond pas au relevé après 18 minutes.")


if __name__ == "__main__":
    main()
