from documentary.core.logging import redact


def test_redact_api_key():
    url = "https://api.themoviedb.org/3/tv/1?api_key=abc123&language=zh-CN"
    assert redact(url) == "https://api.themoviedb.org/3/tv/1?api_key=***&language=zh-CN"
    yt = "https://www.googleapis.com/youtube/v3/channels?key=AIzaSecret123&id=UC123"
    assert redact(yt) == "https://www.googleapis.com/youtube/v3/channels?key=***&id=UC123"
    assert redact("monkey=1") == "monkey=1"


def test_redact_jellyfin_tokens():
    hdr = 'Authorization: MediaBrowser Token="jf_secret_token_999"'
    assert "jf_secret_token_999" not in redact(hdr)
    assert "Token=***" in redact(hdr)
    old_hdr = "X-Emby-Token: another_secret_888"
    assert "another_secret_888" not in redact(old_hdr)
