from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from radar import cli, collect, pitch, report, store
from radar.classify import classer, est_pertinent, extraire_personne

RACINE = Path(__file__).resolve().parent.parent
FLUX = RACINE / "tests" / "fixtures" / "flux.xml"
MAINTENANT = datetime(2026, 12, 18, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def taxo():
    return yaml.safe_load((RACINE / "config/taxonomie.yaml").read_text(encoding="utf-8"))


@pytest.fixture
def signaux(taxo):
    return collect.analyser_flux(FLUX.read_text(encoding="utf-8"), "test", taxo, MAINTENANT)


def test_classement_nomination_industrie(taxo):
    c = classer("Jean Dupont nommé directeur général de Valeo", "", taxo)
    assert c.evenement == "nomination" and "ceo" in c.niveaux and "industrie" in c.secteurs


def test_recherche_prime_sur_nomination(taxo):
    c = classer("Le groupe recrute un directeur financier après la nomination de son PDG", "", taxo)
    assert c.evenement == "recherche"


def test_pas_de_faux_positif_sur_mot_partiel(taxo):
    c = classer("La coopération progresse dans le secteur", "", taxo)
    assert not c.niveaux and not est_pertinent(c)


def test_accents_et_majuscules(taxo):
    c = classer("NOMINATION : Directrice Générale chez Thales", "", taxo)
    assert "ceo" in c.niveaux and "defense" in c.secteurs


def test_analyse_flux_filtre_et_deduplique(signaux):
    titres = [s["titre"] for s in signaux]
    assert len(signaux) == 4  # l'article hors sujet est écarté
    assert not any("coopération" in t for t in titres)
    assert len({s["id"] for s in signaux}) == 3  # même article relayé par deux médias


def test_priorites(signaux):
    par_lien = {s["lien"]: s for s in signaux}
    assert par_lien["https://exemple.fr/c"]["evenement"] == "recherche"
    assert par_lien["https://exemple.fr/c"]["priorite"] == "A"
    assert par_lien["https://exemple.fr/b"]["evenement"] == "depart"
    assert set(par_lien["https://exemple.fr/c"]["secteurs"]) >= {"private_equity", "services"}


def test_extraction_personne():
    assert extraire_personne("Jean-Marc Durand nommé directeur général de Forvia") == "Jean-Marc Durand"
    assert extraire_personne("Marie Dupont rejoint le comex de Sodexo") == "Marie Dupont"
    assert extraire_personne("Le groupe annonce des résultats") is None


def test_stockage_preserve_le_suivi(tmp_path, signaux):
    cx = store.ouvrir(tmp_path / "t.sqlite")
    assert store.inserer(cx, signaux[0])
    store.maj_suivi(cx, signaux[0]["id"], statut="contacte", note="Appel", relance_le="2026-12-22")
    assert not store.inserer(cx, signaux[0])  # une nouvelle collecte n'écrase pas le suivi
    s = store.obtenir(cx, signaux[0]["id"])
    assert s["statut"] == "contacte" and "Appel" in s["notes"] and s["relance_le"] == "2026-12-22"
    with pytest.raises(ValueError):
        store.maj_suivi(cx, s["id"], statut="inconnu")


def test_pitch(taxo, signaux):
    cabinet = yaml.safe_load((RACINE / "data/cabinet.yaml").read_text(encoding="utf-8"))
    vivier = pitch.charger_vivier(RACINE / "data/vivier.exemple.csv")
    s = next(x for x in signaux if x["lien"] == "https://exemple.fr/b")
    texte = pitch.generer(s, cabinet, vivier, taxo, RACINE / "templates")
    assert "Stanton Wallace" in texte
    assert "CFO groupe coté" in texte  # candidat de même niveau (CFO) proposé
    assert "C003" not in texte and "C002" in texte  # seul le candidat de même niveau est proposé
    assert "Message LinkedIn" in texte and "E-mail d'approche" in texte


def test_rapport_et_tableau(taxo, signaux):
    for s in signaux:
        s.update(statut="nouveau", notes="", detecte_le="2026-12-18", relance_le=None)
    md = report.synthese_markdown(signaux, taxo, "Test")
    assert "Priorité A" in md and "| Score |" in md
    signaux[0]["titre"] = "</script><script>alert(1)</script>"
    html = report.tableau_de_bord(signaux, taxo, RACINE / "templates", "aujourd'hui")
    assert "</script><script>alert" not in html  # pas d'injection possible via un titre d'article


def test_cli_bout_en_bout(tmp_path, signaux, capsys):
    base = str(tmp_path / "b.sqlite")
    cx = store.ouvrir(base)
    for s in signaux:
        store.inserer(cx, s)
    cx.commit()
    ref = signaux[0]["id"]
    assert cli.main(["--base", base, "suivi", ref, "--statut", "rdv", "--relance", "2026-12-20"]) == 0
    assert cli.main(["--base", base, "pitch", ref, "--sortie", str(tmp_path / "p.md")]) == 0
    assert cli.main(["--base", base, "tableau", "--sortie", str(tmp_path / "i.html")]) == 0
    assert cli.main(["--base", base, "rapport", "--jours", "3650", "--sortie", str(tmp_path / "r.md")]) == 0
    assert cli.main(["--base", base, "export", "--sortie", str(tmp_path / "e.csv")]) == 0
    assert cli.main(["--base", base, "suivi", "inexistant", "--statut", "rdv"]) == 1
    assert "Relances prévues" in (tmp_path / "r.md").read_text(encoding="utf-8")


def test_exclusions_et_plafond_hors_secteur(taxo):
    assert not est_pertinent(classer("Ayelet Shaked nommée directrice générale du ministère de la Défense", "", taxo))
    c = classer("Le directeur financier de Truecaller démissionne", "", taxo)
    assert est_pertinent(c) and not c.secteurs and c.priorite == "B" and c.score <= 64
    assert "services" not in classer("X nommé au conseil d'administration, directeur général", "", taxo).secteurs


def test_meme_evenement_sous_plusieurs_titres(tmp_path, signaux):
    cx = store.ouvrir(tmp_path / "d.sqlite")
    s = next(x for x in signaux if x["personne"] == "Jean-Marc Durand")
    assert store.inserer(cx, s)
    autre = {**s, "id": "autre00001", "titre": "Forvia : Jean-Marc Durand prend la direction"}
    assert not store.inserer(cx, autre)
