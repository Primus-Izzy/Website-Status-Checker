"""Upload limits and validation of the web GUI."""

from io import BytesIO

import pandas as pd
import pytest

from website_status_checker.web.config import get_settings

CSV = b"url\nhttps://example.com\n"


@pytest.mark.security
class TestFileUploadSizeLimits:
    def test_upload_limit_configured(self):
        settings = get_settings()
        assert 0 < settings.max_upload_size_mb <= 200
        assert settings.max_upload_size_bytes == settings.max_upload_size_mb * 1024 * 1024

    def test_upload_within_limit_succeeds(self, test_client):
        """Regression: with rate limiting on, every upload failed with 500 (slowapi needed a Response argument)."""
        response = test_client.post("/api/upload/", files={"file": ("test.csv", BytesIO(CSV), "text/csv")})
        assert response.status_code == 200, response.text
        assert response.json()["url_count"] == 1
        assert "x-ratelimit-limit" in {k.lower() for k in response.headers}

    def test_upload_exceeds_limit_rejected(self, test_client):
        large_size = get_settings().max_upload_size_bytes + 1024 * 1024
        response = test_client.post(
            "/api/upload/",
            files={"file": ("large.csv", b"x" * 1024, "text/csv")},
            headers={"Content-Length": str(large_size)},
        )
        assert response.status_code == 413
        assert "too large" in response.json()["detail"].lower()

    def test_oversized_body_without_honest_content_length(self, test_client, monkeypatch):
        settings = get_settings()
        monkeypatch.setattr(settings, "max_upload_size_mb", 1)
        body = b"url\n" + b"https://example.com/" + b"a" * (2 * 1024 * 1024) + b"\n"
        response = test_client.post("/api/upload/", files={"file": ("big.csv", body, "text/csv")})
        assert response.status_code == 413

    def test_invalid_content_length_header(self, test_client):
        response = test_client.post(
            "/api/upload/", files={"file": ("a.csv", CSV, "text/csv")}, headers={"Content-Length": "abc"}
        )
        assert response.status_code == 400

    def test_upload_is_logged(self, test_client, caplog):
        caplog.set_level("INFO")
        test_client.post("/api/upload/", files={"file": ("test.csv", BytesIO(CSV), "text/csv")})
        assert any("upload" in record.getMessage().lower() for record in caplog.records)


@pytest.mark.security
class TestFileUploadValidation:
    def test_invalid_content_type_rejected(self, test_client):
        response = test_client.post(
            "/api/upload/", files={"file": ("malware.exe", BytesIO(b"MZ\x90\x00"), "application/x-msdownload")}
        )
        assert response.status_code == 400
        assert "invalid" in response.json()["detail"].lower()

    def test_invalid_extension_rejected(self, test_client):
        response = test_client.post("/api/upload/", files={"file": ("test.exe", BytesIO(b"url\ntest"), "text/csv")})
        assert response.status_code == 400

    def test_csv_xlsx_and_txt_accepted(self, test_client, temp_dir):
        xlsx = temp_dir / "sites.xlsx"
        pd.DataFrame({"Website": ["https://example.com", "https://example.org"]}).to_excel(xlsx, index=False)
        uploads = [
            ("test.csv", CSV, "text/csv"),
            ("test.txt", b"https://example.com\nhttps://example.org\n", "text/plain"),
            ("sites.xlsx", xlsx.read_bytes(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
        ]
        for name, content, content_type in uploads:
            response = test_client.post("/api/upload/", files={"file": (name, content, content_type)})
            assert response.status_code == 200, (name, response.text)
        assert response.json()["columns"] == ["Website"]
        assert response.json()["suggested_column"] == "Website"

    def test_corrupt_spreadsheet_rejected_with_reason(self, test_client):
        response = test_client.post(
            "/api/upload/", files={"file": ("broken.xlsx", CSV, "application/vnd.ms-excel")}
        )
        assert response.status_code == 400
        assert "could not read" in response.json()["detail"].lower()

    def test_empty_file_rejected(self, test_client):
        response = test_client.post("/api/upload/", files={"file": ("empty.csv", b"url\n", "text/csv")})
        assert response.status_code == 400
        assert "no rows" in response.json()["detail"].lower()


@pytest.mark.security
class TestUploadDosProtection:
    def test_multiple_large_uploads_prevented(self, test_client):
        large_size = get_settings().max_upload_size_bytes + 1024 * 1024
        for _ in range(3):
            response = test_client.post(
                "/api/upload/",
                files={"file": ("large.csv", b"x" * 1024, "text/csv")},
                headers={"Content-Length": str(large_size)},
            )
            assert response.status_code == 413

    def test_row_limit(self, test_client, monkeypatch):
        monkeypatch.setattr(get_settings(), "max_urls_per_job", 3)
        body = b"url\n" + b"".join(b"https://site%d.example.org\n" % i for i in range(4))
        response = test_client.post("/api/upload/", files={"file": ("rows.csv", body, "text/csv")})
        assert response.status_code == 413
        assert "up to 3" in response.json()["detail"]
