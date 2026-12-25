(() => {
  function escapeHtml(s) {
    return String(s ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function safeUrl(raw) {
    const trimmed = String(raw ?? "").trim();
    if (/^https?:\/\//i.test(trimmed) || /^mailto:/i.test(trimmed)) {
      return escapeHtml(trimmed);
    }
    return "";
  }

  function renderInline(escapedText) {
    const codeTokens = [];
    let s = String(escapedText ?? "").replace(/`([^`\n]+)`/g, (_, code) => {
      const idx = codeTokens.length;
      codeTokens.push(`<code class="md-inline-code">${code}</code>`);
      return `\u0000CODE${idx}\u0000`;
    });

    // Safe links [label](url) — remember text is already HTML-escaped.
    s = s.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (full, label, url) => {
      const unescapedUrl = url.replaceAll("&amp;", "&").replaceAll("&quot;", '"').replaceAll("&#39;", "'");
      const href = safeUrl(unescapedUrl);
      if (!href) return label;
      return `<a href="${href}" target="_blank" rel="noopener noreferrer">${label}</a>`;
    });

    // Bold + Italic, Bold, Strikethrough, Italic (avoid mangling snake_case identifiers like tech_mega_engineering)
    s = s.replace(/\*\*\*([^*\n]+?)\*\*\*/g, "<strong><em>$1</em></strong>");
    s = s.replace(/\*\*([^*\n]+?)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/__([^_\n]+?)__/g, (full, inner, offset, str) => {
      const prev = offset > 0 ? str[offset - 1] : "";
      const next = str[offset + full.length] || "";
      if (/\w/.test(prev) || /\w/.test(next)) return full;
      return `<strong>${inner}</strong>`;
    });
    s = s.replace(/~~([^~\n]+?)~~/g, "<del>$1</del>");
    s = s.replace(/(^|[^*\w])\*([^*\n]+?)\*(?!\*)/g, "$1<em>$2</em>");
    s = s.replace(/(^|[^_\w])_([^_\n]+?)_(?![_\w])/g, "$1<em>$2</em>");

    s = s.replace(/\u0000CODE(\d+)\u0000/g, (_, idx) => codeTokens[Number(idx)] || "");
    return s;
  }

  function isTableDelimiter(line) {
    return /^\s*\|?(\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$/.test(line);
  }

  function parseTableRow(line) {
    let trimmed = line.trim();
    if (trimmed.startsWith("|")) trimmed = trimmed.slice(1);
    if (trimmed.endsWith("|")) trimmed = trimmed.slice(0, -1);
    const cells = [];
    let cur = "";
    for (let i = 0; i < trimmed.length; i += 1) {
      const ch = trimmed[i];
      if (ch === "\\" && trimmed[i + 1] === "|") {
        cur += "|";
        i += 1;
      } else if (ch === "|") {
        cells.push(cur.trim());
        cur = "";
      } else {
        cur += ch;
      }
    }
    cells.push(cur.trim());
    return cells;
  }

  function parseTableAlign(delimLine) {
    return parseTableRow(delimLine).map((c) => {
      const l = c.startsWith(":");
      const r = c.endsWith(":");
      if (l && r) return "center";
      if (r) return "right";
      return "left";
    });
  }

  function isListLine(line) {
    return /^(\s*)([-*+]|\d+\.)\s+(.*)$/.exec(line);
  }

  function renderListBlock(lines, startIdx) {
    const items = [];
    let i = startIdx;
    while (i < lines.length) {
      const m = isListLine(lines[i]);
      if (!m) break;
      const indent = m[1].replaceAll("\t", "  ").length;
      const ordered = /^\d+\.$/.test(m[2]);
      let rawItem = m[3];
      let checked = null;
      const taskM = /^\[([ xX])\]\s+(.*)$/.exec(rawItem);
      if (!ordered && taskM) {
        checked = taskM[1].toLowerCase() === "x";
        rawItem = taskM[2];
      }
      items.push({ indent, ordered, content: rawItem, checked, children: [] });
      i += 1;
    }

    const buildTree = (minIndent) => {
      if (!items.length) return { html: "", next: i };
      const top = [];
      let idx = 0;
      while (idx < items.length) {
        const it = items[idx];
        if (it.indent <= minIndent) {
          top.push({ ...it, sub: [] });
          idx += 1;
        } else if (top.length) {
          top[top.length - 1].sub.push(it);
          idx += 1;
        } else {
          top.push({ ...it, sub: [] });
          idx += 1;
        }
      }
      const renderGroup = (list) => {
        if (!list.length) return "";
        const tag = list[0].ordered ? "ol" : "ul";
        const body = list.map((it) => {
          const chk = it.checked !== null
            ? `<span class="md-chk ${it.checked ? "checked" : ""}" aria-hidden="true">${it.checked ? "✓" : ""}</span>`
            : "";
          const cls = it.checked !== null ? ' class="md-task-item"' : "";
          const subHtml = it.sub && it.sub.length ? renderGroup(it.sub) : "";
          return `<li${cls}>${chk}${renderInline(escapeHtml(it.content))}${subHtml}</li>`;
        }).join("");
        return `<${tag} class="md-list">${body}</${tag}>`;
      };
      return { html: renderGroup(top), next: i };
    };

    const baseIndent = items.length ? items[0].indent : 0;
    return buildTree(baseIndent);
  }

  function renderCodeBlock(lang, codeLines, copyLabel) {
    const cleanLang = escapeHtml((lang || "text").trim() || "text");
    const body = escapeHtml(codeLines.join("\n"));
    const label = escapeHtml(copyLabel || "Copy");
    return (
      `<div class="md-code-block">` +
      `<div class="md-code-head">` +
      `<span class="md-code-lang">${cleanLang}</span>` +
      `<button type="button" class="md-code-copy" data-copy-code>${label}</button>` +
      `</div>` +
      `<pre><code>${body}</code></pre>` +
      `</div>`
    );
  }

  function renderMarkdown(rawText, options) {
    const opts = options || {};
    const isStreaming = Boolean(opts.isStreaming);
    const copyLabel = opts.copyLabel || (window.scT ? window.scT("copy_code", "Copy") : "Copy");
    let text = String(rawText ?? "").replaceAll("\r\n", "\n").replaceAll("\r", "\n");
    if (!text.trim()) {
      return isStreaming ? '<span class="md-stream-cursor" aria-hidden="true"></span>' : "";
    }

    // Streaming-safe handling of an unclosed fenced code block
    if (isStreaming) {
      const fenceMatches = text.match(/^```/gm) || [];
      if (fenceMatches.length % 2 === 1) {
        text += "\n```";
      }
    }

    const lines = text.split("\n");
    const out = [];
    let i = 0;

    while (i < lines.length) {
      const line = lines[i];

      // Blank line
      if (!line.trim()) {
        i += 1;
        continue;
      }

      // Fenced code block
      const fenceM = /^```([a-zA-Z0-9_+#.-]*)\s*$/.exec(line);
      if (fenceM) {
        const lang = fenceM[1] || "";
        const codeLines = [];
        i += 1;
        while (i < lines.length && !/^```\s*$/.test(lines[i])) {
          codeLines.push(lines[i]);
          i += 1;
        }
        if (i < lines.length) i += 1; // skip closing fence
        out.push(renderCodeBlock(lang, codeLines, copyLabel));
        continue;
      }

      // Horizontal rule
      if (/^\s*([-*_])\s*\1\s*\1[\s\-*_]*$/.test(line)) {
        out.push('<hr class="md-hr" />');
        i += 1;
        continue;
      }

      // Headings (# .. ####)
      const hM = /^(#{1,4})\s+(.*)$/.exec(line);
      if (hM) {
        const level = hM[1].length;
        out.push(`<h${level} class="md-h${level}">${renderInline(escapeHtml(hM[2].trim()))}</h${level}>`);
        i += 1;
        continue;
      }

      // GFM Table
      if (line.includes("|") && i + 1 < lines.length && isTableDelimiter(lines[i + 1])) {
        const headers = parseTableRow(line);
        const aligns = parseTableAlign(lines[i + 1]);
        i += 2;
        const rows = [];
        while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
          rows.push(parseTableRow(lines[i]));
          i += 1;
        }
        const thHtml = headers.map((h, ci) =>
          `<th style="text-align:${aligns[ci] || "left"}">${renderInline(escapeHtml(h))}</th>`
        ).join("");
        const tbHtml = rows.map((row) =>
          "<tr>" + headers.map((_, ci) =>
            `<td style="text-align:${aligns[ci] || "left"}">${renderInline(escapeHtml(row[ci] ?? ""))}</td>`
          ).join("") + "</tr>"
        ).join("");
        out.push(`<div class="md-table-wrap"><table class="md-table"><thead><tr>${thHtml}</tr></thead><tbody>${tbHtml}</tbody></table></div>`);
        continue;
      }

      // Blockquote
      if (/^\s*>\s?/.test(line)) {
        const qLines = [];
        while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
          qLines.push(lines[i].replace(/^\s*>\s?/, ""));
          i += 1;
        }
        const qHtml = qLines.map((ql) => renderInline(escapeHtml(ql))).join("<br />");
        out.push(`<blockquote class="md-quote">${qHtml}</blockquote>`);
        continue;
      }

      // List (ordered / unordered / task)
      if (isListLine(line)) {
        const res = renderListBlock(lines, i);
        out.push(res.html);
        i = res.next;
        continue;
      }

      // Paragraph (consume contiguous plain lines until next block starter)
      const pLines = [];
      while (i < lines.length) {
        const cur = lines[i];
        if (!cur.trim()) break;
        if (/^```/.test(cur)) break;
        if (/^(#{1,4})\s+/.test(cur)) break;
        if (/^\s*([-*_])\s*\1\s*\1[\s\-*_]*$/.test(cur)) break;
        if (/^\s*>\s?/.test(cur)) break;
        if (isListLine(cur)) break;
        if (cur.includes("|") && i + 1 < lines.length && isTableDelimiter(lines[i + 1])) break;
        pLines.push(renderInline(escapeHtml(cur)));
        i += 1;
      }
      if (pLines.length) {
        out.push(`<p>${pLines.join("<br />")}</p>`);
      } else {
        // Fallback safety guard to ensure forward progress
        out.push(`<p>${renderInline(escapeHtml(lines[i]))}</p>`);
        i += 1;
      }
    }

    let html = out.join("");
    if (isStreaming) {
      if (html.endsWith("</p>")) {
        html = html.slice(0, -4) + '<span class="md-stream-cursor" aria-hidden="true"></span></p>';
      } else {
        html += '<span class="md-stream-cursor" aria-hidden="true"></span>';
      }
    }
    return html;
  }

  function renderThinkingText(rawText) {
    const text = String(rawText ?? "").replaceAll("\r\n", "\n").replaceAll("\r", "\n").trim();
    if (!text) return "";
    return text
      .split(/\n{2,}/)
      .map((para) => `<p>${renderInline(escapeHtml(para)).replaceAll("\n", "<br />")}</p>`)
      .join("");
  }

  window.scRenderMarkdown = renderMarkdown;
  window.scRenderThinkingText = renderThinkingText;
})();
