import json
import unittest
from unittest.mock import patch

from main import app
from architecture.design_intent import commit_design_intent_revision, create_design_intent_revision
from chatbot_backend import (
    DESIGN_INTENT_EXPLANATION_SYSTEM_PROMPT,
    IDEA_CHAT_SYSTEM_PROMPT,
    _ensure_idea_chat_readiness_footer,
)


class IdeaChatRouteTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        self.revision = commit_design_intent_revision(create_design_intent_revision(
            "idea_chat_route_tests",
            ["message_route_test"],
            [{
                "id": "req_route_drone",
                "statement": "The project must be a stabilized quadcopter with a 500 USD cost limit.",
                "subject": "functional_capability",
                "operator": "supports",
                "value": "stabilized quadcopter",
                "unit": "none",
                "source_message_ids": ["message_route_test"],
            }],
        ))

    def revision_reference(self):
        return {
            "design_intent_revision_id": self.revision["revision_id"],
            "design_intent_content_hash": self.revision["content_hash"],
            "design_intent_schema_version": self.revision["schema_version"],
            "design_intent_revision": self.revision,
        }

    def test_idea_chat_uses_one_text_call_and_returns_no_architecture(self):
        with patch("chatbot_backend.call_llm_text", return_value="A small stabilized quadcopter is a sensible baseline.") as mocked:
            response = self.client.post(
                "/api/idea/chat/stream",
                json={
                    **self.revision_reference(),
                    "request_id": "idea_test",
                    "messages": [{"role": "user", "content": "I want to build a drone"}],
                },
            )

        self.assertEqual(response.status_code, 200)
        packets = [json.loads(line) for line in response.data.decode().splitlines() if line.strip()]
        final = next(packet for packet in packets if packet.get("type") == "final")
        self.assertEqual(final["data"]["mode"], "idea_chat")
        self.assertNotIn("architecture", final["data"])
        self.assertEqual(mocked.call_count, 1)
        kwargs = mocked.call_args.kwargs
        self.assertEqual(kwargs["purpose"], "idea_chat")
        self.assertNotIn("max_tokens", kwargs)
        self.assertNotIn("reasoning_effort", kwargs)
        self.assertIn("I want to build a drone", kwargs["user_prompt"])
        self.assertIn(self.revision["revision_id"], kwargs["user_prompt"])
        self.assertIn("not design authority", kwargs["user_prompt"])
        self.assertEqual(kwargs["system_prompt"], DESIGN_INTENT_EXPLANATION_SYSTEM_PROMPT)

    def test_idea_chat_rejects_missing_user_message(self):
        response = self.client.post("/api/idea/chat/stream", json={"messages": []})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error_code"], "idea_messages_required")

    def test_idea_architecture_brief_uses_handoff_model_instead_of_dumping_transcript(self):
        generated = (
            "Design a complete 5-inch analog FPV freestyle quadcopter system for fun outdoor flying "
            "with a hard $500 all-in budget. Prefer a prebuilt BNF aircraft and choose mutually compatible "
            "radio, goggles, batteries, charger, and essential spares."
        )
        with patch("chatbot_backend.call_llm_text", return_value=f"Architecture prompt:\n{generated}") as mocked:
            response = self.client.post(
                "/api/idea/architecture-brief",
                json={
                    **self.revision_reference(),
                    "request_id": "handoff_test",
                    "messages": [
                        {"role": "user", "content": "I have $250"},
                        {"role": "assistant", "content": "A used analog bundle is realistic."},
                        {"role": "user", "content": "I have $500 now. Use a prebuilt BNF 5-inch quad."},
                    ],
                },
            )

        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["mode"], "idea_architecture_handoff")
        self.assertIn(self.revision["revision_id"], data["prompt"])
        self.assertIn("exact committed DesignIntentRevision", data["prompt"])
        self.assertEqual(data["design_intent_content_hash"], self.revision["content_hash"])
        self.assertEqual(mocked.call_count, 0)


    def test_idea_architecture_brief_recompresses_overlong_model_output(self):
        long_prompt = " ".join(["detail"] * 300)
        compact_prompt = "Design the confirmed $500 analog FPV system using compatible components and explicit assumptions."
        with patch(
            "chatbot_backend.call_llm_text",
            side_effect=[long_prompt, compact_prompt],
        ) as mocked:
            response = self.client.post(
                "/api/idea/architecture-brief",
                json={
                    **self.revision_reference(),
                    "messages": [{"role": "user", "content": "Build the $500 FPV setup we selected."}],
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn(self.revision["revision_id"], response.get_json()["prompt"])
        self.assertEqual(mocked.call_count, 0)

    def test_idea_architecture_brief_rejects_missing_user_message(self):
        response = self.client.post("/api/idea/architecture-brief", json={"messages": []})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error_code"], "idea_messages_required")

    def test_legacy_footer_never_promotes_uncommitted_assumptions(self):
        reply = _ensure_idea_chat_readiness_footer("A four-wheel rover is a sensible baseline.")
        self.assertIn("### Design intent not yet committed", reply)
        self.assertIn("persisted in a committed DesignIntentRevision", reply)
        self.assertNotIn("will be recorded", reply)

    def test_legacy_footer_collects_questions_without_selecting_defaults(self):
        reply = _ensure_idea_chat_readiness_footer("The design is feasible.\nWhat is the maximum ramp angle?")
        self.assertTrue(reply.rfind("### Questions before architecture") > reply.find("What is the maximum ramp angle?"))
        self.assertIn("No default answer is authoritative", reply)
        self.assertNotIn("record it in Requirements", reply)

    def test_legacy_idea_prompt_requires_committed_authority(self):
        lowered = IDEA_CHAT_SYSTEM_PROMPT.lower()
        self.assertIn("questions before architecture", lowered)
        self.assertIn("committed designintentrevision", lowered)
        self.assertIn("never promise", lowered)


if __name__ == "__main__":
    unittest.main()
