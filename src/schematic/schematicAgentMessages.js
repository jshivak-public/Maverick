function cleanText(value) {
  return String(value || "").trim();
}

export function schematicHasRenderableContent(state = {}) {
  const parts = Array.isArray(state?.schematicParts) ? state.schematicParts : [];
  const traces = Array.isArray(state?.traces) ? state.traces : [];
  return parts.some((part) => part && !part.visualOnly) || traces.length > 0;
}

export function shouldGenerateSchematicFromArchitecture({
  action = "",
  userRequest = "",
  schematicState = {},
  architecture = null,
} = {}) {
  if (action === "generate_from_architecture") return true;
  if (schematicHasRenderableContent(schematicState)) return false;

  const components = Array.isArray(architecture?.components) ? architecture.components : [];
  const connections = Array.isArray(architecture?.connections) ? architecture.connections : [];
  if (!components.length && !connections.length) return false;

  const request = cleanText(userRequest).toLowerCase();
  if (!request) return false;
  const asksQuestionOnly = /^(what|why|how|when|where|which|can you explain|tell me about)\b/.test(request)
    && !/\b(create|generate|build|wire|draw|make|output|produce|fix|repair|resolve|complete|regenerate|retry|convert)\b/.test(request);
  if (asksQuestionOnly) return false;

  return /\b(create|generate|build|wire|draw|make|output|produce|fix|repair|resolve|complete|regenerate|retry|convert|do it|try again)\b/.test(request);
}

export function formatSchematicAgentClarification({ program = {}, plannedMessage = "", userRequest = "" } = {}) {
  const fallback = "I need one more exact design detail before I can create a safe patch.";
  const request = cleanText(userRequest);
  const candidates = [
    cleanText(plannedMessage),
    cleanText(program?.message),
    cleanText(program?.question),
  ].filter((value) => value && value !== request);

  const questions = [];
  const seen = new Set();
  const addQuestion = (value) => {
    const text = cleanText(value);
    if (!text || text === request || seen.has(text)) return;
    seen.add(text);
    questions.push(text);
  };

  if (Array.isArray(program?.questions)) {
    program.questions.forEach((item) => addQuestion(typeof item === "string" ? item : item?.question));
  }
  addQuestion(program?.question);

  let message = candidates[0] || fallback;
  if (questions.length) {
    const notAlreadyIncluded = questions.filter((question) => !message.includes(question));
    if (notAlreadyIncluded.length) {
      message += `\n\nI still need:\n${notAlreadyIncluded.map((question) => `• ${question}`).join("\n")}`;
    }
  }
  return message;
}
