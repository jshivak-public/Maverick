import json
import unittest
from pathlib import Path
from unittest.mock import patch
import sys

from flask import Flask


sys.path.insert(0, str(Path(__file__).resolve().parent))

import chatbot_backend  # noqa: E402
from architecture.design_intent import commit_design_intent_revision, create_design_intent_revision  # noqa: E402
from architecture.service import normalize_selected_status  # noqa: E402
from error_handling import frontend_safe_error, log_backend_exception  # noqa: E402


SECRET_INTERNAL_PATH = r"C:\private\maverick\backend\architecture\service.py"


def _raise_secret_failure():
    raise RuntimeError(f"normalization failed in {SECRET_INTERNAL_PATH}")


class ExplicitKindControlFlowTests(unittest.TestCase):
    def test_sparse_material_does_not_read_explicit_kind_before_assignment(self):
        self.assertEqual(normalize_selected_status(None), "selected")
        self.assertEqual(
            normalize_selected_status("", {"name": "Generic support item"}),
            "selected",
        )

    def test_explicit_external_kind_is_computed_before_status_is_selected(self):
        self.assertEqual(
            normalize_selected_status(
                "selected",
                {"category": "External Interface", "name": "Existing receiver"},
            ),
            "external",
        )
        self.assertEqual(
            normalize_selected_status(
                None,
                {"category": "External Power Source", "name": "Vehicle battery"},
            ),
            "external",
        )

    def test_non_mapping_material_is_handled_as_sparse_input(self):
        self.assertEqual(normalize_selected_status(None, "bad model value"), "selected")


class BackendExceptionBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.register_blueprint(chatbot_backend.chatbot_bp, url_prefix="/api")
        self.client = self.app.test_client()
        self.design_intent_revision = commit_design_intent_revision(
            create_design_intent_revision(
                "backend_crash_error_tests",
                ["message_backend_crash_test"],
                [{
                    "id": "req_backend_crash_test",
                    "statement": "The project must provide a test architecture.",
                    "subject": "functional_capability",
                    "operator": "supports",
                    "value": "test architecture",
                    "unit": "none",
                    "source_message_ids": ["message_backend_crash_test"],
                }],
            )
        )

    def architecture_payload(self):
        revision = self.design_intent_revision
        return {
            "messages": [{"role": "user", "content": "Build a test"}],
            "design_intent_revision_id": revision["revision_id"],
            "design_intent_content_hash": revision["content_hash"],
            "design_intent_schema_version": revision["schema_version"],
            "design_intent_revision": revision,
        }

    def test_logger_includes_origin_and_full_traceback(self):
        try:
            _raise_secret_failure()
        except RuntimeError as error:
            with self.assertLogs("maverick.backend", level="ERROR") as captured:
                log_backend_exception("Test backend operation", error)

        log_text = "\n".join(captured.output)
        self.assertIn("Exception type: RuntimeError", log_text)
        self.assertIn("Source file:", log_text)
        self.assertIn("Function: _raise_secret_failure", log_text)
        self.assertRegex(log_text, r"Line number: \d+")
        self.assertIn("Full stack trace:", log_text)
        self.assertIn("Traceback (most recent call last):", log_text)
        self.assertIn(SECRET_INTERNAL_PATH, log_text)

    def test_safe_payload_never_derives_fields_from_exception(self):
        payload = frontend_safe_error(
            "The backend could not complete the request.",
            "internal_server_error",
        )
        serialized = json.dumps(payload)
        self.assertNotIn(SECRET_INTERNAL_PATH, serialized)
        self.assertEqual(payload["error_code"], "internal_server_error")

    def test_architecture_route_logs_exception_but_returns_safe_failure(self):
        error = RuntimeError(f"normalization failed in {SECRET_INTERNAL_PATH}")
        with patch.object(
            chatbot_backend.architecture_service,
            "ask_llm_for_architecture",
            side_effect=error,
        ):
            with self.assertLogs("maverick.backend", level="ERROR") as captured:
                response = self.client.post(
                    "/api/architecture/chat",
                    json=self.architecture_payload(),
                )

        payload = response.get_json()
        self.assertEqual(response.status_code, 500)
        self.assertNotIn(SECRET_INTERNAL_PATH, json.dumps(payload))
        self.assertNotIn("RuntimeError", json.dumps(payload))
        self.assertEqual(payload["error_code"], "architecture_generation_failed")
        self.assertEqual(payload["design_status"], "generation_error")
        self.assertEqual(payload["failure_type"], "retryable_generation_failure")
        self.assertEqual(payload["structural_blockers"], [])
        self.assertEqual(payload["verification_items"], [])
        self.assertEqual(payload["build_time_tests"], [])
        self.assertEqual(payload["schema_failures"], [])
        self.assertEqual(payload["internally_repairable_issues"], [])
        self.assertEqual(len(payload["retryable_generation_failures"]), 1)
        self.assertFalse(payload["retryable_generation_failures"][0]["blocking"])
        self.assertTrue(payload["blocked"])
        self.assertTrue(payload["architecture"]["blocked"])
        self.assertFalse(payload["architecture"]["buildable"])
        self.assertEqual(payload["architecture"]["blockers"], [])
        self.assertNotIn("internal_generation_error", payload["architecture"])
        self.assertIn(SECRET_INTERNAL_PATH, "\n".join(captured.output))

    def test_stream_error_event_and_progress_history_are_safe(self):
        error = RuntimeError(f"stream failed in {SECRET_INTERNAL_PATH}")
        with patch.object(
            chatbot_backend.architecture_service,
            "ask_llm_for_architecture",
            side_effect=error,
        ):
            with self.assertLogs("maverick.backend", level="ERROR"):
                response = self.client.post(
                    "/api/architecture/chat/stream",
                    json=self.architecture_payload(),
                    buffered=True,
                )

        body = response.get_data(as_text=True)
        events = [json.loads(line) for line in body.splitlines() if line.strip()]
        error_events = [event for event in events if event.get("type") == "error"]
        self.assertEqual(len(error_events), 1)
        self.assertEqual(
            error_events[0]["error_code"],
            "architecture_generation_failed",
        )
        self.assertNotIn(SECRET_INTERNAL_PATH, body)
        self.assertNotIn("RuntimeError", body)


if __name__ == "__main__":
    unittest.main()
