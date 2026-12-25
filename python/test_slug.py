from slug import slug


def test_slug():
    assert slug("Hello  Big World") == "hello-big-world"
