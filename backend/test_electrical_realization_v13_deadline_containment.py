from __future__ import annotations

import time

import llm
from electrical_design.evidence_adapter import ExistingEvidenceProvider
from electrical_design.part_resolution import PartResolutionService


def test_azure_chat_completion_uses_action_local_timeout_and_disables_sdk_retries() -> None:
    class Message:
        content = '{}'

    class Choice:
        message = Message()
        finish_reason = 'stop'

    class Usage:
        prompt_tokens = 1
        completion_tokens = 1
        total_tokens = 2

    class Response:
        choices = [Choice()]
        usage = Usage()

    class Completions:
        def __init__(self, owner):
            self.owner = owner

        def create(self, **kwargs):
            self.owner.calls.append(kwargs)
            return Response()

    class Chat:
        def __init__(self, owner):
            self.completions = Completions(owner)

    class Client:
        def __init__(self):
            self.options = []
            self.calls = []
            self.chat = Chat(self)

        def with_options(self, **kwargs):
            self.options.append(kwargs)
            return self

    client = Client()
    llm._azure_chat_completion_request(
        client,
        [{'role': 'user', 'content': 'x'}],
        32,
        True,
        'electrical_part_candidate_discovery',
        0,
        request_timeout_seconds=7.5,
        model_name='gpt-5.6-terra',
    )
    assert client.options[-1] == {'timeout': 7.5, 'max_retries': 0}
    assert len(client.calls) == 1


def test_provider_result_returned_after_cancellation_is_quarantined() -> None:
    state = {'cancelled': False}

    class Provider:
        deadline_monotonic = None
        cancellation_check = staticmethod(lambda: state['cancelled'])

        def propose_product_candidates(self, query, **kwargs):
            state['cancelled'] = True
            return [{'manufacturer': 'Acme', 'mpn': 'ABC123', 'exact_part': 'ABC123'}]

    service = PartResolutionService(provider=Provider())
    values = service._provider_values(
        'propose_product_candidates',
        component={'id': 'esc'},
        constraints={},
        query='4-in-1 ESC',
        operation='propose_product_candidates',
        source={},
    )
    assert values == []
    assert service.provider_failures
    assert service.provider_failures[-1]['error_type'] == 'TimeoutError'


def test_provider_result_returned_after_deadline_is_quarantined() -> None:
    class Provider:
        deadline_monotonic = time.monotonic() - 0.01
        cancellation_check = staticmethod(lambda: False)

        def search_manufacturer_candidates(self, query, **kwargs):
            return [{'manufacturer': 'Acme', 'mpn': 'ABC123', 'exact_part': 'ABC123'}]

    service = PartResolutionService(provider=Provider())
    values = service._provider_values(
        'search_manufacturer_candidates',
        component={'id': 'part'},
        constraints={},
        query='ABC123',
        operation='search_manufacturer_candidates',
        source={},
    )
    assert values == []
    assert service.provider_failures[-1]['error_type'] == 'TimeoutError'


def test_evidence_provider_forwards_runtime_deadline_and_cancellation_to_discovery(monkeypatch) -> None:
    captured = {}

    def fake_propose(query, **kwargs):
        captured.update(kwargs)
        return []

    # evidence_adapter imports schematic_evidence lazily inside the method.
    import sys
    import types

    fake_module = types.SimpleNamespace(propose_product_candidates=fake_propose)
    monkeypatch.setitem(sys.modules, 'schematic_evidence', fake_module)

    deadline = time.monotonic() + 10
    cancel = lambda: False
    provider = ExistingEvidenceProvider(deadline_monotonic=deadline, cancellation_check=cancel)
    provider.propose_product_candidates(
        '4-in-1 ESC',
        component={'id': 'esc'},
        constraints={'max_voltage_v': 16.8},
        source={},
    )
    assert captured['deadline_monotonic'] == deadline
    assert captured['cancellation_check'] is cancel
