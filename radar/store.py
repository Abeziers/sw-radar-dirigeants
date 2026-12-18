"""Stockage SQLite : signaux détectés et suivi de prospection."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

STATUTS = ["nouveau", "a_qualifier", "a_contacter", "contacte", "rdv", "mandat", "ecarte"]
LIBELLES_STATUT = {
    "nouveau": "Nouveau", "a_qualifier": "À qualifier", "a_contacter": "À contacter",
    "contacte": "Contacté", "rdv": "RDV obtenu", "mandat": "Mandat signé", "ecarte": "Écarté",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS signaux (
    id TEXT PRIMARY KEY,
    titre TEXT NOT NULL,
    lien TEXT,
    source TEXT,
    resume TEXT,
    publie_le TEXT,
    detecte_le TEXT NOT NULL,
    secteurs TEXT,
    niveaux TEXT,
    evenement TEXT,
    score INTEGER,
    priorite TEXT,
    mots_cles TEXT,
    personne TEXT,
    entreprise TEXT,
    statut TEXT NOT NULL DEFAULT 'nouveau',
    relance_le TEXT,
    notes TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_signaux_score ON signaux(score DESC);
CREATE TABLE IF NOT EXISTS sante_sources (
    nom TEXT PRIMARY KEY,
    dernier_essai TEXT,
    dernier_succes TEXT,
    ok INTEGER,
    nb_articles INTEGER,
    erreur TEXT,
    echecs_consecutifs INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS entreprises (
    cle TEXT PRIMARY KEY,
    trouve INTEGER,
    siren TEXT,
    nom TEXT,
    categorie TEXT,
    effectif TEXT,
    naf TEXT,
    ca INTEGER,
    dirigeants TEXT,
    maj_le TEXT
);
CREATE TABLE IF NOT EXISTS historique (
    signal_id TEXT NOT NULL,
    le TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT
);
"""


# Colonnes ajoutées après la première version : ajoutées à la volée aux bases existantes.
COLONNES_V2 = {
    "couverture": "INTEGER DEFAULT 1",
    "autres_sources": "TEXT DEFAULT ''",
    "siren": "TEXT",
    "categorie_ent": "TEXT",
    "effectif": "TEXT",
    "cible": "INTEGER DEFAULT 0",
}


def identifiant(titre: str, lien: str | None) -> str:
    """Même article relayé par plusieurs flux = même identifiant (basé sur le titre normalisé)."""
    from .classify import normaliser
    import re
    base = re.sub(r"\s+-\s+[^-]+$", "", titre or "")  # sans le nom du média
    base = re.sub(r"[^\w ]", "", normaliser(base))
    return hashlib.sha1((base or lien or "").encode()).hexdigest()[:10]


def ouvrir(chemin: str | Path) -> sqlite3.Connection:
    Path(chemin).parent.mkdir(parents=True, exist_ok=True)
    cx = sqlite3.connect(chemin)
    cx.row_factory = sqlite3.Row
    cx.executescript(SCHEMA)
    existantes = {r[1] for r in cx.execute("PRAGMA table_info(signaux)")}
    for col, defn in COLONNES_V2.items():
        if col not in existantes:
            cx.execute(f"ALTER TABLE signaux ADD COLUMN {col} {defn}")
    return cx


def maintenant() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _titre_cle(titre: str) -> str:
    import re
    from .classify import normaliser
    return re.sub(r"[^\w ]", " ", normaliser(re.sub(r"\s+-\s+[^-]+$", "", titre or "")))


def doublon_de(cx: sqlite3.Connection, s: dict, seuil: int = 85) -> str | None:
    """Cherche un signal récent décrivant le même événement (autre média, autre titre)."""
    from rapidfuzz import fuzz
    quand = s.get("detecte_le") or maintenant()
    if s.get("personne"):
        r = cx.execute(
            """SELECT id FROM signaux WHERE lower(personne) = lower(?) AND evenement IS ?
               AND abs(julianday(?) - julianday(detecte_le)) < 14""",
            (s["personne"], s.get("evenement"), quand)).fetchone()
        if r:
            return r["id"]
    cle = _titre_cle(s["titre"])
    for r in cx.execute("SELECT id, titre FROM signaux WHERE abs(julianday(?) - julianday(detecte_le)) < 5", (quand,)):
        if fuzz.token_set_ratio(cle, _titre_cle(r["titre"])) >= seuil:
            return r["id"]
    return None


def inserer(cx: sqlite3.Connection, s: dict) -> bool:
    """Insère un signal ; renvoie False s'il était déjà connu (le suivi existant est préservé).

    Un même événement repris par un autre média (titre proche, ou même dirigeant et même type
    d'événement sous 14 jours) n'est pas dupliqué : on augmente sa « couverture », ce qui
    relève légèrement son score (un événement repris partout est plus important).
    """
    if cx.execute("SELECT 1 FROM signaux WHERE id = ?", (s["id"],)).fetchone():
        return False
    deja = doublon_de(cx, s)
    if deja:
        r = cx.execute("SELECT couverture, autres_sources, source, score FROM signaux WHERE id = ?", (deja,)).fetchone()
        autres = [x for x in (r["autres_sources"] or "").split(" | ") if x]
        if s.get("source") and s["source"] != r["source"] and s["source"] not in autres:
            autres.append(s["source"])
            bonus = 3 if len(autres) <= 3 else 0
            score = min(100, r["score"] + bonus)
            cx.execute("UPDATE signaux SET couverture = ?, autres_sources = ?, score = ?, priorite = ? WHERE id = ?",
                       (1 + len(autres), " | ".join(autres), score, priorite_de(score), deja))
        return False
    cx.execute(
        """INSERT INTO signaux
        (id, titre, lien, source, resume, publie_le, detecte_le, secteurs, niveaux, evenement,
         score, priorite, mots_cles, personne, entreprise, cible)
        VALUES (:id, :titre, :lien, :source, :resume, :publie_le, :detecte_le, :secteurs, :niveaux,
                :evenement, :score, :priorite, :mots_cles, :personne, :entreprise, :cible)""",
        {**s, "detecte_le": s.get("detecte_le") or maintenant(), "cible": int(bool(s.get("cible"))),
         **{k: json.dumps(s.get(k, []), ensure_ascii=False) for k in ("secteurs", "niveaux", "mots_cles")}},
    )
    cx.execute("INSERT INTO historique VALUES (?, ?, 'detecte', ?)", (s["id"], maintenant(), s.get("source")))
    return True


def priorite_de(score: int) -> str:
    return "A" if score >= 70 else "B" if score >= 50 else "C"


def noter_sante(cx: sqlite3.Connection, nom: str, ok: bool, nb: int, erreur: str | None) -> None:
    now = maintenant()
    cx.execute(
        """INSERT INTO sante_sources (nom, dernier_essai, dernier_succes, ok, nb_articles, erreur, echecs_consecutifs)
           VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(nom) DO UPDATE SET dernier_essai = excluded.dernier_essai,
             dernier_succes = COALESCE(excluded.dernier_succes, dernier_succes), ok = excluded.ok,
             nb_articles = excluded.nb_articles, erreur = excluded.erreur,
             echecs_consecutifs = CASE WHEN excluded.ok = 1 THEN 0 ELSE echecs_consecutifs + 1 END""",
        (nom, now, now if ok else None, int(ok), nb, erreur, 0 if ok else 1))


def sources_en_panne(cx: sqlite3.Connection, seuil: int = 3) -> list[dict]:
    return [dict(r) for r in cx.execute(
        "SELECT * FROM sante_sources WHERE echecs_consecutifs >= ? ORDER BY echecs_consecutifs DESC", (seuil,))]


def maj_suivi(cx: sqlite3.Connection, sid: str, statut: str | None = None, note: str | None = None,
              relance_le: str | None = None, entreprise: str | None = None, personne: str | None = None) -> None:
    ligne = cx.execute("SELECT notes FROM signaux WHERE id = ?", (sid,)).fetchone()
    if not ligne:
        raise KeyError(f"Signal inconnu : {sid}")
    if statut:
        if statut not in STATUTS:
            raise ValueError(f"Statut inconnu : {statut}. Valeurs possibles : {', '.join(STATUTS)}")
        cx.execute("UPDATE signaux SET statut = ? WHERE id = ?", (statut, sid))
        cx.execute("INSERT INTO historique VALUES (?, ?, 'statut', ?)", (sid, maintenant(), statut))
    if note:
        notes = (ligne["notes"] + "\n" if ligne["notes"] else "") + f"[{maintenant()[:10]}] {note}"
        cx.execute("UPDATE signaux SET notes = ? WHERE id = ?", (notes, sid))
        cx.execute("INSERT INTO historique VALUES (?, ?, 'note', ?)", (sid, maintenant(), note))
    for champ, valeur in (("relance_le", relance_le), ("entreprise", entreprise), ("personne", personne)):
        if valeur:
            cx.execute(f"UPDATE signaux SET {champ} = ? WHERE id = ?", (valeur, sid))
    cx.commit()


def lister(cx: sqlite3.Connection, depuis: str | None = None, statuts: list[str] | None = None,
           priorite_min: str | None = None, secteur: str | None = None) -> list[dict]:
    req, params = "SELECT * FROM signaux WHERE statut != 'ecarte'" if not statuts else "SELECT * FROM signaux WHERE 1=1", []
    if depuis:
        req += " AND detecte_le >= ?"
        params.append(depuis)
    if statuts:
        req += f" AND statut IN ({','.join('?' * len(statuts))})"
        params += statuts
    if priorite_min:
        req += " AND priorite <= ?"  # 'A' < 'B' < 'C'
        params.append(priorite_min)
    req += " ORDER BY score DESC, publie_le DESC"
    lignes = [decoder(r) for r in cx.execute(req, params)]
    if secteur:
        lignes = [l for l in lignes if secteur in l["secteurs"]]
    return lignes


def obtenir(cx: sqlite3.Connection, sid: str) -> dict:
    r = cx.execute("SELECT * FROM signaux WHERE id = ?", (sid,)).fetchone()
    if not r:
        raise KeyError(f"Signal inconnu : {sid}")
    return decoder(r)


def decoder(r: sqlite3.Row) -> dict:
    d = dict(r)
    for k in ("secteurs", "niveaux", "mots_cles"):
        d[k] = json.loads(d[k] or "[]")
    return d
