const LANGUAGE_BY_EXTENSION = new Map([
  ["c", "C"],
  ["h", "C/C++"],
  ["cc", "C++"],
  ["cpp", "C++"],
  ["cxx", "C++"],
  ["hpp", "C++"],
  ["ino", "Arduino"],
  ["py", "Python"],
  ["js", "JavaScript"],
  ["jsx", "JavaScript React"],
  ["ts", "TypeScript"],
  ["tsx", "TypeScript React"],
  ["json", "JSON"],
  ["md", "Markdown"],
  ["markdown", "Markdown"],
  ["ini", "INI"],
  ["toml", "TOML"],
  ["yaml", "YAML"],
  ["yml", "YAML"],
  ["sh", "Shell"],
  ["ps1", "PowerShell"],
  ["txt", "Plain Text"],
]);

const CPP_KEYWORDS = new Set((
  "alignas alignof and and_eq asm atomic_cancel atomic_commit atomic_noexcept auto bitand bitor " +
  "bool break case catch char char8_t char16_t char32_t class compl concept const consteval constexpr " +
  "constinit const_cast continue co_await co_return co_yield decltype default delete do double dynamic_cast " +
  "else enum explicit export extern false float for friend goto if inline int long mutable namespace new noexcept " +
  "not not_eq nullptr operator or or_eq private protected public reflexpr register reinterpret_cast requires return " +
  "short signed sizeof static static_assert static_cast struct switch synchronized template this thread_local throw " +
  "true try typedef typeid typename union unsigned using virtual void volatile wchar_t while xor xor_eq"
).split(/\s+/));

const PYTHON_KEYWORDS = new Set((
  "and as assert async await break class continue def del elif else except False finally for from global if import in " +
  "is lambda None nonlocal not or pass raise return True try while with yield match case"
).split(/\s+/));

const JS_KEYWORDS = new Set((
  "as async await break case catch class const continue debugger default delete do else export extends false finally " +
  "for from function get if import in instanceof let new null of return set static super switch this throw true try " +
  "typeof undefined var void while with yield interface type enum implements private protected public readonly"
).split(/\s+/));

const TYPE_WORDS = new Set((
  "bool byte char double float int int8_t int16_t int32_t int64_t long short size_t string String uint8_t uint16_t " +
  "uint32_t uint64_t unsigned void wchar_t std vector map set tuple optional variant dict list str bytes object number " +
  "boolean unknown any never Promise Array Record"
).split(/\s+/));

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

function token(className, value) {
  return `<span class="software-token ${className}">${escapeHtml(value)}</span>`;
}

function extensionOf(path) {
  const name = String(path || "").split("/").pop() || "";
  const dot = name.lastIndexOf(".");
  return dot >= 0 ? name.slice(dot + 1).toLowerCase() : "";
}

export function softwareLanguageForPath(path) {
  const name = String(path || "").split("/").pop()?.toLowerCase() || "";
  if (name === "dockerfile") return "Dockerfile";
  if (name === "makefile") return "Makefile";
  return LANGUAGE_BY_EXTENSION.get(extensionOf(path)) || "Plain Text";
}

function scanCode(source, rules, classifyIdentifier) {
  const text = String(source ?? "");
  let index = 0;
  let output = "";

  while (index < text.length) {
    let matched = false;
    for (const rule of rules) {
      rule.regex.lastIndex = index;
      const result = rule.regex.exec(text);
      if (!result || result.index !== index) continue;
      const value = result[0];
      const className = typeof rule.className === "function" ? rule.className(value, result) : rule.className;
      output += className ? token(className, value) : escapeHtml(value);
      index += value.length;
      matched = true;
      break;
    }
    if (matched) continue;

    const identifier = /^[A-Za-z_$][\w$]*/.exec(text.slice(index));
    if (identifier) {
      const value = identifier[0];
      const className = classifyIdentifier?.(value, text, index) || "";
      output += className ? token(className, value) : escapeHtml(value);
      index += value.length;
      continue;
    }

    output += escapeHtml(text[index]);
    index += 1;
  }

  return output || " ";
}

function codeRules({ hashComments = false, backticks = false } = {}) {
  const rules = [
    { className: "comment", regex: /\/\*[\s\S]*?\*\//y },
    { className: "comment", regex: /\/\/[^\n]*/y },
  ];
  if (hashComments) rules.push({ className: "comment", regex: /#[^\n]*/y });
  rules.push(
    { className: "string", regex: /"(?:\\.|[^"\\])*"/y },
    { className: "string", regex: /'(?:\\.|[^'\\])*'/y },
  );
  if (backticks) rules.push({ className: "string", regex: /`(?:\\.|[^`\\])*`/y });
  rules.push(
    { className: "number", regex: /\b(?:0x[\da-fA-F]+|0b[01]+|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)[uUlLfF]*\b/y },
    { className: "operator", regex: /(?:===|!==|==|!=|<=|>=|=>|->|::|\+\+|--|&&|\|\||<<|>>|\+=|-=|\*=|\/=|%=|[+\-*/%=&|!<>?:~^])/y },
  );
  return rules;
}

function highlightCpp(source) {
  const rules = [
    { className: "preprocessor", regex: /^[ \t]*#[^\n]*/my },
    ...codeRules(),
  ];
  return scanCode(source, rules, (word, text, index) => {
    if (TYPE_WORDS.has(word) || /^[A-Z][A-Za-z0-9_]*_t$/.test(word)) return "type";
    if (CPP_KEYWORDS.has(word)) return "keyword";
    if (/^[A-Z][A-Z0-9_]{2,}$/.test(word)) return "constant";
    if (/^\s*\(/.test(text.slice(index + word.length))) return "function";
    return "identifier";
  });
}

function highlightPython(source) {
  const rules = [
    { className: "comment", regex: /#[^\n]*/y },
    { className: "string", regex: /(?:[rubfRUBF]{0,2})(?:"""[\s\S]*?"""|'''[\s\S]*?''')/y },
    ...codeRules({ hashComments: false }),
  ];
  return scanCode(source, rules, (word, text, index) => {
    if (PYTHON_KEYWORDS.has(word)) return "keyword";
    if (TYPE_WORDS.has(word) || ["print", "len", "range", "open", "super", "self"].includes(word)) return "builtin";
    if (/^[A-Z][A-Za-z0-9_]*$/.test(word)) return "type";
    if (/^\s*\(/.test(text.slice(index + word.length))) return "function";
    return "identifier";
  });
}

function highlightJavaScript(source) {
  return scanCode(source, codeRules({ backticks: true }), (word, text, index) => {
    if (JS_KEYWORDS.has(word)) return "keyword";
    if (TYPE_WORDS.has(word)) return "type";
    if (/^[A-Z][A-Z0-9_]{2,}$/.test(word)) return "constant";
    if (/^\s*\(/.test(text.slice(index + word.length))) return "function";
    return "identifier";
  });
}

function highlightJson(source) {
  const text = String(source ?? "");
  let index = 0;
  let output = "";
  const stringPattern = /"(?:\\.|[^"\\])*"/y;
  const numberPattern = /-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?/y;
  const literalPattern = /(?:true|false|null)\b/y;

  while (index < text.length) {
    stringPattern.lastIndex = index;
    const stringMatch = stringPattern.exec(text);
    if (stringMatch && stringMatch.index === index) {
      const after = text.slice(index + stringMatch[0].length);
      output += token(/^\s*:/.test(after) ? "property" : "string", stringMatch[0]);
      index += stringMatch[0].length;
      continue;
    }
    numberPattern.lastIndex = index;
    const numberMatch = numberPattern.exec(text);
    if (numberMatch && numberMatch.index === index) {
      output += token("number", numberMatch[0]);
      index += numberMatch[0].length;
      continue;
    }
    literalPattern.lastIndex = index;
    const literalMatch = literalPattern.exec(text);
    if (literalMatch && literalMatch.index === index) {
      output += token("keyword", literalMatch[0]);
      index += literalMatch[0].length;
      continue;
    }
    output += escapeHtml(text[index]);
    index += 1;
  }
  return output || " ";
}

function highlightMarkdown(source) {
  return String(source ?? "").split("\n").map((line) => {
    if (/^\s*#{1,6}\s/.test(line)) return token("markdown-heading", line);
    if (/^\s*```/.test(line)) return token("preprocessor", line);
    if (/^\s*(?:[-*+] |\d+\. )/.test(line)) {
      const marker = line.match(/^\s*(?:[-*+] |\d+\. )/)?.[0] || "";
      return `${token("keyword", marker)}${escapeHtml(line.slice(marker.length))}`;
    }
    let rendered = escapeHtml(line);
    rendered = rendered.replace(/(`[^`]+`)/g, '<span class="software-token string">$1</span>');
    rendered = rendered.replace(/(\*\*[^*]+\*\*)/g, '<span class="software-token keyword">$1</span>');
    return rendered;
  }).join("\n") || " ";
}

function highlightIni(source) {
  return String(source ?? "").split("\n").map((line) => {
    if (/^\s*[;#]/.test(line)) return token("comment", line);
    if (/^\s*\[[^\]]+\]/.test(line)) return token("markdown-heading", line);
    const match = line.match(/^(\s*[^=:#]+)(\s*[=:])(.*)$/);
    if (!match) return escapeHtml(line);
    return `${token("property", match[1])}${token("operator", match[2])}${token("string", match[3])}`;
  }).join("\n") || " ";
}

export function highlightSoftwareCode(source, path) {
  const language = softwareLanguageForPath(path);
  if (["C", "C/C++", "C++", "Arduino"].includes(language)) return highlightCpp(source);
  if (language === "Python") return highlightPython(source);
  if (["JavaScript", "JavaScript React", "TypeScript", "TypeScript React"].includes(language)) return highlightJavaScript(source);
  if (language === "JSON") return highlightJson(source);
  if (language === "Markdown") return highlightMarkdown(source);
  if (["INI", "TOML", "YAML"].includes(language)) return highlightIni(source);
  return escapeHtml(source) || " ";
}

const SAFE_TOKEN_CLASS = /^[a-z][a-z0-9-]{0,31}$/;

function decodeHighlightedText(value) {
  return String(value || "")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&amp;/g, "&");
}

/**
 * Convert the internal, escaped highlighter output into React-safe text
 * segments. The UI renders these as normal React children and never injects
 * generated or user-authored code through innerHTML.
 */
export function highlightSoftwareCodeSegments(source, path) {
  const html = highlightSoftwareCode(source, path);
  const pattern = /<span class="software-token ([a-z0-9-]+)">([\s\S]*?)<\/span>/g;
  const segments = [];
  let cursor = 0;
  let match;
  while ((match = pattern.exec(html)) !== null) {
    if (match.index > cursor) {
      segments.push({ className: "", text: decodeHighlightedText(html.slice(cursor, match.index)) });
    }
    const className = SAFE_TOKEN_CLASS.test(match[1]) ? match[1] : "identifier";
    segments.push({ className, text: decodeHighlightedText(match[2]) });
    cursor = pattern.lastIndex;
  }
  if (cursor < html.length) {
    segments.push({ className: "", text: decodeHighlightedText(html.slice(cursor)) });
  }
  return segments.length ? segments : [{ className: "", text: " " }];
}
