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
CREATE TABLE IF NOT EXISTS historique (
    signal_id TEXT NOT NULL,
    le TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT
);
"""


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
    return cx


def maintenant() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def inserer(cx: sqlite3.Connection, s: dict) -> bool:
    """Insère un signal ; renvoie False s'il était déjà connu (le suivi existant est préservé).

    Un même événement repris sous des titres différents (même dirigeant, même type, moins de
    14 jours d'écart) est considéré comme déjà connu.
    """
    if s.get("personne"):
        deja = cx.execute(
            """SELECT id FROM signaux WHERE lower(personne) = lower(?) AND evenement IS ?
               AND julianday(?) - julianday(detecte_le) < 14""",
            (s["personne"], s.get("evenement"), s.get("detecte_le") or maintenant())).fetchone()
        if deja:
            return False
    cur = cx.execute(
        """INSERT OR IGNORE INTO signaux
        (id, titre, lien, source, resume, publie_le, detecte_le, secteurs, niveaux, evenement,
         score, priorite, mots_cles, personne, entreprise)
        VALUES (:id, :titre, :lien, :source, :resume, :publie_le, :detecte_le, :secteurs, :niveaux,
                :evenement, :score, :priorite, :mots_cles, :personne, :entreprise)""",
        {**s, "detecte_le": s.get("detecte_le") or maintenant(),
         **{k: json.dumps(s.get(k, []), ensure_ascii=False) for k in ("secteurs", "niveaux", "mots_cles")}},
    )
    if cur.rowcount:
        cx.execute("INSERT INTO historique VALUES (?, ?, 'detecte', ?)", (s["id"], maintenant(), s.get("source")))
    return bool(cur.rowcount)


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
