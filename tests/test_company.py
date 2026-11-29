"""The company profile: what the user writes about their company, known to Sia everywhere."""

import pytest
from fastapi.testclient import TestClient

from helpers import StreamingFakeAgent, personal_memory
from sia.config import ServerSettings, SiaConfig
from sia.prompts import Prompts
from sia.server.app import SiaServer
from sia.server.service import ChatService

PROMPTS = Prompts()
AUTH = {"Authorization": "Bearer t"}


class TestProfile:
    def test_what_is_saved_comes_back_in_order_with_labels(self):
        company = personal_memory().company
        company.save({"website": "https://acme.example", "name": "Acme GmbH"})
        fields = {f["key"]: f for f in company.fields()}
        assert fields["name"]["value"] == "Acme GmbH"
        assert fields["website"]["label"] == "Website"
        assert fields["youtube"]["value"] == ""

    def test_unknown_keys_are_dropped_and_long_text_is_cut(self):
        memory = personal_memory(company_field_chars=10)
        memory.company.save({"nonsense": "x", "description": "a" * 50, "name": "  "})
        assert memory.company.values() == {"description": "a" * 10}

    def test_the_prompt_block_lists_only_what_is_written(self):
        company = personal_memory().company
        assert company.block(PROMPTS) == ""
        company.save({"name": "Acme", "registration": "HRB 123"})
        block = company.block(PROMPTS)
        assert "Company name: Acme" in block and "registration number: HRB 123" in block
        assert "YouTube" not in block

    def test_the_block_stays_within_its_limit(self):
        company = personal_memory(company_inject_chars=60).company
        company.save({"name": "Acme", "description": "word " * 100})
        assert "Acme" in company.block(PROMPTS) and "word word" not in company.block(PROMPTS)

    def test_saving_again_replaces_everything(self):
        company = personal_memory().company
        company.save({"name": "Acme", "website": "a.example"})
        company.save({"name": "Acme"})
        assert company.values() == {"name": "Acme"}


class TestEverywhereItIsUsed:
    def test_memory_middleware_tells_the_model_before_the_facts(self):
        from sia.agent.personal import MemoryMiddleware

        memory = personal_memory()
        memory.facts.add("The user likes tea.")
        memory.company.save({"name": "Acme"})
        middleware = MemoryMiddleware(memory.facts, memory.settings, PROMPTS, None, memory.company)
        block = middleware.block()
        assert block.index("Acme") < block.index("likes tea")


@pytest.fixture(name="agents")
def agents_fixture():
    return StreamingFakeAgent.isolated()


class TestEndpoints:
    def server(self, agents, memory):
        service = ChatService(SiaConfig(), agent_factory=agents, personal=memory)
        service.start()
        client = TestClient(
            SiaServer(service, "t", ServerSettings(port=8927)).app, base_url="http://127.0.0.1:8927"
        )
        return client

    def test_save_and_read(self, agents):
        client = self.server(agents, personal_memory())
        put = client.put("/v1/company", json={"name": "Acme", "bogus": "x"}, headers=AUTH)
        assert put.status_code == 200
        fields = {
            f["key"]: f["value"] for f in client.get("/v1/company", headers=AUTH).json()["fields"]
        }
        assert fields["name"] == "Acme" and "bogus" not in fields

    def test_needs_the_token(self, agents):
        assert self.server(agents, personal_memory()).get("/v1/company").status_code in (401, 403)

    def test_memory_off_is_reported_not_crashed(self, agents):
        client = self.server(agents, None)
        assert client.get("/v1/company", headers=AUTH).json() == {"enabled": False, "fields": []}
        assert client.put("/v1/company", json={"name": "x"}, headers=AUTH).status_code == 409
