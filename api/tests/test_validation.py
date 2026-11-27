"""Input-validation regressions found by the independent API check. Pure logic, no database."""
import asyncio

import pytest
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError

from app.main import validation_error
from app.nlp import kb
from app.nlp.pipeline import role_answer
from app.nlp.rules import FEEDBACK_INTRO_RE, GREETING_RE
from app.schemas import ChatRequest, RatingRequest


@pytest.mark.parametrize("bad", ["a" * 1001, "hello\x00world", "hello \ud800 world"])
def test_chat_message_that_cannot_be_stored_is_rejected(bad):
    with pytest.raises(ValidationError):
        ChatRequest(message=bad)


@pytest.mark.parametrize("bad", ["hello \ud800 world", "x" * 5000])
def test_422_response_never_echoes_the_input(bad):
    # The default FastAPI handler echoes `input`; with a lone surrogate that made the 422 itself
    # un-encodable (a 500), and a huge message came straight back. Rendering must not raise.
    with pytest.raises(ValidationError) as caught:
        ChatRequest(message=bad)
    response = asyncio.run(validation_error(None, RequestValidationError(caught.value.errors())))
    assert response.status_code == 422
    assert len(response.body) < 400 and b'"input"' not in response.body


@pytest.mark.parametrize("ok", ["a" * 1000, "مرحبا 🍽️", "line one\nline two", ""])
def test_chat_message_boundary_and_unicode_are_accepted(ok):
    ChatRequest(message=ok)


@pytest.mark.parametrize("bad", [True, 1.0, 0, 2, "1", "good"])
def test_rating_is_strict(bad):
    with pytest.raises(ValidationError):
        RatingRequest(rating=bad)


@pytest.mark.parametrize("ok", [1, -1, None])
def test_rating_accepts_good_bad_or_clear(ok):
    assert RatingRequest(rating=ok).rating == ok


@pytest.mark.parametrize(
    "text, is_greeting",
    [
        ("hello", True),
        ("Hi there!", True),
        ("good morning", True),
        ("Hello, what's on the menu today?", False),
        ("Hi, can I pay by card?", False),
        ("hey what time do you close", False),
    ],
)
def test_greeting_rule_only_matches_a_bare_greeting(text, is_greeting):
    assert bool(GREETING_RE.search(text.lower().strip())) is is_greeting


@pytest.mark.parametrize(
    "role, tier, cash_only",
    [
        ("student", "discounted", False),
        ("teacher", "staff_price", False),
        ("worker", "staff_price", False),
        ("outsider", "full_price", True),
        ("admin", None, False),
        ("x), staff(teacher", None, False),  # not an atom: never reaches the Prolog engine
    ],
)
def test_prolog_policy_per_role(role, tier, cash_only):
    assert kb.price_tier(role) == tier
    assert kb.cash_only(role) is cash_only


def test_role_answer_rewords_only_what_the_policy_covers():
    discount, pay = "Is there a student discount?", "How can I pay at the cafeteria?"
    assert role_answer(discount, "student", "stored") == "stored"
    assert "Teachers pay the staff price" in role_answer(discount, "teacher", "stored")
    assert "University staff pay the staff price" in role_answer(discount, "worker", "stored")
    assert "Visitors pay the full price" in role_answer(discount, "outsider", "stored")
    assert role_answer(pay, "teacher", "stored") == "stored"
    assert "cash" in role_answer(pay, "outsider", "stored")
    assert role_answer("Is the food halal?", "outsider", "stored") == "stored"


def test_chat_request_ignores_a_client_sent_role():
    # the role comes from the session (app/auth.py); a role in the body must not reach the pipeline
    assert not hasattr(ChatRequest(message="hi", role="student"), "role")


@pytest.mark.parametrize(
    "text, is_intro",
    [
        ("I have some feedback", True),
        ("i want to give feedback", True),
        ("I'd like to make a complaint", True),
        ("feedback", True),
        ("I have some feedback, the soup was cold", False),  # has content: classifier's job
        ("the food was amazing today", False),
    ],
)
def test_feedback_intro_rule_only_matches_the_announcement(text, is_intro):
    assert bool(FEEDBACK_INTRO_RE.search(text.lower().strip())) is is_intro
