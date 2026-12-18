"""Collecte multi-sources (flux RSS, Google Actualités, Bing Actualités, GDELT, BODACC, AMF)
et transformation en signaux classés."""
from __future__ import annotations

import calendar
import html
import json
import re
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, quote_plus, urlencode, urlparse

import feedparser

from .classify import classer, est_pertinent, extraire_entreprise, extraire_personne
from .store import identifiant

AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"
DELAI = 20  # secondes


@dataclass
class Source:
    nom: str
    type: str            # rss | gdelt | bodacc | amf
    url: str = ""
    categorie: str = "general"


# --------------------------------------------------------------------------- utilitaires

def _texte(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def _get_json(url: str) -> dict | list:
    req = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=DELAI) as r:
        return json.loads(r.read().decode("utf-8"))


def lien_reel(lien: str | None) -> str | None:
    """Bing encapsule le lien de l'article dans une redirection : on récupère l'adresse d'origine."""
    if lien and "bing.com" in lien and "url=" in lien:
        vraie = parse_qs(urlparse(lien).query).get("url", [None])[0]
        return vraie or lien
    return lien


# --------------------------------------------------------------------------- construction des sources

def url_google_news(requete: str, langue: str = "fr", pays: str = "FR", fenetre: str | None = "7d") -> str:
    q = f"{requete} when:{fenetre}" if fenetre else requete
    return (f"https://news.google.com/rss/search?q={quote_plus(q)}"
            f"&hl={langue}&gl={pays}&ceid={pays}:{langue}")


def url_bing_news(requete: str) -> str:
    return f"https://www.bing.com/news/search?{urlencode({'q': requete, 'format': 'rss', 'cc': 'fr', 'setlang': 'fr'})}"


def url_gdelt(requete: str, periode: str = "1d", maximum: int = 100) -> str:
    return "https://api.gdeltproject.org/api/v2/doc/doc?" + urlencode({
        "query": requete, "mode": "artlist", "format": "json", "maxrecords": maximum,
        "timespan": periode, "sort": "datedesc"})


def lister_sources(conf: dict) -> list[Source]:
    sources: list[Source] = []
    gn = conf.get("google_news") or {}
    for r in gn.get("requetes", []):
        sources.append(Source(f"Google Actualités : {r}", "rss",
                              url_google_news(r, gn.get("langue", "fr"), gn.get("pays", "FR"), gn.get("fenetre"))))
    for r in (conf.get("bing_news") or {}).get("requetes", []):
        sources.append(Source(f"Bing Actualités : {r}", "rss", url_bing_news(r)))
    gd = conf.get("gdelt") or {}
    for r in gd.get("requetes", []):
        sources.append(Source(f"GDELT : {r}", "gdelt", url_gdelt(r, gd.get("periode", "1d"))))
    for f in conf.get("flux", []) or []:
        if f.get("actif", True):
            sources.append(Source(f["nom"], "rss", f["url"], f.get("categorie", "general")))
    off = conf.get("officiels") or {}
    if (off.get("bodacc") or {}).get("actif"):
        sources.append(Source("BODACC : changements de dirigeants des cibles", "bodacc"))
    if (off.get("amf") or {}).get("actif"):
        sources.append(Source("AMF : informations réglementées des sociétés cotées", "amf"))
    return sources


# --------------------------------------------------------------------------- lecteurs : chacun renvoie des articles bruts

ENTETES = {
    "User-Agent": AGENT,
    "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.9, */*;q=0.8",
    "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8",
}


def telecharger(url: str) -> bytes:
    """Téléchargement avec en-têtes de navigateur : beaucoup de sites refusent les robots par défaut."""
    req = urllib.request.Request(url, headers=ENTETES)
    with urllib.request.urlopen(req, timeout=DELAI) as r:
        return r.read()


def lire_rss(contenu, nom: str) -> list[dict]:
    if isinstance(contenu, str) and contenu.startswith(("http://", "https://")):
        contenu = telecharger(contenu)
    flux = feedparser.parse(contenu)
    if flux.bozo and not flux.entries:
        debut = (contenu[:200] if isinstance(contenu, (bytes, str)) else b"")
        debut = debut.decode("utf-8", "replace") if isinstance(debut, bytes) else debut
        nature = "page HTML (protection anti-robots ou adresse changée)" if "<html" in debut.lower() else "contenu non RSS"
        raise ValueError(f"flux illisible : {nature}")
    articles = []
    for e in flux.entries:
        t = e.get("published_parsed") or e.get("updated_parsed")
        articles.append({
            "titre": _texte(e.get("title", "")),
            "resume": _texte(e.get("summary", ""))[:600],
            "lien": lien_reel(e.get("link")),
            "source": (e.get("source") or {}).get("title") or nom,
            "publie_le": datetime.fromtimestamp(calendar.timegm(t), tz=timezone.utc) if t else None,
        })
    return articles


def lire_gdelt(donnees: dict, nom: str) -> list[dict]:
    articles = []
    for a in (donnees or {}).get("articles", []):
        try:
            publie = datetime.strptime(a.get("seendate", ""), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            publie = None
        articles.append({"titre": _texte(a.get("title", "")), "resume": "", "lien": a.get("url"),
                         "source": a.get("domain") or nom, "publie_le": publie})
    return articles


BODACC_API = ("https://bodacc-datadila.opendatasoft.com/api/explore/v2.1/catalog/datasets/"
              "annonces-commerciales/exports/json")


def url_bodacc(depuis: str, sirens: list[str]) -> str:
    formes = []
    for s in sirens:  # le BODACC écrit parfois le SIREN avec des espaces
        formes += [s, f"{s[:3]} {s[3:6]} {s[6:]}"]
    clause = " OR ".join(f'registre like "{f}"' for f in formes)
    where = (f'familleavis_lib="Modifications diverses" AND dateparution>=date\'{depuis}\''
             + (f" AND ({clause})" if clause else ""))
    return f"{BODACC_API}?{urlencode({'where': where, 'order_by': 'dateparution desc', 'limit': 500})}"


def lire_bodacc(annonces: list, nom: str) -> list[dict]:
    """Une annonce BODACC de modification de l'administration devient un article synthétique."""
    articles = []
    for a in annonces or []:
        modif = a.get("modificationsgenerales") or ""
        try:
            modif = json.loads(modif).get("descriptif", "") if modif.startswith("{") else modif
        except ValueError:
            pass
        if "administration" not in _texte(modif).lower() and "dirigeant" not in _texte(modif).lower():
            continue
        personnes = _texte(str(a.get("listepersonnes") or ""))[:400]
        try:
            publie = datetime.fromisoformat(a.get("dateparution", "")).replace(tzinfo=timezone.utc)
        except ValueError:
            publie = None
        societe = a.get("commercant") or "Société"
        articles.append({
            "titre": f"{societe} : changement de dirigeant publié au BODACC",
            "resume": f"{modif}. {personnes}",
            "lien": a.get("url_complete"),
            "source": "BODACC",
            "publie_le": publie,
            "entreprise": societe,
        })
    return articles


AMF_API = ("https://www.info-financiere.gouv.fr/api/explore/v2.1/catalog/datasets/"
           "flux-amf-new-prod/records")


def url_amf(depuis: str) -> str:
    where = f"uin_dat_amf>=date'{depuis}'"
    return f"{AMF_API}?{urlencode({'where': where, 'order_by': 'uin_dat_amf desc', 'limit': 100})}"


def lire_amf(donnees: dict, nom: str) -> list[dict]:
    articles = []
    for r in (donnees or {}).get("results", []):
        societe = r.get("identificationsociete_iso_nom_soc") or ""
        titre = _texte(r.get("informationdeposee_inf_tit_inf") or "")
        if not titre:
            continue
        try:
            publie = datetime.fromisoformat(str(r.get("uin_dat_amf"))[:19]).replace(tzinfo=timezone.utc)
        except ValueError:
            publie = None
        articles.append({
            "titre": f"{societe} : {titre}" if societe and societe.lower() not in titre.lower() else titre,
            "resume": _texte(f"{r.get('type_d_information') or ''} {r.get('sous_type_d_information') or ''}"),
            "lien": "https://www.info-financiere.gouv.fr/",
            "source": "AMF (info-financiere.gouv.fr)",
            "publie_le": publie,
            "entreprise": societe or None,
        })
    return articles


# --------------------------------------------------------------------------- classement

def vers_signaux(articles: list[dict], taxo: dict, maintenant: datetime | None = None) -> list[dict]:
    signaux = []
    for a in articles:
        if not a["titre"]:
            continue
        c = classer(a["titre"], a["resume"], taxo, a["publie_le"], maintenant)
        if not est_pertinent(c):
            continue
        signaux.append({
            "id": identifiant(a["titre"], a["lien"]),
            "titre": a["titre"],
            "lien": a["lien"],
            "source": a["source"],
            "resume": a["resume"],
            "publie_le": a["publie_le"].isoformat(timespec="seconds") if a["publie_le"] else None,
            "secteurs": c.secteurs,
            "niveaux": c.niveaux,
            "evenement": c.evenement,
            "score": c.score,
            "priorite": c.priorite,
            "mots_cles": c.mots_cles,
            "personne": extraire_personne(a["titre"]),
            "entreprise": a.get("entreprise") or c.cible_nom or extraire_entreprise(a["titre"]),
            "cible": c.cible,
        })
    return signaux


def analyser_flux(contenu, nom_source: str, taxo: dict, maintenant: datetime | None = None) -> list[dict]:
    """Compatibilité : flux RSS (URL, chemin ou texte) → signaux pertinents."""
    return vers_signaux(lire_rss(contenu, nom_source), taxo, maintenant)


def lire_source(src: Source, sirens: list[str], jours: int = 2) -> list[dict]:
    depuis = (datetime.now(timezone.utc) - timedelta(days=jours)).date().isoformat()
    if src.type == "rss":
        return lire_rss(src.url, src.nom)
    if src.type == "gdelt":
        return lire_gdelt(_get_json(src.url), src.nom)
    if src.type == "bodacc":
        if not sirens:
            return []  # sans SIREN de cibles, le BODACC serait noyé de petites sociétés
        return lire_bodacc(_get_json(url_bodacc(depuis, sirens)), src.nom)
    if src.type == "amf":
        return lire_amf(_get_json(url_amf(depuis)), src.nom)
    raise ValueError(f"type de source inconnu : {src.type}")


def collecter(conf: dict, taxo: dict, sirens: list[str] | None = None, journal=print,
              sante=None, pause: float = 0.3) -> list[dict]:
    """Interroge toutes les sources. `sante(nom, ok, nb, erreur)` enregistre l'état de chaque source."""
    resultats, vus = [], set()
    for src in lister_sources(conf):
        try:
            articles = lire_source(src, sirens or [])
            trouves = vers_signaux(articles, taxo)
        except Exception as exc:  # une source en panne ne doit pas bloquer la veille
            journal(f"  ! {src.nom} : {exc}")
            if sante:
                sante(src.nom, False, 0, str(exc)[:300])
            time.sleep(10 if src.type == "gdelt" else pause)
            continue
        nouveaux = [s for s in trouves if s["id"] not in vus]
        vus.update(s["id"] for s in nouveaux)
        resultats += nouveaux
        if sante:
            sante(src.nom, True, len(articles), None)
        journal(f"  {len(nouveaux):>3}/{len(articles):<3} {src.nom}")
        time.sleep(10 if src.type == "gdelt" else pause)  # GDELT : 1 requête / 5 s maximum, avec marge
    return resultats
