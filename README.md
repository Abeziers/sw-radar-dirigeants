# Radar des recrutements comex / codir — Stanton Wallace

Outil de veille et de suivi de prospection du cabinet. Chaque matin de semaine, il :

1. **interroge la presse** (Google Actualités, Les Echos, L'Usine Nouvelle, Opex360, CFNEWS…) sur les nominations, départs, recherches ouvertes et opérations capitalistiques ;
2. **ne garde que les signaux utiles** : un poste de direction (DG, DAF, COO, DRH, membre du comex…) **et** un événement ;
3. **les classe** par secteur (industrie, défense, private equity, grands groupes de services) et leur donne un **score sur 100** et une **priorité A / B / C** ;
4. **publie une synthèse** dans l'onglet *Issues* du dépôt (vous recevez une notification GitHub) et met à jour le **tableau de bord** `docs/index.html`.

Ensuite, vous suivez chaque piste jusqu'au mandat et préparez en une commande un **message d'approche** (LinkedIn + e-mail) avec vos références et des candidats de votre vivier.

## Comment lire un signal

| Événement | Ce que cela veut dire | Angle d'approche |
|---|---|---|
| Recrutement en cours | Une recherche est ouverte | Se positionner tout de suite avec des profils ciblés |
| Départ / poste vacant | Un poste clé se libère | Proposer la recherche du successeur |
| Opération (LBO, rachat, levée) | L'équipe dirigeante va être renforcée | Proposer un audit d'équipe et des profils |
| Nomination | Le nouveau dirigeant recompose son équipe sous 6 à 12 mois | Féliciter, se présenter, proposer ses futurs N-1 |

Score = poids du poste + poids de l'événement + 15 si le secteur est l'un des vôtres + 10 si l'info a moins de 3 jours.
Priorité **A** à partir de 70, **B** à partir de 50. Un signal hors de vos quatre secteurs plafonne en priorité B ; les mots d'exclusion (secteur public, sport…) l'écartent.

## Utilisation au quotidien

Installation (une fois) : `pip install -r requirements.txt`

```bash
python -m radar liste --priorite A                      # les pistes chaudes
python -m radar pitch 3f2a9c1b0d                         # préparer l'approche d'un signal (réf. à 10 caractères)
python -m radar suivi 3f2a9c1b0d --statut contacte --note "InMail envoyé" --relance 2027-01-08
python -m radar suivi 3f2a9c1b0d --entreprise "Forvia" --personne "Prénom Nom"   # corriger une fiche
python -m radar tableau && open docs/index.html          # tableau de bord filtrable
python -m radar export --sortie suivi.csv                # export Excel
python -m radar collecter                                # lancer une collecte à la main
```

Statuts de suivi : `nouveau` → `a_qualifier` → `a_contacter` → `contacte` → `rdv` → `mandat` (ou `ecarte`).
Les relances à venir apparaissent dans la synthèse quotidienne.

## Personnaliser sans coder

- **Sources** : `config/sources.yaml` (ajoutez une requête Google Actualités ou un flux RSS).
- **Mots-clés, secteurs, postes, pondérations, exclusions** : `config/taxonomie.yaml`. Après une modification, `python -m radar reclasser` réapplique les règles aux signaux déjà enregistrés.
- **Références du cabinet et signature** : `data/cabinet.yaml` (remplacez les exemples).
- **Vivier de candidats** : copiez `data/vivier.exemple.csv` en `data/vivier.csv`. Ce fichier reste sur votre poste et n'est jamais envoyé sur GitHub (données personnelles).

## Automatisation

- `.github/workflows/veille.yml` : collecte du lundi au vendredi à 7 h (heure de Paris), rapport dans `rapports/`, ticket de synthèse si des signaux A ou B sont trouvés. Lancement manuel possible depuis l'onglet *Actions* → *Veille quotidienne* → *Run workflow*.
- `.github/workflows/tests.yml` : tests automatiques à chaque modification.

## Limites connues

- LinkedIn n'est pas interrogé directement (pas de flux public, scraping interdit par ses conditions). Les annonces LinkedIn reprises par la presse sont captées.
- L'entreprise et le dirigeant sont déduits du titre par heuristique : vérifiez-les et corrigez-les avec `suivi --entreprise / --personne`.
- Certains flux RSS de médias peuvent changer d'adresse ; une source en panne est ignorée sans bloquer la veille.

## Feuille de route

- Enrichissement des fiches (taille de l'entreprise, fonds actionnaire, organigramme).
- Rédaction des pitchs par IA à partir du contexte de l'article.
- Suivi de vos publications LinkedIn et suggestions de posts à partir des signaux de la semaine.
- Interface web de suivi (mise à jour des statuts sans ligne de commande).
