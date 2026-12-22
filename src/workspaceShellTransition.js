export const ENGINEERING_EDITOR_VIEWS = Object.freeze([
  "architecture",
  "connections",
  "virtual_prototype",
  "software_workspace",
]);

const ENGINEERING_EDITOR_VIEW_SET = new Set(ENGINEERING_EDITOR_VIEWS);

export function isEngineeringEditorView(viewMode = "") {
  return ENGINEERING_EDITOR_VIEW_SET.has(String(viewMode || ""));
}

export function deriveWorkspaceShellTransition(previousView = "", nextView = "") {
  const previousIsEditor = isEngineeringEditorView(previousView);
  const nextIsEditor = isEngineeringEditorView(nextView);

  if (previousIsEditor === nextIsEditor) return null;

  return {
    direction: nextIsEditor ? "to-editor" : "to-lifecycle",
    editorView: nextIsEditor ? nextView : previousView,
  };
}
