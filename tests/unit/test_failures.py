from src.failures import failure_text


def test_failure_text_keeps_the_exception_text_out():
    text = failure_text(PermissionError(13, "Access is denied", r"Z:\invented\secret.txt"))
    assert text.startswith("PermissionError")
    assert "invented" not in text and "denied" not in text
