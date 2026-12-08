from screentime.config import Server
from screentime.sender import headers


def test_headers_without_access():
    result = headers(Server(name="s", url="https://x/", token="t"))
    assert result["Authorization"] == "Bearer t"
    assert "CF-Access-Client-Id" not in result


def test_headers_with_access():
    result = headers(Server(name="s", url="https://x/", token="t", access_id="id.access", access_secret="sec"))
    assert result["CF-Access-Client-Id"] == "id.access"
    assert result["CF-Access-Client-Secret"] == "sec"


def test_headers_need_both_access_values():
    result = headers(Server(name="s", url="https://x/", token="t", access_id="id.access"))
    assert "CF-Access-Client-Id" not in result
