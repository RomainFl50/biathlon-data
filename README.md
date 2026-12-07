# Données de biathlon

Ce dépôt collecte les données sportives publiques du circuit IBU de niveau 1 pour Biathlon Studio. Chaque saison comprend le calendrier, les résultats officiels finalisés, les temps de piste disponibles et les classements de coupe. Les dates, identifiants et liens vers les sources permettent de retrouver les résultats d’origine.

| Saison | Données JSON compressées | Date de révision, nombre de courses et SHA-256 |
|---|---|---|
| 2026–2027 | [Télécharger](data/2627.json.gz) | [Métadonnées](data/2627.meta.json) |
| 2025–2026 | [Télécharger](data/2526.json.gz) | [Métadonnées](data/2526.meta.json) |

De novembre à mars, la saison 2026–2027 est vérifiée toutes les 20 minutes de 9 h 07 à 22 h 47 UTC. Le dernier passage relit aussi les résultats finalisés pour intégrer les corrections de l’IBU. Les archives sont mises à jour lorsqu’un contenu sportif change. Le champ `fetched_at` indique la collecte de cette révision. La date de la dernière vérification figure dans [l’historique des exécutions](https://github.com/RomainFl50/biathlon-data/actions/workflows/collect.yml).

Pour lire une paire de fichiers cohérente, télécharger les métadonnées et le gzip au même commit, puis vérifier le SHA-256 des octets compressés avant de les décompresser.

## Exécution locale

Python 3.10 ou supérieur suffit.

```sh
python -m unittest discover -s tests -v
python collect.py --season 2627
python collect.py --season 2627 --refresh-final
```

Le workflow peut prévenir Biathlon Studio lorsqu’une révision manque en production. Cette intégration utilise la variable Actions `STUDIO_PUBLICATION=true` et le secret `STUDIO_DEPLOY_HOOK`. Le serveur publie l’empreinte importée dans [le manifeste du Studio](https://biathlon-studio.vercel.app/data/manifest.json).
