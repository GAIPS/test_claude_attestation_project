from slug import slug


def test_slug():
    assert slug("Hello  Big World") == "hello-big-world"


def test_slug_blank_returns_untitled():
    assert slug("") == "untitled"
    assert slug("   \t\n ") == "untitled"
