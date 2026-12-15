from col4a1a2.http import RateLimiter


def test_rate_limiter_spaces_requests_per_host():
    now = [0.0]
    slept = []

    def clock():
        return now[0]

    def sleep(s):
        slept.append(s)
        now[0] += s

    rl = RateLimiter(rates={"a.example": 2.0, "b.example": 1.0}, clock=clock, sleeper=sleep)
    for _ in range(3):
        rl.acquire("a.example")
    assert abs(sum(slept) - 1.0) < 1e-9  # 3 requests at 2/s -> two 0.5 s waits
    slept.clear()
    rl.acquire("b.example")  # different host: no wait
    assert slept == []
    rl.acquire("b.example")
    assert abs(slept[0] - 1.0) < 1e-9
    assert rl.interval("unknown.example") == 1.0


def test_cache_sets_incremental_vacuum_and_a_busy_timeout(tmp_path):
    """DELETE alone never shrinks the file, and enabling incremental vacuum
    requires a VACUUM that is cheap now and painful at gigabytes."""
    from col4a1a2.http import HttpCache

    c = HttpCache(tmp_path / "http.sqlite")
    assert c._db.execute("PRAGMA auto_vacuum").fetchone()[0] == 2  # 2 = INCREMENTAL
    assert c._db.execute("PRAGMA busy_timeout").fetchone()[0] == 30000


def test_peek_answers_from_the_cache_and_never_asks(tmp_path):
    import time

    from col4a1a2.http import HttpCache, PoliteClient, Response

    c = PoliteClient("test", tmp_path / "http.sqlite")
    c._http.send = lambda *a, **k: (_ for _ in ()).throw(AssertionError("asked the network"))
    url = "https://www.ebi.ac.uk/x"
    assert c.peek(url, params={"a": "1"}) is None
    full = str(c._http.build_request("GET", url, params={"a": "1"}).url)
    c.cache.put(HttpCache.key("GET", full, None), Response(full, 200, {}, b"<article/>", False, time.time()))
    assert c.peek(url, params={"a": "1"}).body == b"<article/>" and c.network_requests == 0


def test_a_stored_answer_is_found_as_the_single_request_would_find_it(tmp_path):
    from col4a1a2.http import PoliteClient

    c = PoliteClient("test", tmp_path / "http.sqlite")
    c.store("https://example.org/one", b"<article/>", params={"id": "7"}, source_url="https://example.org/one?id=7,8")
    r = c.peek("https://example.org/one", params={"id": "7"})
    assert r is not None and r.body == b"<article/>" and r.ok
    assert c.peek("https://example.org/one", params={"id": "8"}) is None


def test_a_download_to_a_file_lands_whole_or_not_at_all(tmp_path):
    import httpx
    import pytest

    from col4a1a2.http import PoliteClient, ResponseTooLarge

    c = PoliteClient("test", tmp_path / "http.sqlite")
    c._http = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=b"x" * 5000)))
    dest = tmp_path / "bulk.gz"
    r = c.download("https://example.org/bulk.gz", max_bytes=10_000, dest=dest)
    assert r.ok and r.body == b"" and dest.read_bytes() == b"x" * 5000
    dest.unlink()
    with pytest.raises(ResponseTooLarge):
        c.download("https://example.org/bulk.gz", max_bytes=1000, dest=dest)
    assert not dest.exists(), "a body cut short is never renamed into place"
    assert not (tmp_path / "bulk.gz.part").exists(), "nor left behind"
