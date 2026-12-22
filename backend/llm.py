import ast
import json
import os
import re
import time
from urllib.parse import urlparse

try:
    from openai import OpenAI
except ImportError:
    OpenAI = None

try:
    from azure.identity import DefaultAzureCredential, get_bearer_token_provider
except ImportError:
    DefaultAzureCredential = None
    get_bearer_token_provider = None


AZURE_PROVIDER_NAMES = {"azure", "azure_openai"}
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "azure_openai").strip().lower() or "azure_openai"
AZURE_OPENAI_API_KEY = os.getenv("AZURE_OPENAI_API_KEY")
AZURE_OPENAI_USE_MANAGED_IDENTITY = str(os.getenv("AZURE_OPENAI_USE_MANAGED_IDENTITY", "")).strip().lower() in {"1", "true", "yes", "on"}
AZURE_OPENAI_TOKEN_SCOPE = os.getenv("AZURE_OPENAI_TOKEN_SCOPE", "https://ai.azure.com/.default").strip()
AZURE_OPENAI_BASE_URL = os.getenv("AZURE_OPENAI_BASE_URL", "").strip()
AZURE_OPENAI_MODEL = os.getenv("AZURE_OPENAI_MODEL", "").strip()
AZURE_OPENAI_SCHEMATIC_MODEL = os.getenv(
    "AZURE_OPENAI_SCHEMATIC_MODEL",
    AZURE_OPENAI_MODEL,
).strip()
AZURE_OPENAI_VIRTUAL_PROTOTYPE_MODEL = os.getenv(
    "AZURE_OPENAI_VIRTUAL_PROTOTYPE_MODEL",
    AZURE_OPENAI_MODEL,
).strip()
AZURE_OPENAI_AUDITOR_MODEL = os.getenv(
    "AZURE_OPENAI_AUDITOR_MODEL",
    AZURE_OPENAI_VIRTUAL_PROTOTYPE_MODEL or AZURE_OPENAI_MODEL,
).strip()
_AZURE_OPENAI_CLIENT = None




def _model_for_purpose(purpose=None):
    """Resolve the Azure deployment for a specific Maverick workflow.

    Schematic generation, Virtual Prototype generation, review, and focused
    repair use their dedicated deployments when configured. Other workflows
    keep using the default AZURE_OPENAI_MODEL deployment.
    """
    normalized = str(purpose or "").strip().lower()
    if any(token in normalized for token in ("auditor", "repair", "review", "quality_retry")):
        return AZURE_OPENAI_AUDITOR_MODEL or AZURE_OPENAI_VIRTUAL_PROTOTYPE_MODEL or AZURE_OPENAI_MODEL
    if normalized.startswith("virtual_prototype"):
        return AZURE_OPENAI_VIRTUAL_PROTOTYPE_MODEL or AZURE_OPENAI_MODEL
    if normalized.startswith("schematic"):
        return AZURE_OPENAI_SCHEMATIC_MODEL or AZURE_OPENAI_MODEL
    return AZURE_OPENAI_MODEL

def _env_int(name, default):
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _env_float(name, default):
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _env_bool(name, default=False):
    value = os.getenv(name)
    if value is None:
        return bool(default)
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


ARCHITECTURE_MAX_OUTPUT_TOKENS = _env_int("ARCHITECTURE_MAX_OUTPUT_TOKENS", 12000)
LLM_MAX_OUTPUT_TOKENS = _env_int("LLM_MAX_OUTPUT_TOKENS", 4096)
AZURE_OPENAI_MAX_OUTPUT_TOKENS = _env_int("AZURE_OPENAI_MAX_OUTPUT_TOKENS", 0)
AZURE_OPENAI_VIRTUAL_PROTOTYPE_MAX_OUTPUT_TOKENS = max(
    0,
    _env_int("AZURE_OPENAI_VIRTUAL_PROTOTYPE_MAX_OUTPUT_TOKENS", 30000),
)
JSON_MIN_OUTPUT_TOKENS = _env_int("JSON_MIN_OUTPUT_TOKENS", 4096)
# Local development switch: ignore feature-level output budgets and give every
# model call a large shared allowance. The provider/model still has a hard
# context/output ceiling, so this is "effectively uncapped" rather than truly
# infinite. Keep this disabled in production to avoid unexpectedly large bills.
MAVERICK_TESTING_UNCAPPED = _env_bool("MAVERICK_TESTING_UNCAPPED", False)
MAVERICK_TEST_MAX_OUTPUT_TOKENS = max(
    25000,
    _env_int("MAVERICK_TEST_MAX_OUTPUT_TOKENS", 32768),
)
LLM_MAX_RETRIES = max(0, _env_int("LLM_MAX_RETRIES", 2))
LLM_TEMPERATURE = _env_float("LLM_TEMPERATURE", 0.0)
MAVERICK_LOG_LLM_CONTENT = _env_bool("MAVERICK_LOG_LLM_CONTENT", False)
MAVERICK_DEMO_MAX_OUTPUT_TOKENS = max(0, _env_int("MAVERICK_DEMO_MAX_OUTPUT_TOKENS", 0))
AZURE_OPENAI_REASONING_EFFORT = os.getenv(
    "AZURE_OPENAI_REASONING_EFFORT",
    "medium",
).strip().lower()

VALID_AZURE_REASONING_EFFORTS = {
    "none",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
}
JSON_RETRY_INSTRUCTION = "Your previous response was invalid. Return one complete valid JSON object only."
TEXT_RETRY_INSTRUCTION = (
    "Your previous attempt returned no visible answer. Respond to the latest user message directly, "
    "concisely, and with complete user-visible text."
)
TRUNCATED_JSON_MESSAGE = "LLM output incomplete/truncated before valid architecture JSON finished."


def _estimate_text_tokens(value):
    text = str(value or "")
    return max(1, int(len(text) / 4)) if text else 0


def _estimate_message_tokens(messages):
    return sum(_estimate_text_tokens(message.get("content", "")) + 4 for message in (messages or []))


def _cap_requested_tokens(value, cap, provider_label):
    try:
        resolved = int(value)
    except (TypeError, ValueError):
        resolved = 0
    try:
        cap_value = int(cap or 0)
    except (TypeError, ValueError):
        cap_value = 0
    if cap_value > 0 and resolved > cap_value:
        print(f"LLM token budget capped for {provider_label}: requested {resolved}, cap {cap_value}")
        return cap_value
    return resolved


def _finish_reason_indicates_token_limit(reason):
    text = str(reason or "").lower()
    return any(term in text for term in ["length", "max_tokens", "max_output", "token", "incomplete"])


def _strip_code_fences(text):
    cleaned = str(text or "").strip()
    fence = chr(96) * 3
    if cleaned.startswith(fence):
        cleaned = re.sub(r"^" + fence + r"(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*" + fence + r"\s*$", "", cleaned)
    return cleaned.strip()


def _trim_after_thinking_markers(text):
    text = str(text or "")
    lowered = text.lower()
    markers = ["...done thinking.", "done thinking.", "</think>"]
    marker_end = -1
    for marker in markers:
        index = lowered.rfind(marker)
        if index >= 0:
            marker_end = max(marker_end, index + len(marker))
    if marker_end >= 0:
        return text[marker_end:].strip()
    return text


def _balanced_json_candidate_from(text, start):
    depth = 0
    in_string = False
    escape = False

    for index in range(start, len(text)):
        current = text[index]

        if in_string:
            if escape:
                escape = False
            elif ord(current) == 92:
                escape = True
            elif current == '"':
                in_string = False
            continue

        if current == '"':
            in_string = True
        elif current == "{":
            depth += 1
        elif current == "}":
            depth -= 1
            if depth == 0:
                return index + 1

    return None


def _json_object_candidates(text):
    text = str(text or "")
    candidates = []
    for start, char in enumerate(text):
        if char != "{":
            continue
        end = _balanced_json_candidate_from(text, start)
        if end is not None:
            candidates.append((start, end, text[start:end]))

    outer_candidates = []
    for start, end, candidate in candidates:
        is_nested = any(other_start < start and end < other_end for other_start, other_end, _ in candidates)
        if not is_nested:
            outer_candidates.append((start, end, candidate))

    return outer_candidates


def _brace_state(text):
    depth = 0
    in_string = False
    escape = False
    saw_open = False

    for current in str(text or ""):
        if in_string:
            if escape:
                escape = False
            elif ord(current) == 92:
                escape = True
            elif current == '"':
                in_string = False
            continue

        if current == '"':
            in_string = True
        elif current == "{":
            saw_open = True
            depth += 1
        elif current == "}":
            depth -= 1

    return saw_open, depth, in_string


def _json_candidate_text(text):
    return _strip_code_fences(_trim_after_thinking_markers(text)).rstrip()


def raw_response_ended_cleanly(text):
    candidate_text = _json_candidate_text(text)
    if not candidate_text or candidate_text[-1] not in "}]":
        return False
    return any(end == len(candidate_text) for _, end, _ in _json_object_candidates(candidate_text))


def looks_like_truncated_json(text):
    candidate_text = _json_candidate_text(text)
    if not candidate_text or raw_response_ended_cleanly(candidate_text):
        return False

    saw_open, depth, in_string = _brace_state(candidate_text)
    if in_string or depth > 0:
        return True
    if saw_open and candidate_text[-1] in "{[,:\"":
        return True
    return bool(re.search(r'"[^"\\]*(?:\\.[^"\\]*)*"\s*:\s*$', candidate_text))


def _debug_json_failure(message, raw_text, extracted=""):
    raw_text = str(raw_text or "")
    extracted = str(extracted or "")
    print("\nJSON PARSE FAILED:")
    print(message)
    print("\nRAW RESPONSE FIRST 3000 CHARS:")
    print(raw_text[:3000])
    if len(raw_text) > 3000:
        print("\nRAW RESPONSE LAST 1000 CHARS:")
        print(raw_text[-1000:])
    if extracted and extracted != raw_text:
        print("\nEXTRACTED JSON CANDIDATE FIRST 3000 CHARS:")
        print(extracted[:3000])
    print()


def _ensure_dict(parsed, raw_text, json_text):
    if isinstance(parsed, dict):
        return parsed
    _debug_json_failure(f"Parsed JSON was {type(parsed).__name__}, expected object/dict.", raw_text, json_text)
    raise RuntimeError("Invalid JSON response from LLM: expected a JSON object")


def parse_json_from_llm(text, require_dict=True):
    """Parse the final JSON object from an LLM response and fail with useful debug output."""
    raw_text = "" if text is None else str(text)
    candidate_text = _json_candidate_text(raw_text)

    try:
        parsed = json.loads(candidate_text)
        return _ensure_dict(parsed, raw_text, candidate_text) if require_dict else parsed
    except json.JSONDecodeError as direct_error:
        last_error = direct_error

    candidates = _json_object_candidates(candidate_text)
    for _, _, json_text in reversed(candidates):
        try:
            parsed = json.loads(json_text)
            return _ensure_dict(parsed, raw_text, json_text) if require_dict else parsed
        except json.JSONDecodeError as error:
            last_error = error

    # Some JSON-mode deployments occasionally return a Python-literal-shaped
    # object (single-quoted keys/strings, True/False/None) even though the
    # response format requested strict JSON.  ast.literal_eval is bounded to
    # Python literals and cannot execute code, so it is a safe final salvage
    # step before declaring the model response unusable.  The value is still
    # required to be a mapping for Maverick's typed artifact contracts.
    literal_candidates = [candidate_text, *[item[2] for item in reversed(candidates)]]
    seen_literals = set()
    for literal_text in literal_candidates:
        literal_text = str(literal_text or '').strip()
        if not literal_text or literal_text in seen_literals:
            continue
        seen_literals.add(literal_text)
        try:
            parsed = ast.literal_eval(literal_text)
        except (SyntaxError, ValueError, TypeError, MemoryError, RecursionError):
            continue
        if isinstance(parsed, (dict, list)):
            return _ensure_dict(parsed, raw_text, literal_text) if require_dict else parsed

    if looks_like_truncated_json(raw_text):
        _debug_json_failure(TRUNCATED_JSON_MESSAGE, raw_text, candidates[-1][2] if candidates else "")
        raise RuntimeError(f"Invalid JSON response from LLM: {TRUNCATED_JSON_MESSAGE}")

    message = "No valid complete JSON object was found in the model response."
    if candidates and last_error:
        message = str(last_error)
    _debug_json_failure(message, raw_text, candidates[-1][2] if candidates else "")
    raise RuntimeError("Invalid JSON response from LLM: no valid JSON object found")


def _llm_messages(prompt=None, system_prompt=None, user_prompt=None):
    if prompt is not None:
        return [{"role": "user", "content": str(prompt)}]

    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": str(system_prompt)})

    if user_prompt is not None or not messages:
        messages.append({"role": "user", "content": str(user_prompt or "")})

    return messages


def _append_retry_instruction(messages, error_message=None):
    retried = [dict(message) for message in messages]
    instruction = JSON_RETRY_INSTRUCTION
    if error_message:
        instruction = f"{instruction}\nValidation error: {error_message}"
    for message in reversed(retried):
        if message.get("role") == "user":
            message["content"] = f"{message.get('content', '')}\n\n{instruction}"
            return retried
    retried.append({"role": "user", "content": instruction})
    return retried


def _append_text_retry_instruction(messages, error_message=None):
    retried = [dict(message) for message in messages]
    instruction = TEXT_RETRY_INSTRUCTION
    if error_message:
        instruction = f"{instruction}\nRetry reason: {error_message}"
    for message in reversed(retried):
        if message.get("role") == "user":
            message["content"] = f"{message.get('content', '')}\n\n{instruction}"
            return retried
    retried.append({"role": "user", "content": instruction})
    return retried


def _call_label(json_mode, purpose):
    mode = "json" if json_mode else "text"
    if purpose:
        return f"{mode} {purpose} call"
    return f"{mode} call"


def _is_azure_provider():
    return LLM_PROVIDER in AZURE_PROVIDER_NAMES


def _normalized_base_url():
    return str(AZURE_OPENAI_BASE_URL or "").strip().rstrip("/") + "/" if str(AZURE_OPENAI_BASE_URL or "").strip() else ""


def _azure_base_url_error():
    base_url = str(AZURE_OPENAI_BASE_URL or "").strip()
    if not base_url:
        return "AZURE_OPENAI_BASE_URL is missing."
    parsed = urlparse(base_url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host:
        return "AZURE_OPENAI_BASE_URL must be a full https:// Azure OpenAI endpoint."
    if not host.endswith("openai.azure.com"):
        return "AZURE_OPENAI_BASE_URL must use an Azure OpenAI host ending in openai.azure.com."
    return ""


def azure_openai_configured():
    auth_configured = bool(str(AZURE_OPENAI_API_KEY or "").strip()) or AZURE_OPENAI_USE_MANAGED_IDENTITY
    return (
        _is_azure_provider()
        and auth_configured
        and bool(str(AZURE_OPENAI_MODEL or "").strip())
        and not _azure_base_url_error()
    )


def _validate_azure_openai_config():
    if not _is_azure_provider():
        raise RuntimeError(
            "Azure OpenAI is the only supported production LLM provider. "
            "Set LLM_PROVIDER=azure_openai or remove LLM_PROVIDER."
        )
    if OpenAI is None:
        raise RuntimeError("Azure OpenAI requires the openai package. Run: pip install -r backend/requirements.txt")
    if AZURE_OPENAI_USE_MANAGED_IDENTITY:
        if DefaultAzureCredential is None or get_bearer_token_provider is None:
            raise RuntimeError("Azure managed identity requires azure-identity.")
    elif not str(AZURE_OPENAI_API_KEY or "").strip():
        raise RuntimeError("Set AZURE_OPENAI_API_KEY or enable AZURE_OPENAI_USE_MANAGED_IDENTITY.")
    base_url_error = _azure_base_url_error()
    if base_url_error:
        raise RuntimeError(f"Azure OpenAI is not configured: {base_url_error}")
    if not str(AZURE_OPENAI_MODEL or "").strip():
        raise RuntimeError("Azure OpenAI is not configured: AZURE_OPENAI_MODEL is missing.")


def _azure_openai_client():
    global _AZURE_OPENAI_CLIENT
    _validate_azure_openai_config()
    if _AZURE_OPENAI_CLIENT is None:
        credential = AZURE_OPENAI_API_KEY
        if AZURE_OPENAI_USE_MANAGED_IDENTITY:
            credential = get_bearer_token_provider(DefaultAzureCredential(), AZURE_OPENAI_TOKEN_SCOPE)
        _AZURE_OPENAI_CLIENT = OpenAI(api_key=credential, base_url=_normalized_base_url())
    return _AZURE_OPENAI_CLIENT


def _json_messages(messages):
    instruction = (
        "Return one valid JSON object only. No markdown. No comments. No prose. "
        "For architecture responses, include top-level keys: mode, message, questions, architecture. "
        "architecture must include: materials, components, connections, workflow_steps, validation_requirements. "
        "workflow_steps must be objects, not strings."
    )
    copied = [dict(message) for message in messages]
    for message in copied:
        if message.get("role") == "system":
            content = str(message.get("content", ""))
            if "Return one valid JSON object only" not in content:
                message["content"] = f"{content}\n\n{instruction}".strip()
            return copied
    return [{"role": "system", "content": instruction}] + copied


def _is_gpt5_model(model_name):
    return str(model_name or "").strip().lower().startswith("gpt-5")


def _completion_token_limit_arg(model_name):
    normalized = str(model_name or "").strip().lower()
    if _is_gpt5_model(model_name) or normalized.startswith("o"):
        return "max_completion_tokens"
    return "max_tokens"


def _azure_purpose_is_architecture_json(purpose):
    normalized = str(purpose or "").strip().lower()
    return (
        normalized in {
            "planning",
            "architecture_planning",
            "generation",
            "architecture_generation",
            "generation_retry",
            "schema_retry",
            "retry",
            "repair",
            "architecture_repair",
            "architecture",
        }
        or "architecture" in normalized
        or "planning" in normalized
        or "generation" in normalized
        or "repair" in normalized
    )


def _min_json_tokens_for_purpose(purpose):
    normalized = str(purpose or "").strip().lower()

    if "chat_requirement_extraction" in normalized:
        return 5000

    if "generation" in normalized:
        return 16000

    if "repair" in normalized or "retry" in normalized or "schema_retry" in normalized:
        return 8000

    if "planning" in normalized:
        return 6000

    if "architecture" in normalized:
        return 8000

    return JSON_MIN_OUTPUT_TOKENS

def _effective_azure_output_cap(purpose=None):
    normalized = str(purpose or "").strip().lower()
    if normalized.startswith("virtual_prototype") and AZURE_OPENAI_VIRTUAL_PROTOTYPE_MAX_OUTPUT_TOKENS > 0:
        # The Virtual Prototype pipeline has its own explicit cost/latency controls and must not
        # inherit the older global demo cap that truncated complete physical assemblies.
        return AZURE_OPENAI_VIRTUAL_PROTOTYPE_MAX_OUTPUT_TOKENS
    caps = [
        int(value)
        for value in (AZURE_OPENAI_MAX_OUTPUT_TOKENS, MAVERICK_DEMO_MAX_OUTPUT_TOKENS)
        if isinstance(value, int) and value > 0
    ]
    return min(caps) if caps else 0


def _resolve_azure_max_output_tokens(max_tokens, json_mode, purpose):
    if max_tokens is None:
        requested = ARCHITECTURE_MAX_OUTPUT_TOKENS if _azure_purpose_is_architecture_json(purpose) else LLM_MAX_OUTPUT_TOKENS
    else:
        requested = max_tokens

    try:
        resolved = int(requested)
    except (TypeError, ValueError):
        resolved = ARCHITECTURE_MAX_OUTPUT_TOKENS if _azure_purpose_is_architecture_json(purpose) else LLM_MAX_OUTPUT_TOKENS

    if json_mode:
        if _is_gpt5_model(AZURE_OPENAI_MODEL) or str(AZURE_OPENAI_MODEL or "").strip().lower().startswith("o"):
            resolved = max(resolved, _min_json_tokens_for_purpose(purpose))
        elif JSON_MIN_OUTPUT_TOKENS > 0:
            resolved = max(resolved, JSON_MIN_OUTPUT_TOKENS)

    if MAVERICK_TESTING_UNCAPPED:
        # Ignore small per-feature limits (for example 300, 1400, or 1800)
        # during local testing. A finite value must still be sent to the API,
        # so use one deliberately large shared allowance for every call.
        return max(resolved, MAVERICK_TEST_MAX_OUTPUT_TOKENS)

    return _cap_requested_tokens(resolved, _effective_azure_output_cap(purpose), "azure_openai")


def _first_azure_choice(response):
    choices = getattr(response, "choices", None) or []
    return choices[0] if choices else None


def _dump_object_for_log(obj):
    if obj is None:
        return "None"
    dump_json = getattr(obj, "model_dump_json", None)
    if callable(dump_json):
        try:
            return dump_json(indent=2)
        except TypeError:
            try:
                return dump_json()
            except Exception:
                pass
        except Exception:
            pass
    dump = getattr(obj, "model_dump", None)
    if callable(dump):
        try:
            return json.dumps(dump(), indent=2, default=str)
        except Exception:
            pass
    return repr(obj)


def _content_part_text(item):
    if item is None:
        return ""
    if isinstance(item, dict):
        item_type = str(item.get("type", "")).lower()
        if item_type in ("text", "output_text") and item.get("text") is not None:
            return str(item.get("text", ""))
        if "text" in item and item.get("text") is not None:
            return str(item.get("text", ""))
        if "content" in item:
            return _content_value_text(item.get("content"))
        return ""

    text_value = getattr(item, "text", None)
    if text_value is not None:
        return str(text_value)
    value = getattr(item, "value", None)
    if value is not None:
        return str(value)
    content = getattr(item, "content", None)
    if content is not None:
        return _content_value_text(content)
    return ""


def _content_value_text(content):
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(_content_part_text(item) for item in content)
    return _content_part_text(content)


def _json_text_from_value(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value)
    except TypeError:
        return str(value)


def _extract_text_from_dump(value):
    parts = []

    def walk(current):
        if current is None:
            return
        if isinstance(current, str):
            return
        if isinstance(current, list):
            for item in current:
                walk(item)
            return
        if not isinstance(current, dict):
            return

        if isinstance(current.get("output_text"), str):
            parts.append(current["output_text"])
            return
        if isinstance(current.get("content"), str):
            parts.append(current["content"])
            return

        current_type = str(current.get("type", "")).lower()
        if current_type in ("text", "output_text") and isinstance(current.get("text"), str):
            parts.append(current["text"])
            return
        if current_type in ("", "text", "output_text") and isinstance(current.get("text"), str):
            parts.append(current["text"])
            return

        for key in ("content", "output", "choices", "message", "output_text"):
            if key in current:
                walk(current.get(key))

    walk(value)
    return "".join(parts)


def _extract_azure_content(response):
    choice = _first_azure_choice(response)
    if choice:
        message = getattr(choice, "message", None)
        if message:
            content = getattr(message, "content", None)
            content_text = _content_value_text(content)
            if str(content_text or "").strip():
                return content_text

            parsed = getattr(message, "parsed", None)
            parsed_text = _json_text_from_value(parsed)
            if str(parsed_text or "").strip():
                return parsed_text

            refusal = getattr(message, "refusal", None)
            if str(refusal or "").strip():
                return str(refusal)

    output_text = getattr(response, "output_text", None)
    if str(output_text or "").strip():
        return str(output_text)

    dump = getattr(response, "model_dump", None)
    if callable(dump):
        try:
            dumped_text = _extract_text_from_dump(dump())
            if str(dumped_text or "").strip():
                return dumped_text
        except Exception:
            pass

    return ""


def _azure_usage_tokens(response):
    usage = getattr(response, "usage", None)
    if not usage:
        return None, None, None
    prompt_tokens = getattr(usage, "prompt_tokens", None)
    if prompt_tokens is None:
        prompt_tokens = getattr(usage, "input_tokens", None)
    completion_tokens = getattr(usage, "completion_tokens", None)
    if completion_tokens is None:
        completion_tokens = getattr(usage, "output_tokens", None)
    total_tokens = getattr(usage, "total_tokens", None)
    return prompt_tokens, completion_tokens, total_tokens


def _azure_finish_reason(response):
    choice = _first_azure_choice(response)
    if choice:
        finish_reason = getattr(choice, "finish_reason", None)
        if finish_reason is not None:
            return finish_reason
    status = getattr(response, "status", None)
    incomplete_details = getattr(response, "incomplete_details", None)
    if incomplete_details is not None:
        return f"{status}; incomplete_details={_dump_object_for_log(incomplete_details)}"
    return status


def log_sensitive_llm_content(label, content):
    if not MAVERICK_LOG_LLM_CONTENT:
        return
    print(f"\n{label}:")
    print(content)
    print()


def _log_empty_azure_response(response, content, api_name):
    prompt_tokens, completion_tokens, total_tokens = _azure_usage_tokens(response)
    print("Azure OpenAI returned empty content diagnostics:")
    print(f"api={api_name}")
    print(f"finish_reason={_azure_finish_reason(response)}")
    print(f"usage.prompt_tokens={prompt_tokens}")
    print(f"usage.completion_tokens={completion_tokens}")
    print(f"usage.total_tokens={total_tokens}")
    if MAVERICK_LOG_LLM_CONTENT:
        choice = _first_azure_choice(response)
        message = getattr(choice, "message", None) if choice else None
        print("message object:")
        print(_dump_object_for_log(message))
        print(f"content value: {repr(content)}")
        print("full response object:")
        print(_dump_object_for_log(response))


def _log_azure_success(response, content, api_name, token_limit_arg, resolved_max_tokens, json_mode, purpose, elapsed, estimated_prompt_tokens=None, model_name=None):
    prompt_tokens, completion_tokens, total_tokens = _azure_usage_tokens(response)
    finish_reason = _azure_finish_reason(response)
    print(f"LLM provider: {LLM_PROVIDER}")
    print(f"Azure OpenAI deployment: {model_name or AZURE_OPENAI_MODEL}")
    print(
        f"Azure OpenAI api_path={api_name} purpose={purpose or 'default'} {_call_label(json_mode, purpose)}: "
        f"prompt_tokens={prompt_tokens} estimated_prompt_tokens={estimated_prompt_tokens} "
        f"completion_tokens={completion_tokens} total_tokens={total_tokens} "
        f"{token_limit_arg}={resolved_max_tokens} finish_reason={finish_reason} "
        f"elapsed={elapsed:.1f}s response_chars={len(str(content))}"
    )
    log_sensitive_llm_content("RAW LLM OUTPUT", content)


def _responses_input_from_messages(messages):
    converted = []
    for message in messages:
        role = str(message.get("role") or "user").lower()
        if role not in {"system", "developer", "user", "assistant"}:
            role = "user"
        converted.append({"role": role, "content": str(message.get("content", ""))})
    return converted


def _error_mentions_unsupported_reasoning(error):
    message = str(error).lower()
    unsupported = any(fragment in message for fragment in ("unsupported", "not support", "unknown", "unexpected"))
    return unsupported and "reasoning" in message


def _resolved_reasoning_effort(reasoning_effort=None, model_name=None):
    """Return a validated Chat Completions reasoning effort for reasoning models."""
    active_model = model_name or AZURE_OPENAI_MODEL
    if not (_is_gpt5_model(active_model) or str(active_model or "").strip().lower().startswith("o")):
        return None

    effort = str(
        AZURE_OPENAI_REASONING_EFFORT if reasoning_effort is None else reasoning_effort
    ).strip().lower()

    # Keep compatibility with older local configuration while using a value
    # accepted by the current Azure/OpenAI Chat Completions API.
    if effort == "minimal":
        effort = "low"

    if effort not in VALID_AZURE_REASONING_EFFORTS:
        print(
            f"Ignoring unsupported reasoning effort: {effort}. "
            f"Expected one of {sorted(VALID_AZURE_REASONING_EFFORTS)}."
        )
        return None

    return effort


def _add_optional_azure_reasoning(request_kwargs, model_name=None):
    effort = _resolved_reasoning_effort(model_name=model_name)
    if effort is None:
        return False

    request_kwargs["reasoning"] = {"effort": effort}
    return True


def _azure_model_supports_temperature(model_name=None):
    normalized = str(model_name or AZURE_OPENAI_MODEL or "").strip().lower()
    return not (_is_gpt5_model(normalized) or normalized.startswith("o"))


def _azure_responses_request(
    client,
    messages,
    resolved_max_tokens,
    json_mode,
    purpose,
    temperature,
    json_schema=None,
    model_name=None,
):
    active_model = model_name or AZURE_OPENAI_MODEL
    request_kwargs = {
        "model": active_model,
        "input": _responses_input_from_messages(messages),
        "max_output_tokens": resolved_max_tokens,
    }

    if json_mode:
        if json_schema:
            request_kwargs["text"] = {
                "format": {
                    "type": "json_schema",
                    "name": "maverick_architecture",
                    "strict": True,
                    "schema": json_schema,
                }
            }
        else:
            request_kwargs["text"] = {
                "format": {
                    "type": "json_object",
                }
            }

    if temperature is not None and _azure_model_supports_temperature(active_model):
        request_kwargs["temperature"] = temperature

    added_reasoning = _add_optional_azure_reasoning(request_kwargs, active_model)

    # Keep the remainder of the existing function.


def _azure_chat_completion_request(
    client,
    messages,
    resolved_max_tokens,
    json_mode,
    purpose,
    temperature,
    reasoning_effort=None,
    model_name=None,
    request_timeout_seconds=None,
):
    active_model = model_name or AZURE_OPENAI_MODEL
    token_limit_arg = _completion_token_limit_arg(active_model)
    request_kwargs = {
        "model": active_model,
        "messages": messages,
        token_limit_arg: resolved_max_tokens,
    }
    if temperature is not None and _azure_model_supports_temperature(active_model):
        request_kwargs["temperature"] = temperature
    if json_mode:
        request_kwargs["response_format"] = {"type": "json_object"}

    resolved_reasoning_effort = _resolved_reasoning_effort(reasoning_effort, active_model)
    if resolved_reasoning_effort is not None:
        request_kwargs["reasoning_effort"] = resolved_reasoning_effort

    # Product/evidence recovery actions own a much smaller monotonic deadline
    # than the process-wide Azure client default.  OpenAI's SDK retries and its
    # default request timeout can otherwise outlive the isolated realization
    # worker, leaving a Python thread alive after the orchestrator has discarded
    # the action.  Use an action-local client clone with retries disabled whenever
    # the caller supplies a bounded request timeout.
    request_client = client
    if request_timeout_seconds is not None:
        try:
            bounded_timeout = max(0.25, float(request_timeout_seconds))
            with_options = getattr(client, "with_options", None)
            if callable(with_options):
                request_client = with_options(timeout=bounded_timeout, max_retries=0)
            else:
                # Modern OpenAI clients expose with_options; this fallback keeps
                # older test doubles compatible while still passing timeout at the
                # request layer below.
                request_kwargs["timeout"] = bounded_timeout
        except (TypeError, ValueError):
            pass

    start = time.time()
    try:
        response = request_client.chat.completions.create(**request_kwargs)
    except Exception as error:
        # Some older Azure deployments/SDK combinations reject the optional
        # reasoning parameter. Fall back once rather than failing the request.
        if "reasoning_effort" in request_kwargs and _error_mentions_unsupported_reasoning(error):
            print(f"Azure Chat Completions rejected reasoning_effort; retrying without it: {error}")
            request_kwargs.pop("reasoning_effort", None)
            response = request_client.chat.completions.create(**request_kwargs)
        else:
            raise

    content = _extract_azure_content(response)
    if not str(content or "").strip():
        _log_empty_azure_response(response, content, "chat.completions")
        finish_reason = _azure_finish_reason(response)
        if json_mode and _finish_reason_indicates_token_limit(finish_reason):
            raise RuntimeError(f"Invalid JSON response from LLM: {TRUNCATED_JSON_MESSAGE}")
        if _finish_reason_indicates_token_limit(finish_reason):
            raise RuntimeError(
                "Azure OpenAI returned an empty response because the completion token limit "
                f"was exhausted (finish_reason={finish_reason})."
            )
        raise RuntimeError("Azure OpenAI returned an empty response")

    return response, content, time.time() - start, "chat.completions", token_limit_arg

def _retry_output_tokens_for_purpose(current_tokens, purpose):
    normalized = str(purpose or "").strip().lower()

    if "chat_requirement_extraction" in normalized:
        floor = 5000
    elif "generation" in normalized:
        floor = 16000
    elif "repair" in normalized or "retry" in normalized or "schema_retry" in normalized:
        floor = 10000
    elif "planning" in normalized:
        floor = 8000
    elif "architecture" in normalized:
        floor = 10000
    elif "idea_chat" in normalized or "chat" in normalized:
        floor = 5000
    else:
        floor = 6000

    try:
        current = int(current_tokens or 0)
    except (TypeError, ValueError):
        current = 0

    if MAVERICK_TESTING_UNCAPPED:
        return max(current, MAVERICK_TEST_MAX_OUTPUT_TOKENS)

    increased = max(floor, current * 2 if current else floor)
    cap = _effective_azure_output_cap(purpose)
    return min(increased, cap) if cap > 0 else increased

def _call_azure_openai(
    prompt=None,
    *,
    system_prompt=None,
    user_prompt=None,
    temperature=None,
    max_tokens=None,
    json_mode=True,
    purpose=None,
    validate_json=True,
    prefer_responses=None,
    json_schema=None,
    reasoning_effort=None,
    max_retries=None,
    request_timeout_seconds=None,
):
    messages = _llm_messages(prompt=prompt, system_prompt=system_prompt, user_prompt=user_prompt)
    if json_mode:
        messages = _json_messages(messages)

    resolved_temperature = LLM_TEMPERATURE if temperature is None else temperature
    resolved_max_tokens = _resolve_azure_max_output_tokens(max_tokens, json_mode, purpose)
    estimated_prompt_tokens = _estimate_message_tokens(messages)
    client = _azure_openai_client()
    last_error = None
    active_reasoning_effort = reasoning_effort
    active_model = _model_for_purpose(purpose)
    retry_limit = LLM_MAX_RETRIES if max_retries is None else max(0, int(max_retries))

    # JSON mode is enforced with chat.completions response_format until structured
    # Responses output is implemented here.
    use_responses_first = False

    for attempt in range(retry_limit + 1):
        try:
            if use_responses_first:
                try:
                    response, content, elapsed, api_name, token_limit_arg = _azure_responses_request(
                        client, messages, resolved_max_tokens, json_mode, purpose, resolved_temperature, model_name=active_model
                    )
                except Exception as responses_error:
                    print(f"Azure Responses API failed; falling back to chat.completions: {responses_error}")
                    response, content, elapsed, api_name, token_limit_arg = _azure_chat_completion_request(
                        client,
                        messages,
                        resolved_max_tokens,
                        json_mode,
                        purpose,
                        resolved_temperature,
                        reasoning_effort=active_reasoning_effort,
                        model_name=active_model,
                        request_timeout_seconds=request_timeout_seconds,
                    )
            else:
                response, content, elapsed, api_name, token_limit_arg = _azure_chat_completion_request(
                    client,
                    messages,
                    resolved_max_tokens,
                    json_mode,
                    purpose,
                    resolved_temperature,
                    reasoning_effort=active_reasoning_effort,
                    model_name=active_model,
                    request_timeout_seconds=request_timeout_seconds,
                )

            finish_reason = _azure_finish_reason(response)
            if json_mode and _finish_reason_indicates_token_limit(finish_reason):
                print(
                    f"LLM token-limit finish detected: provider={LLM_PROVIDER} api_path={api_name} "
                    f"finish_reason={finish_reason} configured_max_output_tokens={resolved_max_tokens} "
                    f"response_chars={len(str(content))}"
                )
                # A structured response that stopped because of the token limit is
                # incomplete even when parsing is intentionally deferred to the
                # architecture service. Retry it here while the provider metadata
                # and output budget are still available.
                raise RuntimeError(f"Invalid JSON response from LLM: {TRUNCATED_JSON_MESSAGE}")

            if json_mode and validate_json:
                parse_json_from_llm(content)

            _log_azure_success(response, content, api_name, token_limit_arg, resolved_max_tokens, json_mode, purpose, elapsed, estimated_prompt_tokens, model_name=active_model)
            return content

        except RuntimeError as error:
            last_error = error
            error_text = str(error).lower()
            can_retry = (
                (json_mode and str(error).startswith("Invalid JSON response"))
                or "empty response" in error_text
            )
            if not can_retry or attempt >= retry_limit:
                raise
            if "incomplete/truncated" in error_text or "token" in error_text or "length" in error_text:
                old_tokens = resolved_max_tokens
                normalized_purpose = str(purpose or "").strip().lower()
                if normalized_purpose.startswith("virtual_prototype"):
                    # Reasoning tokens share the completion allowance on Azure chat completions.
                    # A structured VP stage that hits length must reserve the retry for visible
                    # JSON instead of repeating a reasoning-only empty response. This applies to
                    # planning, specialist audits, repairs, and release review as well as geometry.
                    active_reasoning_effort = "none"
                    if "auditor" in normalized_purpose:
                        retry_cap = max(12000, _env_int("VIRTUAL_PROTOTYPE_AUDITOR_RETRY_MAX_TOKENS", 18000))
                        floor = 14000
                    elif "review" in normalized_purpose:
                        retry_cap = max(10000, _env_int("VIRTUAL_PROTOTYPE_REVIEW_RETRY_MAX_TOKENS", 16000))
                        floor = 12000
                    elif "planning" in normalized_purpose:
                        retry_cap = max(14000, _env_int("VIRTUAL_PROTOTYPE_PLAN_RETRY_MAX_TOKENS", 20000))
                        floor = 16000
                    elif "repair" in normalized_purpose:
                        retry_cap = max(22000, _env_int("VIRTUAL_PROTOTYPE_REPAIR_RETRY_MAX_TOKENS", 30000))
                        floor = 24000
                    else:
                        retry_cap = max(18000, _env_int("VIRTUAL_PROTOTYPE_RETRY_MAX_TOKENS", 30000))
                        floor = 22000
                    requested = max(floor, int(resolved_max_tokens or 0) * 2)
                    provider_cap = _effective_azure_output_cap(purpose)
                    if provider_cap > 0:
                        retry_cap = min(retry_cap, provider_cap)
                    resolved_max_tokens = min(requested, retry_cap)
                else:
                    if json_mode and any(term in normalized_purpose for term in ("generation", "architecture", "requirement_extraction")):
                        # GPT reasoning tokens count against max_completion_tokens. On a
                        # truncated structured response, reserve the retry budget for the
                        # user-visible JSON instead of repeating hidden reasoning.
                        active_reasoning_effort = "none"
                    resolved_max_tokens = _retry_output_tokens_for_purpose(resolved_max_tokens, purpose)
                if resolved_max_tokens != old_tokens:
                    action = "adjusted" if resolved_max_tokens < old_tokens else "increased"
                    print(
                        f"Azure OpenAI token budget {action} for retry: "
                        f"{old_tokens} -> {resolved_max_tokens} purpose={purpose}"
                    )
                elif active_reasoning_effort == "none":
                    print(
                        f"Azure OpenAI retry remains at output cap {resolved_max_tokens}; "
                        f"reasoning_effort reduced to none purpose={purpose}"
                    )

            print(f"Azure OpenAI response failed validation, retrying ({attempt + 1}/{retry_limit}): {error}")
            messages = (
                _append_retry_instruction(messages, str(error))
                if json_mode
                else _append_text_retry_instruction(messages, str(error))
            )

    raise RuntimeError(f"Azure OpenAI call failed after retries: {last_error}")


def call_llm_json(
    prompt=None,
    temperature=None,
    max_tokens=None,
    *,
    system_prompt=None,
    user_prompt=None,
    purpose=None,
    validate_json=True,
    json_schema=None,
    reasoning_effort=None,
    max_retries=None,
    request_timeout_seconds=None,
):
    return _call_azure_openai(
        prompt=prompt,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        temperature=temperature,
        max_tokens=max_tokens,
        json_mode=True,
        purpose=purpose,
        validate_json=validate_json,
        json_schema=json_schema,
        reasoning_effort=reasoning_effort,
        max_retries=max_retries,
        request_timeout_seconds=request_timeout_seconds,
    )

def call_llm_text(
    prompt=None,
    temperature=None,
    max_tokens=None,
    *,
    system_prompt=None,
    user_prompt=None,
    purpose=None,
    reasoning_effort=None,
    max_retries=None,
    request_timeout_seconds=None,
):
    return _call_azure_openai(
        prompt=prompt,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        temperature=temperature,
        max_tokens=max_tokens,
        json_mode=False,
        purpose=purpose,
        validate_json=False,
        reasoning_effort=reasoning_effort,
        max_retries=max_retries,
        request_timeout_seconds=request_timeout_seconds,
    )
