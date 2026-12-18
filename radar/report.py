"""Rapports : synthèse Markdown (pour GitHub) et tableau de bord HTML autonome."""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .store import LIBELLES_STATUT


def _lib(taxo: dict, groupe: str, cles) -> str:
    if isinstance(cles, str):
        cles = [cles]
    return ", ".join(taxo[groupe][k]["libelle"] for k in cles or [] if k in taxo[groupe])


def _md(t: str) -> str:
    return (t or "").replace("|", "/").replace("\n", " ")


ACTIONS = {
    "recherche": "Appeler le dirigeant ou le DRH sous 48 h avec 2 ou 3 profils ciblés.",
    "depart": "Proposer la recherche du successeur au PDG ou au président du conseil cette semaine.",
    "transaction": "Écrire au fonds et au DG : audit de l'équipe dirigeante et renforts post-opération.",
    "nomination": "Féliciter sur LinkedIn maintenant, proposer un échange sur son futur comité de direction sous 1 mois.",
}


def _contexte(s: dict) -> str:
    morceaux = []
    if s.get("categorie_ent"):
        morceaux.append(f"{s['categorie_ent']}" + (f", {s['effectif']} salariés" if s.get("effectif") else ""))
    if s.get("cible"):
        morceaux.append("compte cible")
    if (s.get("couverture") or 1) > 1:
        morceaux.append(f"repris par {s['couverture']} médias")
    return " · ".join(morceaux)


def synthese_markdown(signaux: list[dict], taxo: dict, titre: str, relances: list[dict] | None = None,
                      pannes: list[dict] | None = None) -> str:
    lignes = [f"# {titre}", ""]
    if not signaux:
        lignes.append("_Aucun nouveau signal sur la période._")
    else:
        par_prio = Counter(s["priorite"] for s in signaux)
        par_evt = Counter(s["evenement"] for s in signaux)
        lignes += [
            f"**{len(signaux)} signaux** : {par_prio.get('A', 0)} priorité A, {par_prio.get('B', 0)} B, "
            f"{par_prio.get('C', 0)} C.",
            "Par type : " + ", ".join(f"{_lib(taxo, 'evenements', k)} ({n})" for k, n in par_evt.most_common()) + ".",
            "",
        ]
        a_traiter = [s for s in signaux if s["priorite"] == "A"][:10]
        if a_traiter:
            lignes += ["## À traiter en premier", ""]
            for s in a_traiter:
                ctx = _contexte(s)
                lignes += [
                    f"- **[{_md(s['titre'])}]({s['lien']})** — {s['score']}/100" + (f" · {ctx}" if ctx else ""),
                    f"  - Pourquoi : {taxo['evenements'].get(s['evenement'] or '', {}).get('angle', '')}",
                    f"  - Action : {ACTIONS.get(s['evenement'] or '', '')} · `python -m radar pitch {s['id']}`",
                ]
            lignes.append("")
        for prio in "ABC":
            groupe = [s for s in signaux if s["priorite"] == prio]
            if not groupe:
                continue
            lignes += [f"## Priorité {prio}", "",
                       "| Score | Signal | Type | Secteur | Poste | Réf. |",
                       "|---:|---|---|---|---|---|"]
            for s in groupe:
                lignes.append(
                    f"| {s['score']} | [{_md(s['titre'])}]({s['lien']}) | {_lib(taxo, 'evenements', s['evenement'])} "
                    f"| {_lib(taxo, 'secteurs', s['secteurs']) or '—'} | {_lib(taxo, 'niveaux', s['niveaux'])} "
                    f"| `{s['id']}` |")
            lignes.append("")
    if relances:
        lignes += ["## Relances prévues", ""]
        for s in relances:
            lignes.append(f"- {s['relance_le']} — {_md(s['entreprise'] or s['titre'])} "
                          f"({LIBELLES_STATUT[s['statut']]}) `{s['id']}`")
        lignes.append("")
    if pannes:
        lignes += ["## Sources en panne", "",
                   *[f"- {_md(p['nom'])} : {p['echecs_consecutifs']} échecs ({_md((p['erreur'] or '')[:100])})" for p in pannes],
                   ""]
    lignes += ["---", "Préparer une approche : `python -m radar pitch <Réf.>` · "
               "Mettre à jour le suivi : `python -m radar suivi <Réf.> --statut contacte`"]
    return "\n".join(lignes) + "\n"


def tableau_de_bord(signaux: list[dict], taxo: dict, dossier_modeles: str | Path, genere_le: str) -> str:
    env = Environment(loader=FileSystemLoader(str(dossier_modeles)), autoescape=select_autoescape(["html", "j2"]))
    donnees = [{
        "id": s["id"], "titre": s["titre"], "lien": s["lien"], "source": s["source"],
        "date": (s["publie_le"] or s["detecte_le"] or "")[:10], "score": s["score"], "priorite": s["priorite"],
        "evenement": _lib(taxo, "evenements", s["evenement"]), "secteurs": _lib(taxo, "secteurs", s["secteurs"]),
        "niveaux": _lib(taxo, "niveaux", s["niveaux"]), "entreprise": s["entreprise"] or "",
        "personne": s["personne"] or "", "statut": LIBELLES_STATUT[s["statut"]], "notes": s["notes"] or "",
        "contexte": _contexte(s), "autres": s.get("autres_sources") or "",
    } for s in signaux]
    # Encodage JSON sûr dans une balise <script> (aucune balise ne peut s'en échapper).
    js = json.dumps(donnees, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return env.get_template("tableau_de_bord.html.j2").render(
        donnees_json=js, genere_le=genere_le, total=len(donnees),
        secteurs=[v["libelle"] for v in taxo["secteurs"].values()],
        evenements=[v["libelle"] for v in taxo["evenements"].values()],
        statuts=list(LIBELLES_STATUT.values()),
    )
