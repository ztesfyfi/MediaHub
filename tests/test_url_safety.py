import pytest

from app.services.url_safety import UnsafeSourceUrl, validate_source_url


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/api",
        "http://media.example.org:8080/vod",
        "https://[2606:4700::1111]/api",
    ],
)
def test_accepts_public_http_urls(url: str) -> None:
    result = validate_source_url(url)
    assert result.startswith(("http://", "https://"))


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "http://localhost/admin",
        "http://127.0.0.1:8000/",
        "http://192.168.1.1/",
        "http://10.0.0.2/",
        "http://169.254.169.254/latest/meta-data/",
        "http://printer.local/",
        "http://user:password@example.com/",
        "http://[::1]/",
        "http://100.64.0.1/",
    ],
)
def test_rejects_unsafe_urls(url: str) -> None:
    with pytest.raises(UnsafeSourceUrl):
        validate_source_url(url)
