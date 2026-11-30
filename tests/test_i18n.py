from pathlib import Path

from streamlit.testing.v1 import AppTest

from workspace_app.i18n import tr
from workspace_app.ui import fmt


def test_tr_only_fills_placeholders():
    assert tr("Dataset") == "Dataset"
    assert tr("{0} baris tersimpan", "12") == "12 baris tersimpan"


def test_numbers_use_indonesian_separators():
    assert fmt(102424) == "102.424"


def test_app_is_indonesian_only_without_a_language_selector(tmp_path, monkeypatch):
    monkeypatch.setenv("SCRAPER_WORKSPACE_DATA", str(tmp_path))
    script = Path(__file__).resolve().parents[1] / "workspace_app.py"
    app = AppTest.from_file(str(script), default_timeout=20)
    app.query_params["lang"] = "en"  # an old bookmark keeps working, in Indonesian
    app.run()
    assert not app.exception
    assert app.title[0].value == "Lakukan Scraping"
    assert not [box for box in app.selectbox if box.key == "workspace-language"]
