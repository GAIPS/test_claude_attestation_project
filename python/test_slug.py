from slug import slug


def test_slug():
    assert slug("Hello  Big World") == "hello-big-world"


def test_slug_removes_punctuation():
    assert slug("Hello, World! (It's \"fine\")") == "hello-world-its-fine"
