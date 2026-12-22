import unittest
from unittest.mock import patch

from main import app


class BuildPlanAgentRouteTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_build_plan_agent_is_grounded_in_selected_canonical_step(self):
        with patch("chatbot_backend.call_llm_text", return_value="Complete c01, then record the fuse continuity result.") as mocked:
            response = self.client.post(
                "/api/build-plan/chat",
                json={
                    "question": "What should I do first?",
                    "selected_step": {
                        "order": 4,
                        "title": "Build protected power harness",
                        "connections_to_make": ["c01"],
                        "test": "Verify fuse continuity before energizing.",
                    },
                    "architecture": {
                        "title": "Indoor rover",
                        "system_model": "legacy malformed value",
                        "components": [{"id": "battery_pack", "label": "Battery"}],
                        "connections": [{"id": "c01", "from": "battery_pack", "to": "main_fuse"}],
                    },
                    "materials": [{"id": "main_fuse", "name": "Main fuse"}],
                    "safety_notes": ["Do not energize before continuity testing."],
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["answer"], "Complete c01, then record the fuse continuity result.")
        kwargs = mocked.call_args.kwargs
        self.assertEqual(kwargs["purpose"], "build_plan_chat")
        self.assertIn("Build protected power harness", kwargs["user_prompt"])
        self.assertIn("c01", kwargs["user_prompt"])
        self.assertIn("Never invent", kwargs["system_prompt"])

    def test_build_plan_agent_requires_a_question(self):
        response = self.client.post("/api/build-plan/chat", json={"question": ""})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["error_code"], "build_plan_question_required")


if __name__ == "__main__":
    unittest.main()
