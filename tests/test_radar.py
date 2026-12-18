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


# ----------------------------------------------------------------------------- v2

from radar import enrich


def test_lien_bing_decode():
    l = "https://www.bing.com/news/apiclick.aspx?ref=FexRss&aid=&tid=x&url=https%3a%2f%2fexemple.fr%2farticle&c=1"
    assert collect.lien_reel(l) == "https://exemple.fr/article"
    assert collect.lien_reel("https://exemple.fr/x") == "https://exemple.fr/x"


def test_lecteurs_gdelt_bodacc_amf(taxo):
    g = collect.lire_gdelt({"articles": [{"title": "Marie Martin nommée directrice générale de Sodexo",
                                          "url": "https://ex.fr/g", "seendate": "20261218T080000Z",
                                          "domain": "ex.fr"}]}, "gdelt")
    assert g[0]["publie_le"].day == 18 and g[0]["source"] == "ex.fr"
    b = collect.lire_bodacc([{"commercant": "THALES", "dateparution": "2026-12-17",
                              "modificationsgenerales": '{"descriptif": "Modification survenue sur l\'administration."}',
                              "listepersonnes": "Directeur général : Dupont Jean", "url_complete": "https://bodacc.fr/x"},
                             {"commercant": "AUTRE", "dateparution": "2026-12-17",
                              "modificationsgenerales": '{"descriptif": "Modification du capital."}'}], "bodacc")
    assert len(b) == 1 and b[0]["entreprise"] == "THALES"
    signaux = collect.vers_signaux(b, taxo, MAINTENANT)
    assert signaux and signaux[0]["evenement"] == "nomination"
    a = collect.lire_amf({"results": [{"identificationsociete_iso_nom_soc": "SPIE SA",
                                       "informationdeposee_inf_tit_inf": "Nomination d'un nouveau directeur financier",
                                       "uin_dat_amf": "2026-12-17T18:00:00"}]}, "amf")
    assert a[0]["titre"].startswith("SPIE SA :") and collect.vers_signaux(a, taxo, MAINTENANT)


def test_url_bodacc_contient_sirens():
    u = collect.url_bodacc("2026-12-16", ["552059024"])
    assert "552059024" in u and "552+059+024" in u


def test_lister_sources_tous_types():
    conf = {"google_news": {"requetes": ["a"]}, "bing_news": {"requetes": ["b"]}, "gdelt": {"requetes": ["c"]},
            "flux": [{"nom": "x", "url": "https://x"}, {"nom": "off", "url": "https://y", "actif": False}],
            "officiels": {"bodacc": {"actif": True}, "amf": {"actif": True}}}
    types = [s.type for s in collect.lister_sources(conf)]
    assert types == ["rss", "rss", "gdelt", "rss", "bodacc", "amf"]


def test_regroupement_meme_histoire_autre_media(tmp_path):
    cx = store.ouvrir(tmp_path / "c.sqlite")
    base = {"lien": "l", "resume": "", "publie_le": None, "secteurs": ["industrie"], "niveaux": ["ceo"],
            "evenement": "nomination", "score": 68, "priorite": "B", "mots_cles": [], "personne": None, "entreprise": None}
    assert store.inserer(cx, {**base, "id": "a1", "titre": "Chancerelle nomme Jacques Klimczak directeur général - Le JDE", "source": "JDE"})
    assert not store.inserer(cx, {**base, "id": "a2", "titre": "La conserverie Chancerelle nomme Jacques Klimczak directeur général - Process", "source": "Process"})
    assert not store.inserer(cx, {**base, "id": "a3", "titre": "Chancerelle nomme Jacques Klimczak au poste de directeur général - BE", "source": "BE"})
    s = store.obtenir(cx, "a1")
    assert s["couverture"] == 3 and s["score"] == 74 and s["priorite"] == "A" and "Process" in s["autres_sources"]
    assert store.inserer(cx, {**base, "id": "b1", "titre": "Valeo annonce un plan d'investissement et nomme un DAF", "source": "X"})


def test_sante_des_sources(tmp_path):
    cx = store.ouvrir(tmp_path / "s.sqlite")
    for _ in range(3):
        store.noter_sante(cx, "flux cassé", False, 0, "HTTP 404")
    store.noter_sante(cx, "flux ok", True, 12, None)
    assert [p["nom"] for p in store.sources_en_panne(cx)] == ["flux cassé"]
    store.noter_sante(cx, "flux cassé", True, 5, None)
    assert store.sources_en_panne(cx) == []


REPONSE_API = {"results": [
    {"siren": "111111111", "nom_complet": "THALES ALENIA SPACE FRANCE", "categorie_entreprise": "GE",
     "tranche_effectif_salarie": "52", "activite_principale": "30.30Z", "dirigeants": []},
    {"siren": "552059024", "nom_complet": "THALES", "categorie_entreprise": "GE", "tranche_effectif_salarie": "42",
     "activite_principale": "70.10Z", "finances": {"2024": {"ca": 100}, "2025": {"ca": 200}},
     "dirigeants": [{"prenoms": "Patrice", "nom": "CAINE", "qualite": "Président-directeur général"}]},
    {"siren": "999999999", "nom_complet": "BOULANGERIE DUPONT", "categorie_entreprise": "PME"},
]}


def test_enrichissement_choisit_la_bonne_entreprise_et_cache(tmp_path):
    cx = store.ouvrir(tmp_path / "e.sqlite")
    appels = []
    def faux(nom):
        appels.append(nom)
        return REPONSE_API
    info = enrich.chercher(cx, "Thales", faux)
    assert info["siren"] == "552059024" and info["ca"] == 200 and info["effectif"] == "1 000-1 999"
    assert info["dirigeants"][0]["nom"] == "Patrice CAINE"
    assert enrich.chercher(cx, "THALES", faux)["siren"] == "552059024" and len(appels) == 1  # cache
    assert enrich.chercher(cx, "Inconnue SARL", lambda n: {"results": []}) is None


def test_enrichir_signaux_bonus(tmp_path):
    cx = store.ouvrir(tmp_path / "f.sqlite")
    store.inserer(cx, {"id": "t1", "titre": "Le DAF de Thales quitte le groupe", "lien": "l", "source": "s", "resume": "",
                       "publie_le": None, "secteurs": ["defense"], "niveaux": ["cfo"], "evenement": "depart",
                       "score": 65, "priorite": "B", "mots_cles": [], "personne": None, "entreprise": "Thales"})
    assert enrich.enrichir_signaux(cx, appel=lambda n: REPONSE_API, pause=0, journal=lambda *_: None) == 1
    s = store.obtenir(cx, "t1")
    assert s["siren"] == "552059024" and s["categorie_ent"] == "GE" and s["score"] == 75 and s["priorite"] == "A"


def test_cibles_et_fonds(taxo):
    t = {**taxo, "cibles": {"noms": ["Socotec", "Ardian"], "fonds": ["Ardian"], "bonus": 10}}
    sans = classer("Le directeur général de Socotec quitte le groupe", "", taxo)
    avec = classer("Le directeur général de Socotec quitte le groupe", "", t)
    assert avec.cible and avec.cible_nom == "Socotec" and avec.score == min(100, sans.score + 10)
    f = classer("Un fonds nomme un CEO", "Ardian prend le contrôle", t)
    assert "private_equity" in f.secteurs


def test_synthese_actionnable(taxo, signaux):
    for s in signaux:
        s.update(statut="nouveau", notes="", detecte_le="2026-12-18", relance_le=None,
                 categorie_ent="GE", effectif="5 000-9 999", cible=1, couverture=2, autres_sources="X")
    md = report.synthese_markdown(signaux, taxo, "T", pannes=[{"nom": "Flux X", "echecs_consecutifs": 4, "erreur": "404"}])
    assert "À traiter en premier" in md and "Action :" in md and "compte cible" in md
    assert "Sources en panne" in md and "Flux X" in md


def test_migration_base_v1(tmp_path):
    import sqlite3
    chemin = tmp_path / "v1.sqlite"
    v1 = sqlite3.connect(chemin)
    v1.executescript("CREATE TABLE signaux (id TEXT PRIMARY KEY, titre TEXT NOT NULL, lien TEXT, source TEXT, resume TEXT,"
                     " publie_le TEXT, detecte_le TEXT NOT NULL, secteurs TEXT, niveaux TEXT, evenement TEXT, score INTEGER,"
                     " priorite TEXT, mots_cles TEXT, personne TEXT, entreprise TEXT, statut TEXT NOT NULL DEFAULT 'nouveau',"
                     " relance_le TEXT, notes TEXT DEFAULT '');")
    v1.close()
    cx = store.ouvrir(chemin)
    colonnes = {r[1] for r in cx.execute("PRAGMA table_info(signaux)")}
    assert {"couverture", "siren", "categorie_ent", "cible"} <= colonnes
