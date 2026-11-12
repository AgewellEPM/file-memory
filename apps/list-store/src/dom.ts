// All user content enters the DOM as text, including journal and AI text.
export function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  options: { class?: string; text?: string; title?: string } = {},
  ...children: (Node | string | null | undefined)[]
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (options.class) node.className = options.class;
  if (options.text !== undefined) node.textContent = options.text;
  if (options.title) node.title = options.title;
  for (const child of children) {
    if (child === null || child === undefined) continue;
    node.append(typeof child === "string" ? document.createTextNode(child) : child);
  }
  return node;
}

export function button(label: string, onClick: () => void, options: { class?: string; disabled?: boolean } = {}) {
  const node = el("button", { class: options.class ?? "btn", text: label });
  node.type = "button";
  node.disabled = !!options.disabled;
  node.addEventListener("click", onClick);
  return node;
}

export function preserveEditingFocus(update: () => void) {
  const active = document.activeElement;
  const control = active instanceof HTMLInputElement || active instanceof HTMLTextAreaElement ? active : null;
  const id = control?.id;
  const start = control?.selectionStart;
  const end = control?.selectionEnd;
  const scroll = document.querySelector(".main")?.scrollTop;
  update();
  if (id) {
    const replacement = document.getElementById(id);
    if (replacement instanceof HTMLInputElement || replacement instanceof HTMLTextAreaElement) {
      replacement.focus({ preventScroll: true });
      if (start !== null && start !== undefined && end !== null && end !== undefined) {
        // Search inputs support selection; URL, number, etc. may not.
        try { replacement.setSelectionRange(start, end); } catch { /* no caret API */ }
      }
    }
  }
  const main = document.querySelector(".main");
  if (main && scroll !== undefined) main.scrollTop = scroll;
}
