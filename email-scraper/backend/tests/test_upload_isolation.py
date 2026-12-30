import asyncio
import io
from pathlib import Path

import pandas as pd
from fastapi import UploadFile
from fastapi.exceptions import HTTPException
from fastapi.testclient import TestClient
import main

class FakeScraper:
    def __init__(self, **kwargs):
        pass

    async def scrape_urls(self, urls):
        await asyncio.sleep(0.01)
        return {url: f'{url.split(".")[0]}@sample.invalid' for url in urls}


def test_concurrent_same_name_and_cleanup(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "TEMP_DIR", tmp_path)
    monkeypatch.setattr(main, "EmailScraper", FakeScraper)

    async def run():
        one = UploadFile(io.BytesIO(b"url\nalpha.invalid\n"), filename="same.csv")
        two = UploadFile(io.BytesIO(b"url\nbeta.invalid\n"), filename="same.csv")
        responses = await asyncio.gather(main.upload_file(one), main.upload_file(two))
        try:
            paths = [Path(r.path) for r in responses]
            assert paths[0] != paths[1]
            assert pd.read_excel(paths[0]).loc[0, "Correos"] == "alpha@sample.invalid"
            assert pd.read_excel(paths[1]).loc[0, "Correos"] == "beta@sample.invalid"
            assert len(list(tmp_path.iterdir())) == 2
        finally:
            for r in responses:
                await r.background()
        assert not list(tmp_path.iterdir())

    asyncio.run(run())


def test_http_download_cleans_workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "TEMP_DIR", tmp_path)
    monkeypatch.setattr(main, "EmailScraper", FakeScraper)
    with TestClient(main.app) as client:
        response = client.post("/api/upload", files={"file": ("sample.csv", b"url\nalpha.invalid\n", "text/csv")})
    assert response.status_code == 200
    assert "resultado_sample.xlsx" in response.headers["content-disposition"]
    assert pd.read_excel(io.BytesIO(response.content)).loc[0, "Correos"] == "alpha@sample.invalid"
    assert not list(tmp_path.iterdir())


def test_processing_failure_cleans_workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "TEMP_DIR", tmp_path)

    class BrokenScraper(FakeScraper):
        async def scrape_urls(self, urls):
            raise RuntimeError("fixture error")

    monkeypatch.setattr(main, "EmailScraper", BrokenScraper)
    with TestClient(main.app) as client:
        response = client.post("/api/upload", files={"file": ("sample.csv", b"url\nalpha.invalid\n", "text/csv")})
    assert response.status_code == 500
    assert not list(tmp_path.iterdir())


def test_size_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "TEMP_DIR", tmp_path)
    monkeypatch.setattr(main, "MAX_FILE_SIZE", 4)
    with TestClient(main.app) as client:
        response = client.post("/api/upload", files={"file": ("sample.csv", b"url\nalpha.invalid\n", "text/csv")})
    assert response.status_code == 400
    assert not list(tmp_path.iterdir())
