"""Collecte des flux RSS et transformation en signaux classés."""
from __future__ import annotations

import calendar
import html
import re
from datetime import datetime, timezone
from urllib.parse import quote_plus

import feedparser

from .classify import classer, est_pertinent, extraire_entreprise, extraire_personne
from .store import identifiant

AGENT = "Mozilla/5.0 (compatible; veille-dirigeants/1.0)"


def url_google_news(requete: str, langue: str = "fr", pays: str = "FR", fenetre: str | None = "7d") -> str:
    q = f"{requete} when:{fenetre}" if fenetre else requete
    return (f"https://news.google.com/rss/search?q={quote_plus(q)}"
            f"&hl={langue}&gl={pays}&ceid={pays}:{langue}")


def lister_flux(sources: dict) -> list[tuple[str, str]]:
    """Renvoie la liste (nom, url) de tous les flux à interroger."""
    flux = []
    gn = sources.get("google_news") or {}
    for r in gn.get("requetes", []):
        flux.append((f"Google Actualités : {r}",
                     url_google_news(r, gn.get("langue", "fr"), gn.get("pays", "FR"), gn.get("fenetre"))))
    for f in sources.get("flux", []) or []:
        flux.append((f["nom"], f["url"]))
    return flux


def _texte(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def _date(entree) -> datetime | None:
    t = entree.get("published_parsed") or entree.get("updated_parsed")
    return datetime.fromtimestamp(calendar.timegm(t), tz=timezone.utc) if t else None


def analyser_flux(contenu, nom_source: str, taxo: dict, maintenant: datetime | None = None) -> list[dict]:
    """Transforme un flux (URL, chemin ou texte) en signaux pertinents."""
    flux = feedparser.parse(contenu, agent=AGENT)
    signaux = []
    for e in flux.entries:
        titre = _texte(e.get("title", ""))
        resume = _texte(e.get("summary", ""))[:600]
        if not titre:
            continue
        publie = _date(e)
        c = classer(titre, resume, taxo, publie, maintenant)
        if not est_pertinent(c):
            continue
        media = (e.get("source") or {}).get("title")
        signaux.append({
            "id": identifiant(titre, e.get("link")),
            "titre": titre,
            "lien": e.get("link"),
            "source": media or nom_source,
            "resume": resume,
            "publie_le": publie.isoformat(timespec="seconds") if publie else None,
            "secteurs": c.secteurs,
            "niveaux": c.niveaux,
            "evenement": c.evenement,
            "score": c.score,
            "priorite": c.priorite,
            "mots_cles": c.mots_cles,
            "personne": extraire_personne(titre),
            "entreprise": extraire_entreprise(titre),
        })
    return signaux


def collecter(sources: dict, taxo: dict, journal=print) -> list[dict]:
    resultats, vus = [], set()
    for nom, url in lister_flux(sources):
        try:
            trouves = analyser_flux(url, nom, taxo)
        except Exception as exc:  # une source en panne ne doit pas bloquer la veille
            journal(f"  ! {nom} : {exc}")
            continue
        nouveaux = [s for s in trouves if s["id"] not in vus]
        vus.update(s["id"] for s in nouveaux)
        resultats += nouveaux
        journal(f"  {len(nouveaux):>3} signal(aux) — {nom}")
    return resultats
