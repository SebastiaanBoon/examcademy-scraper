import app


def _rendered(monkeypatch, path):
    out = []
    monkeypatch.setattr(app.st, "markdown", lambda text, **kwargs: out.append(("markdown", text)))
    monkeypatch.setattr(app.st, "caption", lambda text, **kwargs: out.append(("caption", text)))
    app.show_image(path)
    return out


def test_web_link_is_shown_as_image(monkeypatch):
    url = "https://cdn.example.com/img/1.png?a=1&b=2"
    [(kind, text)] = _rendered(monkeypatch, url)
    assert kind == "markdown"
    assert "<img src='https://cdn.example.com/img/1.png?a=1&amp;b=2'" in text


def test_missing_file_still_reports_its_name(monkeypatch):
    assert _rendered(monkeypatch, "data\\brons\\images\\nope.png") == [("caption", "Image not found: nope.png")]
