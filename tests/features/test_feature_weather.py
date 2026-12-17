"""Weather: current weather for a named place or the user's location."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.feature("Weather")


def everything_the_model_was_shown(product) -> str:
    return "\n".join(m.text for messages in product.model.seen_messages for m in messages)


def test_a_named_place_is_answered_from_the_forecast_not_from_a_web_search(product, internet):
    sia = product()
    reply = sia.ask("what's the weather like in Darmstadt?")
    shown = everything_the_model_was_shown(sia)
    assert reply.errors == []
    assert "4°C" in shown and "Darmstadt" in shown, "the model never saw the forecast"
    assert internet.queries == [], "weather must not go through a search engine"


def test_no_place_named_uses_the_users_location_when_the_app_sent_it(product):
    sia = product()
    sia.ask("how is the weather today?", place="Berlin, Germany")
    assert "Berlin" in everything_the_model_was_shown(sia)


def test_no_place_at_all_asks_which_city_instead_of_searching(product, internet):
    sia = product()
    sia.ask("what is the weather?")
    assert internet.queries == []
    assert "which city" in sia.model.system_text().lower() or "which city" in (
        everything_the_model_was_shown(sia).lower()
    )


def test_a_remembered_city_is_used_when_no_place_is_named(product):
    sia = product()
    sia.ask("I live in Berlin")
    sia.ask("and what's the weather today?")
    assert "Berlin" in sia.model.last_user_text() or "Berlin" in everything_the_model_was_shown(sia)
