"""Préparation des messages d'approche : références et candidats adaptés au signal."""
from __future__ import annotations

import csv
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined


def charger_vivier(chemin: str | Path) -> list[dict]:
    chemin = Path(chemin)
    if not chemin.exists():
        return []
    with chemin.open(encoding="utf-8") as f:
        lignes = list(csv.DictReader(f))
    for l in lignes:
        l["secteurs"] = [s.strip() for s in (l.get("secteurs") or "").split(";") if s.strip()]
    return lignes


def candidats_pour(signal: dict, vivier: list[dict], maximum: int = 3) -> list[dict]:
    """Candidats du même niveau de poste, en priorité ceux qui connaissent le secteur."""
    def note(c):
        return (2 if c.get("niveau") in signal["niveaux"] else 0) + \
               (1 if set(c["secteurs"]) & set(signal["secteurs"]) else 0)
    retenus = [c for c in vivier if c.get("niveau") in signal["niveaux"]]
    if signal["evenement"] == "nomination":
        # Le dirigeant nommé va recomposer son équipe : on propose aussi ses futurs N-1.
        retenus = [c for c in vivier if note(c) >= 1]
    return sorted(retenus, key=note, reverse=True)[:maximum]


def references_pour(signal: dict, cabinet: dict, maximum: int = 3) -> list[str]:
    refs = []
    for s in signal["secteurs"]:
        refs += cabinet.get("references", {}).get(s, [])
    return refs[:maximum]


def generer(signal: dict, cabinet: dict, vivier: list[dict], taxo: dict, dossier_modeles: str | Path) -> str:
    env = Environment(loader=FileSystemLoader(str(dossier_modeles)), undefined=StrictUndefined,
                      trim_blocks=True, lstrip_blocks=True, keep_trailing_newline=True)
    evt = taxo["evenements"].get(signal["evenement"] or "", {})
    return env.get_template("pitch.md.j2").render(
        s=signal,
        cabinet=cabinet["cabinet"],
        evenement=evt.get("libelle", ""),
        angle=evt.get("angle", ""),
        secteurs=[taxo["secteurs"][k]["libelle"] for k in signal["secteurs"]],
        niveaux=[taxo["niveaux"][k]["libelle"] for k in signal["niveaux"]],
        references=references_pour(signal, cabinet),
        candidats=candidats_pour(signal, vivier),
    )
