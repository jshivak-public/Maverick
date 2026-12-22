from __future__ import annotations

from llm import parse_json_from_llm


def test_parse_json_from_llm_accepts_safe_python_literal_object():
    parsed = parse_json_from_llm("{'project_name': 'flight-controller', 'files': {'src/main.c': 'int main(void) { return 0; }'}, 'ok': True, 'optional': None}")
    assert parsed["project_name"] == "flight-controller"
    assert parsed["ok"] is True
    assert parsed["optional"] is None


def test_parse_json_from_llm_does_not_execute_non_literal_input():
    try:
        parse_json_from_llm("__import__('os').system('echo unsafe')")
    except RuntimeError:
        pass
    else:
        raise AssertionError("Non-literal code-like output must not be accepted")
