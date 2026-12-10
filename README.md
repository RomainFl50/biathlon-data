# Données de biathlon

Ce dépôt collecte les données sportives publiques du circuit IBU de niveau 1 pour Biathlon Studio. Chaque saison comprend le calendrier, les résultats officiels finalisés, les temps de piste disponibles et les classements de coupe. Les dates, identifiants et liens vers les sources permettent de retrouver les résultats d’origine.

| Saison | Données JSON compressées | Date de révision, nombre de courses et SHA-256 |
|---|---|---|
| 2026–2027 | [Télécharger](data/2627.json.gz) | [Métadonnées](data/2627.meta.json) |
| 2025–2026 | [Télécharger](data/2526.json.gz) | [Métadonnées](data/2526.meta.json) |

Pour 2026–2027, la [veille des arrivées dans GitHub Actions](https://github.com/RomainFl50/biathlon-data/actions/workflows/watch.yml) se programme à partir du calendrier officiel. À partir du départ, elle vérifie le statut toutes les 30 secondes pendant 24 heures au maximum par course. Dès que l’IBU indique `Final` et que le résultat manque au Studio, elle déclenche le workflow de collecte. Elle vérifie la publication et retente si le workflow se termine avec le résultat toujours absent. Le délai de mise en ligne comprend la file GitHub et la construction du Studio sur Vercel.

Entre les courses d’une étape, la veille vérifie les changements de programme toutes les cinq minutes et se réveille au prochain départ s’il est plus proche. Elle actualise la liste des étapes chaque heure. De novembre à mars, la planification GitHub de secours demande aussi une collecte toutes les 20 minutes de 9 h 07 à 22 h 47 UTC. Le dernier passage relit les résultats finalisés pour intégrer les corrections de l’IBU. Les archives changent lorsqu’un contenu sportif change. Le champ `fetched_at` indique la collecte de cette révision. Les collectes déclenchées figurent dans [l’historique des exécutions](https://github.com/RomainFl50/biathlon-data/actions/workflows/collect.yml).

Pour lire une paire de fichiers cohérente, télécharger les métadonnées et le gzip au même commit, puis vérifier le SHA-256 des octets compressés avant de les décompresser.

## Exécution locale

Python 3.10 ou supérieur suffit.

```sh
python -m unittest discover -s tests -v
python collect.py --season 2627
python collect.py --season 2627 --refresh-final
```

Le workflow peut prévenir Biathlon Studio lorsqu’une révision manque en production. Cette intégration utilise la variable Actions `STUDIO_PUBLICATION=true` et le secret `STUDIO_DEPLOY_HOOK`. Le serveur publie l’empreinte importée dans [le manifeste du Studio](https://biathlon-studio.vercel.app/data/manifest.json).

### Programmation des arrivées

La veille utilise exclusivement des runners hébergés par GitHub et le jeton éphémère du workflow. Sur ce dépôt public, les environnements Actions `ibu-wait-1h` et `ibu-wait-24h` portent des minuteries de 60 et 1 440 minutes. GitHub gère ces attentes avant d’attribuer un runner. À chaque réveil, la veille relit le programme. Dans les 65 minutes précédant le départ, elle ouvre une fenêtre de suivi d’au plus trois heures, renouvelée si nécessaire. Une arrivée peut déclencher une nouvelle collecte pendant la publication de la précédente.

La veille se réarme après chaque fenêtre tant que la saison comporte une course à suivre. Un cron de secours la relance quatre fois par jour de novembre à mars. Pour la démarrer manuellement, exécuter `gh workflow run watch.yml --ref main`. L’exécution en attente et la prochaine course sont visibles dans l’historique de la veille. Pour la suspendre durablement, désactiver le workflow et annuler son exécution en cours.
