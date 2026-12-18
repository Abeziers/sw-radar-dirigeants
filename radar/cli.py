"""Ligne de commande : python -m radar <commande>."""
from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import yaml

from . import collect, enrich, pitch, report, store

RACINE = Path(__file__).resolve().parent.parent
BASE = RACINE / "data" / "radar.sqlite"
MODELES = RACINE / "templates"


def _yaml(nom: str) -> dict:
    return yaml.safe_load((RACINE / nom).read_text(encoding="utf-8"))


def charger_taxo() -> dict:
    """Taxonomie + comptes cibles (config/cibles.yaml), prêts pour le classement."""
    taxo = _yaml("config/taxonomie.yaml")
    chemin = RACINE / "config" / "cibles.yaml"
    if chemin.exists():
        c = yaml.safe_load(chemin.read_text(encoding="utf-8")) or {}
        fonds = [str(x) for x in c.get("fonds") or []]
        taxo["cibles"] = {"noms": [str(x) for x in c.get("entreprises") or []] + fonds,
                          "fonds": fonds, "bonus": c.get("bonus", 10)}
    return taxo


def sirens_cibles(cx, taxo: dict, resoudre: bool = True) -> list[str]:
    """SIREN des entreprises cibles (retrouvés et mis en cache via l'API publique)."""
    sirens = []
    fonds = set(taxo.get("cibles", {}).get("fonds", []))
    for nom in taxo.get("cibles", {}).get("noms", []):
        if nom in fonds:
            continue
        try:
            info = enrich.chercher(cx, nom) if resoudre else None
        except Exception:
            info = None
        if info and info.get("siren") and info.get("categorie") in ("GE", "ETI"):
            sirens.append(info["siren"])
    cx.commit()
    return sirens


def _vivier() -> list[dict]:
    reel = RACINE / "data" / "vivier.csv"
    return pitch.charger_vivier(reel if reel.exists() else RACINE / "data" / "vivier.exemple.csv")


def cmd_collecter(a) -> int:
    taxo, sources = charger_taxo(), _yaml("config/sources.yaml")
    cx = store.ouvrir(a.base)
    sirens = sirens_cibles(cx, taxo, resoudre=not a.sans_enrichissement)
    print(f"Collecte en cours ({len(sirens)} cibles surveillées au BODACC)…")
    signaux = collect.collecter(sources, taxo, sirens,
                                sante=lambda n, ok, nb, err: store.noter_sante(cx, n, ok, nb, err))
    nouveaux = [s for s in signaux if store.inserer(cx, s)]
    cx.commit()
    print(f"{len(signaux)} signaux pertinents, dont {len(nouveaux)} nouveaux.")
    if not a.sans_enrichissement:
        print(f"{enrich.enrichir_signaux(cx)} entreprise(s) enrichie(s).")
    panne = store.sources_en_panne(cx)
    if panne:
        print(f"Attention : {len(panne)} source(s) en échec depuis au moins 3 collectes.")
    return 0


def cmd_sources(a) -> int:
    cx = store.ouvrir(a.base)
    for r in cx.execute("SELECT * FROM sante_sources ORDER BY ok, echecs_consecutifs DESC, nom"):
        etat = "OK " if r["ok"] else "KO "
        print(f"{etat} {r['nb_articles'] or 0:>4} art.  échecs:{r['echecs_consecutifs']}  {r['nom'][:80]}"
              + (f"\n      {r['erreur'][:120]}" if r["erreur"] else ""))
    return 0


def cmd_reclasser(a) -> int:
    """Réapplique la taxonomie actuelle aux signaux déjà enregistrés (le suivi est conservé)."""
    from datetime import datetime as dt
    from .classify import classer, est_pertinent
    taxo, cx = charger_taxo(), store.ouvrir(a.base)
    ecartes = 0
    for s in store.lister(cx):
        publie = dt.fromisoformat(s["publie_le"]) if s["publie_le"] else None
        c = classer(s["titre"], s["resume"] or "", taxo, publie)
        score = min(100, c.score + enrich.BONUS_CATEGORIE.get(s.get("categorie_ent") or "", 0)
                    + 3 * min(max((s.get("couverture") or 1) - 1, 0), 3))
        cx.execute("UPDATE signaux SET secteurs=?, niveaux=?, evenement=?, score=?, priorite=?, mots_cles=?, cible=? WHERE id=?",
                   (json.dumps(c.secteurs, ensure_ascii=False), json.dumps(c.niveaux, ensure_ascii=False), c.evenement,
                    score, store.priorite_de(score), json.dumps(c.mots_cles, ensure_ascii=False), int(c.cible), s["id"]))
        if not est_pertinent(c) and s["statut"] == "nouveau":
            store.maj_suivi(cx, s["id"], statut="ecarte", note="Écarté automatiquement (hors cible)")
            ecartes += 1
    cx.commit()
    print(f"Signaux reclassés ; {ecartes} écarté(s) car hors cible.")
    return 0


def cmd_rapport(a) -> int:
    taxo, cx = charger_taxo(), store.ouvrir(a.base)
    depuis = (datetime.now(timezone.utc) - timedelta(days=a.jours)).isoformat(timespec="seconds")
    signaux = store.lister(cx, depuis=depuis, priorite_min=a.priorite)
    horizon = (date.today() + timedelta(days=7)).isoformat()
    relances = [s for s in store.lister(cx, statuts=["a_contacter", "contacte", "rdv"])
                if s["relance_le"] and s["relance_le"] <= horizon]
    titre = a.titre or f"Veille dirigeants — {date.today():%d/%m/%Y}"
    md = report.synthese_markdown(signaux, taxo, titre, sorted(relances, key=lambda s: s["relance_le"]),
                                  store.sources_en_panne(cx))
    if a.sortie:
        Path(a.sortie).parent.mkdir(parents=True, exist_ok=True)
        Path(a.sortie).write_text(md, encoding="utf-8")
        print(f"Rapport écrit : {a.sortie} ({len(signaux)} signaux)")
    else:
        print(md)
    return 0


def cmd_tableau(a) -> int:
    taxo, cx = _yaml("config/taxonomie.yaml"), store.ouvrir(a.base)
    signaux = [s for s in store.lister(cx) if s["statut"] != "ecarte" or a.tout]
    genere = datetime.now().strftime("%d/%m/%Y à %H:%M")
    Path(a.sortie).parent.mkdir(parents=True, exist_ok=True)
    Path(a.sortie).write_text(report.tableau_de_bord(signaux, taxo, MODELES, genere), encoding="utf-8")
    print(f"Tableau de bord écrit : {a.sortie} ({len(signaux)} signaux)")
    return 0


def cmd_liste(a) -> int:
    cx = store.ouvrir(a.base)
    for s in store.lister(cx, statuts=a.statut, priorite_min=a.priorite, secteur=a.secteur)[: a.max]:
        print(f"{s['id']}  {s['priorite']} {s['score']:>3}  {store.LIBELLES_STATUT[s['statut']]:<13} {s['titre'][:90]}")
    return 0


def cmd_pitch(a) -> int:
    taxo, cabinet, cx = _yaml("config/taxonomie.yaml"), _yaml("data/cabinet.yaml"), store.ouvrir(a.base)
    s = store.obtenir(cx, a.ref)
    texte = pitch.generer(s, cabinet, _vivier(), taxo, MODELES)
    sortie = Path(a.sortie or RACINE / "pitchs" / f"{date.today()}_{s['id']}.md")
    sortie.parent.mkdir(parents=True, exist_ok=True)
    sortie.write_text(texte, encoding="utf-8")
    print(texte)
    print(f"\n→ Enregistré dans {sortie}")
    if s["statut"] in ("nouveau", "a_qualifier"):
        store.maj_suivi(cx, s["id"], statut="a_contacter", note="Pitch préparé")
    return 0


def cmd_suivi(a) -> int:
    cx = store.ouvrir(a.base)
    store.maj_suivi(cx, a.ref, statut=a.statut, note=a.note, relance_le=a.relance,
                    entreprise=a.entreprise, personne=a.personne)
    s = store.obtenir(cx, a.ref)
    print(f"{s['id']} → {store.LIBELLES_STATUT[s['statut']]}" + (f", relance le {s['relance_le']}" if s["relance_le"] else ""))
    return 0


def cmd_export(a) -> int:
    cx = store.ouvrir(a.base)
    lignes = store.lister(cx)
    champs = ["id", "priorite", "score", "statut", "publie_le", "titre", "entreprise", "personne", "evenement",
              "secteurs", "niveaux", "source", "lien", "relance_le", "notes"]
    with open(a.sortie, "w", newline="", encoding="utf-8-sig") as f:  # utf-8-sig : lisible directement dans Excel
        w = csv.DictWriter(f, fieldnames=champs, delimiter=";", extrasaction="ignore")
        w.writeheader()
        for s in lignes:
            w.writerow({**s, "secteurs": ", ".join(s["secteurs"]), "niveaux": ", ".join(s["niveaux"])})
    print(f"{len(lignes)} lignes exportées dans {a.sortie}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="radar", description="Veille des recrutements comex/codir — Stanton Wallace")
    p.add_argument("--base", default=str(BASE), help="chemin de la base SQLite")
    sp = p.add_subparsers(dest="commande", required=True)

    co = sp.add_parser("collecter", help="interroger les sources et enregistrer les nouveaux signaux")
    co.add_argument("--sans-enrichissement", action="store_true", help="ne pas interroger l'API entreprises")
    co.set_defaults(f=cmd_collecter)
    sp.add_parser("sources", help="état de santé de chaque source").set_defaults(f=cmd_sources)

    sp.add_parser("reclasser", help="réappliquer la taxonomie aux signaux existants").set_defaults(f=cmd_reclasser)

    r = sp.add_parser("rapport", help="synthèse Markdown des signaux récents")
    r.add_argument("--jours", type=int, default=1)
    r.add_argument("--priorite", choices=list("ABC"), help="priorité minimale (A = la plus haute)")
    r.add_argument("--titre")
    r.add_argument("--sortie")
    r.set_defaults(f=cmd_rapport)

    t = sp.add_parser("tableau", help="générer le tableau de bord HTML")
    t.add_argument("--sortie", default=str(RACINE / "docs" / "index.html"))
    t.add_argument("--tout", action="store_true", help="inclure les signaux écartés")
    t.set_defaults(f=cmd_tableau)

    l = sp.add_parser("liste", help="lister les signaux dans le terminal")
    l.add_argument("--statut", nargs="*", choices=store.STATUTS)
    l.add_argument("--priorite", choices=list("ABC"))
    l.add_argument("--secteur")
    l.add_argument("--max", type=int, default=30)
    l.set_defaults(f=cmd_liste)

    pi = sp.add_parser("pitch", help="préparer le message d'approche d'un signal")
    pi.add_argument("ref")
    pi.add_argument("--sortie")
    pi.set_defaults(f=cmd_pitch)

    su = sp.add_parser("suivi", help="mettre à jour le suivi de prospection")
    su.add_argument("ref")
    su.add_argument("--statut", choices=store.STATUTS)
    su.add_argument("--note")
    su.add_argument("--relance", help="date de relance AAAA-MM-JJ")
    su.add_argument("--entreprise")
    su.add_argument("--personne")
    su.set_defaults(f=cmd_suivi)

    e = sp.add_parser("export", help="exporter tous les signaux en CSV (Excel)")
    e.add_argument("--sortie", default="radar_export.csv")
    e.set_defaults(f=cmd_export)

    a = p.parse_args(argv)
    try:
        return a.f(a)
    except (KeyError, ValueError) as exc:
        print(f"Erreur : {exc.args[0] if exc.args else exc}", file=sys.stderr)
        return 1
