"""Enrichissement des entreprises via l'API publique Recherche d'entreprises (data.gouv.fr, sans clé).

Donne le SIREN, la catégorie (GE / ETI / PME), la tranche d'effectif, le code NAF, le chiffre
d'affaires et les dirigeants déclarés. Résultats mis en cache dans la base pour limiter les appels.
"""
from __future__ import annotations

import json
import sqlite3
import time
import urllib.request
from urllib.parse import urlencode

from .classify import normaliser
from .store import maintenant, priorite_de

API = "https://recherche-entreprises.api.gouv.fr/search"

TRANCHES = {
    "00": "0", "01": "1-2", "02": "3-5", "03": "6-9", "11": "10-19", "12": "20-49", "21": "50-99",
    "22": "100-199", "31": "200-249", "32": "250-499", "41": "500-999", "42": "1 000-1 999",
    "51": "2 000-4 999", "52": "5 000-9 999", "53": "10 000 et plus",
}
RANG_CATEGORIE = {"GE": 3, "ETI": 2, "PME": 1}
BONUS_CATEGORIE = {"GE": 10, "ETI": 5}


def appeler(nom: str) -> dict:
    url = f"{API}?{urlencode({'q': nom, 'per_page': 10, 'page': 1})}"
    req = urllib.request.Request(url, headers={"User-Agent": "veille-dirigeants/2.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def meilleur_resultat(nom: str, reponse: dict, seuil: int = 80) -> dict | None:
    """Choisit l'entreprise la plus plausible : nom proche, puis la plus grosse (évite les holdings vides)."""
    from rapidfuzz import fuzz
    cible = normaliser(nom)
    candidats = []
    for r in (reponse or {}).get("results", []):
        enseignes = ((r.get("siege") or {}).get("liste_enseignes") or [])
        noms = [n for n in (r.get("nom_complet"), r.get("nom_raison_sociale"), *enseignes) if n]
        proximite = max((fuzz.token_set_ratio(cible, normaliser(n)) for n in noms), default=0)
        if proximite >= seuil:
            exact = max((fuzz.ratio(cible, normaliser(n)) for n in noms), default=0)
            candidats.append((RANG_CATEGORIE.get(r.get("categorie_entreprise") or "", 0),
                              exact, r.get("tranche_effectif_salarie") or "", r))
    if not candidats:
        return None
    # Priorité : grande entreprise, puis nom le plus exact (Thales SA plutôt que Thales Alenia Space), puis effectif.
    return max(candidats, key=lambda c: c[:3])[3]


def resumer(r: dict) -> dict:
    finances = r.get("finances") or {}
    derniere = finances[max(finances)] if finances else {}
    dirigeants = [
        {"nom": " ".join(x for x in (d.get("prenoms"), d.get("nom")) if x) or d.get("denomination"),
         "qualite": d.get("qualite")}
        for d in (r.get("dirigeants") or [])[:12]
    ]
    return {
        "siren": r.get("siren"),
        "nom": r.get("nom_complet"),
        "categorie": r.get("categorie_entreprise"),
        "effectif": TRANCHES.get(r.get("tranche_effectif_salarie") or "", None),
        "naf": r.get("activite_principale"),
        "ca": derniere.get("ca"),
        "dirigeants": dirigeants,
    }


def chercher(cx: sqlite3.Connection, nom: str, appel=appeler) -> dict | None:
    cle = normaliser(nom)
    r = cx.execute("SELECT * FROM entreprises WHERE cle = ?", (cle,)).fetchone()
    if r:
        if not r["trouve"]:
            return None
        d = dict(r)
        d["dirigeants"] = json.loads(d["dirigeants"] or "[]")
        return d
    trouve = meilleur_resultat(nom, appel(nom))
    info = resumer(trouve) if trouve else {}
    cx.execute("""INSERT OR REPLACE INTO entreprises (cle, trouve, siren, nom, categorie, effectif, naf, ca, dirigeants, maj_le)
                  VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
               (cle, int(bool(trouve)), info.get("siren"), info.get("nom"), info.get("categorie"), info.get("effectif"),
                info.get("naf"), info.get("ca"), json.dumps(info.get("dirigeants", []), ensure_ascii=False), maintenant()))
    return info or None


def enrichir_signaux(cx: sqlite3.Connection, maximum: int = 40, appel=appeler, pause: float = 0.25,
                     journal=print) -> int:
    """Enrichit les signaux A/B récents qui ont une entreprise identifiée et pas encore de SIREN."""
    lignes = cx.execute(
        """SELECT id, entreprise, score FROM signaux WHERE siren IS NULL AND entreprise IS NOT NULL
           AND entreprise != '' AND priorite IN ('A', 'B') AND statut != 'ecarte'
           ORDER BY detecte_le DESC LIMIT ?""", (maximum,)).fetchall()
    faits = 0
    for l in lignes:
        try:
            info = chercher(cx, l["entreprise"], appel)
        except Exception as exc:  # API indisponible : on réessaiera au prochain passage
            journal(f"  ! enrichissement {l['entreprise']} : {exc}")
            break
        if info:
            score = min(100, l["score"] + BONUS_CATEGORIE.get(info.get("categorie") or "", 0))
            cx.execute("""UPDATE signaux SET siren = ?, categorie_ent = ?, effectif = ?, score = ?, priorite = ?
                          WHERE id = ?""",
                       (info["siren"], info.get("categorie"), info.get("effectif"), score, priorite_de(score), l["id"]))
            faits += 1
        else:
            cx.execute("UPDATE signaux SET siren = '' WHERE id = ?", (l["id"],))  # non trouvé : ne pas réessayer
        time.sleep(pause)
    cx.commit()
    return faits
