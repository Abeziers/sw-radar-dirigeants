"""Classement d'un signal : secteur, niveau du poste, type d'événement, score de priorité."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache


def normaliser(texte: str) -> str:
    """Minuscules, sans accents, espaces simplifiés."""
    texte = unicodedata.normalize("NFKD", texte or "")
    texte = "".join(c for c in texte if not unicodedata.combining(c))
    texte = texte.lower().replace("’", "'")
    return re.sub(r"\s+", " ", texte).strip()


@lru_cache(maxsize=None)
def _motif(mot: str) -> re.Pattern:
    # Limites de mot pour éviter les faux positifs ("coo" dans "cooperation").
    return re.compile(r"(?<![\w])" + re.escape(normaliser(mot)) + r"(?![\w])")


def trouver(texte_norm: str, mots: list[str]) -> list[str]:
    return [m for m in mots if _motif(m).search(texte_norm)]


@dataclass
class Classement:
    secteurs: list[str] = field(default_factory=list)
    niveaux: list[str] = field(default_factory=list)
    evenement: str | None = None
    score: int = 0
    priorite: str = "C"
    mots_cles: list[str] = field(default_factory=list)
    exclu: bool = False
    cible: bool = False
    cible_nom: str | None = None


def classer(titre: str, resume: str, taxo: dict, publie_le: datetime | None = None,
            maintenant: datetime | None = None) -> Classement:
    texte = normaliser(f"{titre} {resume}")
    c = Classement()

    for cle, s in taxo["secteurs"].items():
        trouves = trouver(texte, s["mots"])
        if trouves:
            c.secteurs.append(cle)
            c.mots_cles += trouves

    poids_niveau = 0
    for cle, n in taxo["niveaux"].items():
        trouves = trouver(texte, n["mots"])
        if trouves:
            c.niveaux.append(cle)
            c.mots_cles += trouves
            poids_niveau = max(poids_niveau, n["poids"])

    # L'événement retenu est celui de plus fort poids (une recherche ouverte prime sur une nomination).
    poids_evt = 0
    for cle, e in taxo["evenements"].items():
        trouves = trouver(texte, e["mots"])
        if trouves and e["poids"] > poids_evt:
            c.evenement, poids_evt = cle, e["poids"]
            c.mots_cles += trouves

    cibles = taxo.get("cibles") or {}
    noms = trouver(texte, cibles.get("noms", []))
    if noms:
        c.cible, c.cible_nom = True, max(noms, key=len)
        if set(noms) & set(cibles.get("fonds", [])) and "private_equity" not in c.secteurs:
            c.secteurs.append("private_equity")

    c.exclu = bool(trouver(texte, taxo.get("exclusions", [])))
    score = poids_niveau + poids_evt + (15 if c.secteurs else 0)
    if c.cible:
        score += cibles.get("bonus", 10)
    if publie_le:
        maintenant = maintenant or datetime.now(timezone.utc)
        age_jours = (maintenant - publie_le).total_seconds() / 86400
        score += 10 if age_jours <= 3 else 5 if age_jours <= 10 else 0
    # Secteur non reconnu : le signal peut rester intéressant mais ne dépasse pas la priorité B.
    c.score = min(score, 100 if c.secteurs else 64)
    c.priorite = "A" if c.score >= 70 else "B" if c.score >= 50 else "C"
    c.mots_cles = sorted(set(c.mots_cles))
    return c


def est_pertinent(c: Classement) -> bool:
    """Un signal n'est retenu que s'il touche un poste de direction ET un événement."""
    return bool(c.niveaux) and c.evenement is not None and not c.exclu


_MAJ, _MIN = "A-ZÉÈÀÂÎÔÛÇ", "a-zéèëêàâîïôöûüç"
_PRENOM = rf"[{_MAJ}][{_MIN}]+(?:-[{_MAJ}][{_MIN}]+)?"
_NOM = rf"[{_MAJ}][{_MAJ}{_MIN}'\-]+"
_PERSONNE = re.compile(
    rf"({_PRENOM}(?:\s+{_NOM}){{1,2}})"
    r"\s+(?:est\s+|a\s+été\s+)?(?:nommée?|rejoint|devient|prend|quitte|succède|succede|est\s+promue?)"
)
_ENTREPRISE = re.compile(r"\b(?:chez|de|du|d'|à la tête de|a la tete de)\s*([A-Z][\w&\-\.]+(?:\s+[A-Z][\w&\-\.]+){0,2})")


def extraire_personne(titre: str) -> str | None:
    m = _PERSONNE.search(titre or "")
    return m.group(1).strip() if m else None


def extraire_entreprise(titre: str) -> str | None:
    """Heuristique simple ; à corriger à la main dans la fiche si besoin."""
    titre = re.sub(r"\s+-\s+[^-]+$", "", titre or "")  # retire " - Nom du média"
    for m in _ENTREPRISE.finditer(titre):
        nom = m.group(1).strip(" .,")
        if nom.lower() not in {"la", "le", "les", "son", "sa"}:
            return nom
    return None
