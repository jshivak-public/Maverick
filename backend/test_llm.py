import importlib
import json
import os
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import llm as llm_module  # noqa: E402


class FakeUsage:
    prompt_tokens = 11
    completion_tokens = 7
    total_tokens = 18


class FakeMessage:
    def __init__(self, content):
        self.content = content


class FakeChoice:
    def __init__(self, content, finish_reason="stop"):
        self.message = FakeMessage(content)
        self.finish_reason = finish_reason


class FakeResponse:
    def __init__(self, content, finish_reason="stop"):
        self.choices = [FakeChoice(content, finish_reason)]
        self.usage = FakeUsage()
        self.status = "completed"


class FakeCompletions:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class FakeResponsesApi:
    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return FakeResponse("text response")


class FakeClient:
    def __init__(self, chat_responses):
        self.chat = type("FakeChat", (), {})()
        self.chat.completions = FakeCompletions(chat_responses)
        self.responses = FakeResponsesApi()


class LlmWrapperTests(unittest.TestCase):
    def setUp(self):
        global llm_module
        self.env_patcher = mock.patch.dict(
            os.environ,
            {
                "LLM_PROVIDER": "azure_openai",
                "AZURE_OPENAI_API_KEY": "test-key",
                "AZURE_OPENAI_BASE_URL": "https://unit-test.openai.azure.com/openai/v1/",
                "AZURE_OPENAI_MODEL": "gpt-4o-mini",
                "LLM_MAX_RETRIES": "0",
                "JSON_MIN_OUTPUT_TOKENS": "0",
                "AZURE_OPENAI_MAX_OUTPUT_TOKENS": "0",
                "MAVERICK_TESTING_UNCAPPED": "false",
                "MAVERICK_TEST_MAX_OUTPUT_TOKENS": "32768",
            },
            clear=False,
        )
        self.env_patcher.start()
        llm_module = importlib.reload(llm_module)

    def tearDown(self):
        global llm_module
        self.env_patcher.stop()
        llm_module = importlib.reload(llm_module)

    def test_parse_json_from_llm_handles_direct_json(self):
        parsed = llm_module.parse_json_from_llm('{"ok": true}')
        self.assertEqual({"ok": True}, parsed)

    def test_parse_json_from_llm_handles_fenced_json(self):
        fence = chr(96) * 3
        parsed = llm_module.parse_json_from_llm(f'{fence}json\n{{"ok": true}}\n{fence}')
        self.assertEqual({"ok": True}, parsed)

    def test_parse_json_from_llm_handles_extra_text_around_json(self):
        parsed = llm_module.parse_json_from_llm('Here is the object: {"ok": true, "nested": {"x": 1}} done')
        self.assertEqual({"ok": True, "nested": {"x": 1}}, parsed)

    def test_parse_json_from_llm_handles_done_thinking_output(self):
        parsed = llm_module.parse_json_from_llm('Thinking...\n...done thinking.\n{"ok": true}')
        self.assertEqual({"ok": True}, parsed)

    def test_parse_json_from_llm_uses_last_valid_object_after_invalid_thinking_json(self):
        parsed = llm_module.parse_json_from_llm('Thinking... fake example {ok: true}\n...done thinking.\n{"ok": true}')
        self.assertEqual({"ok": True}, parsed)

    def test_parse_json_from_llm_identifies_truncated_json(self):
        raw = '{"mode":"architecture","architecture":{"connections":[{"from":"source","to":'
        self.assertFalse(llm_module.raw_response_ended_cleanly(raw))
        self.assertTrue(llm_module.looks_like_truncated_json(raw))
        with self.assertRaises(RuntimeError) as context:
            llm_module.parse_json_from_llm(raw)
        message = str(context.exception)
        self.assertIn("incomplete/truncated", message)
        self.assertIn("LLM", message)

    def test_parse_json_from_llm_fails_clearly_on_malformed_json(self):
        with self.assertRaises(RuntimeError) as context:
            llm_module.parse_json_from_llm('{"ok": true')
        self.assertIn("Invalid JSON response from LLM", str(context.exception))

    def test_missing_azure_config_fails_clearly(self):
        global llm_module
        with mock.patch.dict(
            os.environ,
            {
                "LLM_PROVIDER": "azure_openai",
                "AZURE_OPENAI_API_KEY": "",
                "AZURE_OPENAI_BASE_URL": "https://unit-test.openai.azure.com/openai/v1/",
                "AZURE_OPENAI_MODEL": "gpt-4o-mini",
            },
            clear=False,
        ):
            reloaded = importlib.reload(llm_module)
            with mock.patch.object(reloaded, "OpenAI", object):
                with self.assertRaises(RuntimeError) as context:
                    reloaded.call_llm_json("Return JSON")
        self.assertIn("AZURE_OPENAI_API_KEY", str(context.exception))

    def test_unsupported_provider_fails_without_local_fallback(self):
        global llm_module
        with mock.patch.dict(
            os.environ,
            {
                "LLM_PROVIDER": "local_llm",
                "AZURE_OPENAI_API_KEY": "test-key",
                "AZURE_OPENAI_BASE_URL": "https://unit-test.openai.azure.com/openai/v1/",
                "AZURE_OPENAI_MODEL": "gpt-4o-mini",
            },
            clear=False,
        ):
            reloaded = importlib.reload(llm_module)
            with mock.patch.object(reloaded, "OpenAI", object):
                with self.assertRaises(RuntimeError) as context:
                    reloaded.call_llm_json("Return JSON")
        self.assertIn("only supported production LLM provider", str(context.exception))

    def test_architecture_json_uses_azure_chat_json_mode(self):
        fake_client = FakeClient([FakeResponse('{"ok": true}')])
        with mock.patch.object(llm_module, "_azure_openai_client", return_value=fake_client):
            response = llm_module.call_llm_json("Return JSON", max_tokens=77, purpose="generation")

        self.assertEqual('{"ok": true}', response)
        self.assertEqual(1, len(fake_client.chat.completions.calls))
        self.assertEqual([], fake_client.responses.calls)
        payload = fake_client.chat.completions.calls[0]
        self.assertEqual(llm_module.AZURE_OPENAI_MODEL, payload["model"])
        self.assertEqual({"type": "json_object"}, payload["response_format"])
        self.assertEqual(77, payload["max_tokens"])
        self.assertIn("Return one valid JSON object only", payload["messages"][0]["content"])

    def test_token_limit_errors_are_provider_neutral(self):
        fake_client = FakeClient([FakeResponse('{"ok": true}', finish_reason="length")])
        with mock.patch.object(llm_module, "_azure_openai_client", return_value=fake_client):
            with self.assertRaises(RuntimeError) as context:
                llm_module.call_llm_json("Return JSON", max_tokens=77)
        message = str(context.exception)
        self.assertIn("Invalid JSON response from LLM", message)
        self.assertIn("incomplete/truncated", message)

    def test_completed_response_below_limit_does_not_retry_as_token_limit(self):
        fake_client = FakeClient([FakeResponse('{"ok": true}', finish_reason="completed")])
        with mock.patch.object(llm_module, "_azure_openai_client", return_value=fake_client):
            response = llm_module.call_llm_json("Return JSON", max_tokens=77)

        self.assertEqual('{"ok": true}', response)
        self.assertEqual(1, len(fake_client.chat.completions.calls))

    def test_invalid_json_retries_with_instruction(self):
        fake_client = FakeClient([FakeResponse("not json"), FakeResponse('{"ok": true}')])
        with mock.patch.object(llm_module, "LLM_MAX_RETRIES", 1):
            with mock.patch.object(llm_module, "_azure_openai_client", return_value=fake_client):
                response = llm_module.call_llm_json("Return JSON")

        self.assertEqual('{"ok": true}', response)
        self.assertEqual(2, len(fake_client.chat.completions.calls))
        retry_messages = fake_client.chat.completions.calls[1]["messages"]
        self.assertIn("previous response was invalid", retry_messages[-1]["content"])

    def test_testing_uncapped_mode_promotes_small_requests_and_ignores_app_cap(self):
        with mock.patch.object(llm_module, "MAVERICK_TESTING_UNCAPPED", True):
            with mock.patch.object(llm_module, "MAVERICK_TEST_MAX_OUTPUT_TOKENS", 32768):
                with mock.patch.object(llm_module, "AZURE_OPENAI_MAX_OUTPUT_TOKENS", 2000):
                    resolved = llm_module._resolve_azure_max_output_tokens(
                        300,
                        json_mode=False,
                        purpose="health_test",
                    )
        self.assertEqual(32768, resolved)

    def test_gpt5_text_empty_length_retries_at_testing_budget_without_lowering_reasoning(self):
        fake_client = FakeClient([
            FakeResponse("", finish_reason="length"),
            FakeResponse("Here is the follow-up answer.", finish_reason="stop"),
        ])

        with mock.patch.object(llm_module, "AZURE_OPENAI_MODEL", "gpt-5.6-terra"):
            with mock.patch.object(llm_module, "LLM_MAX_RETRIES", 1):
                with mock.patch.object(llm_module, "MAVERICK_TESTING_UNCAPPED", True):
                    with mock.patch.object(llm_module, "MAVERICK_TEST_MAX_OUTPUT_TOKENS", 32768):
                        with mock.patch.object(llm_module, "AZURE_OPENAI_MAX_OUTPUT_TOKENS", 0):
                            with mock.patch.object(llm_module, "_azure_openai_client", return_value=fake_client):
                                response = llm_module.call_llm_text(
                                    user_prompt="Continue our drone discussion.",
                                    purpose="idea_chat",
                                )

        self.assertEqual("Here is the follow-up answer.", response)
        self.assertEqual(2, len(fake_client.chat.completions.calls))

        first_payload = fake_client.chat.completions.calls[0]
        self.assertEqual(32768, first_payload["max_completion_tokens"])
        self.assertEqual("medium", first_payload["reasoning_effort"])

        retry_payload = fake_client.chat.completions.calls[1]
        self.assertEqual(32768, retry_payload["max_completion_tokens"])
        self.assertEqual("medium", retry_payload["reasoning_effort"])
        retry_text = retry_payload["messages"][-1]["content"]
        self.assertIn("returned no visible answer", retry_text)
        self.assertNotIn("Return one complete valid JSON object", retry_text)


if __name__ == "__main__":
    unittest.main()
