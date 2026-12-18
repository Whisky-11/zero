import pytest

from zero.confirm import contains_phrase, is_affirmative, normalize


@pytest.mark.parametrize("text", [
    "yes", "Yes.", "Yes, do it.", "yes do it", "Go ahead.", "Proceed", "yeah",
    "Yep, confirm.", "Do it", "Sure, go ahead",
])
def test_yes(text):
    assert is_affirmative(text) is True


@pytest.mark.parametrize("text", [
    "", "   ", "no", "No, don't do it.", "no don't do it", "don’t do it",
    "dont do it", "do not do it", "yesterday", "eyes", "yes but wait",
    "yes, wait", "stop", "cancel that", "never", "not yet", "yes... no",
    "I said yes to the other thing earlier today",          # too long
    "noise", "yes I can't", "proceeding is a bad idea",
])
def test_not_yes(text):
    assert is_affirmative(text) is False


def test_normalize_handles_apostrophes_and_punctuation():
    assert normalize("Don’t, STOP!") == ["dont", "stop"]


def test_exit_phrases_are_whole_word():
    exits = ("stop", "go to sleep", "that's all", "don't interfere")
    assert contains_phrase("Stop.", exits)
    assert contains_phrase("ok that's all", exits)
    assert contains_phrase("Don't interfere", exits)
    assert not contains_phrase("what's the nonstop flight to Cairo", exits)
    assert not contains_phrase("stopwatch for five minutes", exits)
