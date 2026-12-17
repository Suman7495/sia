"""Web research: factual questions are answered from pages that were read, with their links."""

from __future__ import annotations

import pytest

from features.rig import article
from sia.tools.web import SearchHit, WebError

pytestmark = pytest.mark.feature("Web research")

DOCS = "https://docs.example.org/cors"
QUESTION = "How do I enable CORS in FastAPI?"


@pytest.fixture(name="web")
def web_fixture(internet):
    internet.search = [
        SearchHit("CORS in FastAPI", DOCS, "Use CORSMiddleware"),
        SearchHit("A blog", "https://blog.example.net/post", "A post"),
    ]
    internet.pages[DOCS] = article(
        "CORS in FastAPI",
        "To enable CORS in FastAPI, add the CORSMiddleware to the application and list the "
        "origins that may call it. This is the documented way to allow cross origin requests.",
        "Pass allow_origins with the list of allowed sites to the middleware.",
    )
    return internet


def shown(sia) -> str:
    return "\n".join(m.text for messages in sia.model.seen_messages for m in messages)


def test_a_factual_question_is_searched_and_the_page_text_reaches_the_model(product, web):
    sia = product()
    sia.ask(QUESTION)
    assert web.queries, "the question was never searched"
    assert "CORSMiddleware" in shown(sia)
    assert DOCS in shown(sia), "the model was not given the source link"


def test_a_link_to_a_page_that_was_read_survives_in_the_reply(product, web):
    sia = product(reply=f"Add the middleware. Source: [docs.example.org]({DOCS})")
    assert DOCS in sia.ask(QUESTION).text


def test_a_made_up_link_never_reaches_the_user(product, web):
    sia = product(
        reply=f"See [docs]({DOCS}) and [the shop](https://invented-shop.example.com/p/123)."
    )
    reply = sia.ask(QUESTION).text
    assert "invented-shop" not in reply
    assert "the shop" in reply, "the words stay, only the unseen link goes"


def test_small_talk_and_arithmetic_do_not_go_to_the_web(product, web):
    sia = product()
    sia.ask("hi")
    sia.ask("what is 5 + 3?")
    assert web.queries == []


def test_when_every_search_fails_the_user_gets_an_answer_not_a_crash(product, internet):
    def broken(_query):
        raise WebError("search is down")

    internet.search = broken
    sia = product()
    reply = sia.ask(QUESTION)
    assert reply.errors == []
    assert "did not work" in shown(sia), "the model was not told the research failed"


def test_what_the_agent_is_doing_is_reported_while_it_searches(product, web):
    reply = product().ask(QUESTION)
    assert reply.status, "the app shows these lines so a slow search does not look like a hang"
