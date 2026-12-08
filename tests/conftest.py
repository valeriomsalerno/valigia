"""
tests/conftest.py
=================
Impostazioni comuni a tutta la suite.

La ricerca automatica dell'immagine di copertina (app/utils.py::
fetch_trip_cover_image) interroga Wikipedia: senza questo, OGNI test che
crea un viaggio faceva una vera richiesta di rete — suite lenta, e
fallimenti casuali senza connessione. Qui le due funzioni che parlano
con Wikipedia vengono sostituite, per tutti i test, da versioni che non
escono mai dalla macchina. Un test che vuole verificare proprio quella
logica può sostituirle a sua volta con `monkeypatch`.
"""

import pytest


@pytest.fixture(autouse=True)
def _niente_rete_verso_wikipedia(monkeypatch):
    import app.utils as utils

    monkeypatch.setattr(utils, "_wiki_search_title", lambda query, lang: None)
    monkeypatch.setattr(utils, "_wiki_page_image", lambda title, lang: None)
    # Stesso discorso per il Calendario: luoghi e previsioni arrivano da
    # Open-Meteo. I test che li verificano li sostituiscono già con
    # `unittest.mock.patch`, che ha la precedenza su questo.
    monkeypatch.setattr(utils, "geocode_place", lambda query: [])
    monkeypatch.setattr(utils, "fetch_weather_forecast", lambda latitude, longitude, target_date: None)
