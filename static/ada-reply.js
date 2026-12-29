// Render only known Markdown tokens. Provider HTML and image sources
// never become active markup. Only explicit web links can be opened by the user.
(() => {
  function node(tag, text) {
    const el = document.createElement(tag);
    if (text != null) el.textContent = text;
    return el;
  }

  function control(icon, label, action) {
    const button = node("button");
    button.type = "button";
    button.title = label;
    button.setAttribute("aria-label", label);
    const glyph = node("i");
    glyph.className = "ph ph-" + icon;
    glyph.setAttribute("aria-hidden", "true");
    button.append(glyph);
    button.onclick = action;
    return button;
  }

  // Some generated wireframes have short rows. Pad only the trailing
  // border of a recognizable closed box, preserving the source for Copy.
  function wireframe(pre, text) {
    const lines = text.split("\n");
    const width = lines[0].length;
    const boxed =
      /^┌─+┐$/.test(lines[0]) &&
      lines.at(-1) === "└" + "─".repeat(width - 2) + "┘" &&
      lines.every(
        (line) => /^[┌│├└].*[┐│┤┘]$/u.test(line) && line.length <= width && line.length >= width - 3
      );
    const rows = lines.map((line) => {
      if (!boxed || line.length === width) return line;
      return line.replace(
        /(─?)([┐┘│] )?│$/u,
        (_, rule, inner = "") =>
          (rule || " ").repeat(width - line.length + rule.length) + inner + "│"
      );
    });
    // Icons often come from a fallback typeface with different advances.
    for (const part of rows.join("\n").split(/([☀-⛿←-⇿▀-▟■-◿⌂♫])/u)) {
      if (part.length === 1 && part.charCodeAt(0) > 127) pre.append(node("span", part));
      else pre.append(part);
    }
  }

  function snippet(token, modal = false) {
    const diagram = /[┌┐└┘╭╮╯╰╔╗╚╝]/u.test(token.text);
    const label = diagram ? "Wireframe" : token.lang?.split(/\s/)[0].slice(0, 24) || "Code";
    const box = node(modal ? "dialog" : "div");
    box.className = "ada-snippet";
    box.setAttribute("aria-label", label);
    const bar = node("div");
    const pre = node("pre");
    pre.tabIndex = 0;
    if (diagram) {
      pre.className = "ada-diagram";
      wireframe(pre, token.text);
    } else pre.textContent = token.text;
    const copy = control("copy", "Copy to clipboard", async () => {
      try {
        await navigator.clipboard.writeText(token.text);
        copy.firstChild.className = "ph ph-check";
        copy.setAttribute("aria-label", "Copied");
        setTimeout(() => {
          copy.firstChild.className = "ph ph-copy";
          copy.setAttribute("aria-label", copy.title);
        }, 1600);
      } catch {
        // Some self-hosted origins do not expose the Clipboard API.
        pre.ownerDocument.getSelection().selectAllChildren(pre);
      }
    });
    bar.append(node("span", label), copy);
    if (modal) {
      bar.append(control("x", "Close preview", () => box.close()));
      box.onclose = () => box.remove();
    } else {
      bar.append(
        control("arrows-out", "Expand preview", () => {
          const preview = snippet(token, true);
          box.closest("#ada").append(preview);
          preview.showModal();
        })
      );
    }
    box.append(bar, pre);
    return box;
  }

  function render(parent, tokens) {
    for (const t of tokens) {
      switch (t.type) {
        case "space":
          break;
        case "heading":
          parent.append(render(node("h" + Math.min(6, t.depth + 1)), t.tokens));
          break;
        case "paragraph":
        case "strong":
        case "em":
        case "del":
        case "blockquote":
          parent.append(render(node(t.type === "paragraph" ? "p" : t.type), t.tokens));
          break;
        case "list": {
          const list = node(t.ordered ? "ol" : "ul");
          if (t.ordered) list.start = t.start;
          for (const item of t.items) list.append(render(node("li"), item.tokens));
          parent.append(list);
          break;
        }
        case "table": {
          const scroll = node("div");
          scroll.className = "ada-table";
          const table = node("table");
          for (const row of [t.header, ...t.rows]) {
            const tr = table.insertRow();
            for (const cell of row)
              tr.append(render(node(row === t.header ? "th" : "td"), cell.tokens));
          }
          scroll.append(table);
          parent.append(scroll);
          break;
        }
        case "code":
          parent.append(snippet(t));
          break;
        case "codespan":
          // Marked escapes inline code for HTML. We use text nodes instead.
          parent.append(node("code", t.raw.replace(/^`+|`+$/g, "").replaceAll("\n", " ")));
          break;
        case "link": {
          if (!/^https?:\/\//i.test(t.href)) {
            render(parent, t.tokens);
            break;
          }
          const link = node("a");
          link.href = t.href;
          link.rel = "noopener noreferrer";
          link.target = "_blank";
          parent.append(render(link, t.tokens));
          break;
        }
        case "image":
          parent.append(t.text);
          break;
        case "hr":
        case "br":
          parent.append(node(t.type));
          break;
        case "text":
          if (t.tokens) render(parent, t.tokens);
          else parent.append(t.raw);
          break;
        case "escape":
          parent.append(t.text);
          break;
        default:
          parent.append(t.raw);
      }
    }
    return parent;
  }

  window.tessReply = (text) => {
    try {
      return render(node("div"), window.marked.lexer(text));
    } catch {
      return node("p", text);
    }
  };
})();
