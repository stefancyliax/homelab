// Small helpers for the well-formed XML and XHTML this app reads (OPDS feeds and
// EPUB files), enough to avoid an XML dependency.

const NAMED_ENTITIES: Record<string, string> = {
  amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " ",
  mdash: "—", ndash: "–", hellip: "…", bull: "•", middot: "·", shy: "", thinsp: " ", ensp: " ", emsp: " ", zwj: "", zwnj: "",
  lsquo: "‘", rsquo: "’", sbquo: "‚", ldquo: "“", rdquo: "”", bdquo: "„", laquo: "«", raquo: "»",
  copy: "©", reg: "®", trade: "™", deg: "°", times: "×", rarr: "→", larr: "←",
  Auml: "Ä", Ouml: "Ö", Uuml: "Ü", auml: "ä", ouml: "ö", uuml: "ü", szlig: "ß", eacute: "é", egrave: "è",
};

export function decodeEntities(text: string): string {
  return text.replace(/&(?:#(\d+)|#x([0-9a-f]+)|([a-z]+));/gi, (match, dec, hex, name) => {
    if (name) return NAMED_ENTITIES[name] ?? NAMED_ENTITIES[name.toLowerCase()] ?? match;
    const code = dec ? parseInt(dec, 10) : parseInt(hex, 16);
    return code <= 0x10ffff ? String.fromCodePoint(code) : match;
  });
}

export function attribute(tag: string, name: string): string | undefined {
  const match = tag.match(new RegExp(`\\s${name}\\s*=\\s*(?:"([^"]*)"|'([^']*)')`));
  return match ? decodeEntities(match[1] ?? match[2]) : undefined;
}

/** Opening tags called `name`, with or without a namespace prefix. */
export function tags(xml: string, name: string): string[] {
  return xml.match(new RegExp(`<(?:[\\w-]+:)?${name}\\s[^>]*>`, "g")) ?? [];
}

/** One line of text without markup, for titles and descriptions. */
export function plainText(html: string): string {
  return decodeEntities(html.replace(/<[^>]*>/g, " ")).replace(/\s+/g, " ").trim();
}

const SKIPPED = new Set(["head", "script", "style"]);
const BLOCKS = new Set([
  "address", "article", "aside", "blockquote", "body", "dd", "div", "dl", "dt", "figcaption", "figure", "footer",
  "header", "hr", "main", "nav", "ol", "p", "section", "table", "tr", "ul",
]);

/** Readable text that keeps paragraphs, headings, lists, table cells and code blocks. */
export function documentText(html: string): string {
  const out: string[] = [];
  let line = ""; // the block being built
  let gap = 0; // newlines owed before the next block
  let skipping = "";
  let pre = 0;

  const endBlock = (newlines: number, force = false) => {
    // Keep a list or heading marker for a block nested right inside it.
    if (!force && /^(- |#+ )$/.test(line)) return;
    const text = line.trimEnd();
    line = "";
    if (text === "" || /^(-|#+)$/.test(text)) {
      gap = Math.max(gap, newlines);
      return;
    }
    if (out.length > 0) out.push("\n".repeat(gap));
    out.push(text);
    gap = newlines;
  };

  const tokens = /<!--[\s\S]*?-->|<!\[CDATA\[([\s\S]*?)\]\]>|<(\/?)([a-zA-Z][\w:-]*)([^>]*)>|<[!?][^>]*>|([^<]+|<)/g;
  for (const [token, cdata, slash, rawName, rest, text] of html.matchAll(tokens)) {
    if (rawName) {
      const name = rawName.toLowerCase().replace(/^.*:/, "");
      const closing = slash === "/";
      const selfClosing = rest.endsWith("/");
      if (skipping) {
        if (closing && name === skipping) skipping = "";
      } else if (SKIPPED.has(name)) {
        if (!closing && !selfClosing) skipping = name;
      } else if (name === "pre") {
        endBlock(2, closing);
        if (!selfClosing) pre = Math.max(0, pre + (closing ? -1 : 1));
      } else if (pre > 0) {
        // Code is often one <div> or <p> per line inside <pre>.
        if (name === "br" || (closing && BLOCKS.has(name) && !line.endsWith("\n"))) line += "\n";
      } else if (/^h[1-6]$/.test(name)) {
        endBlock(2, closing);
        if (!closing) line = `${"#".repeat(Number(name[1]))} `;
      } else if (name === "br") {
        endBlock(1);
      } else if (name === "td" || name === "th") {
        if (closing) line += " | ";
      } else if (name === "img" || name === "image") {
        const alt = attribute(token, "alt")?.trim();
        if (alt) line += `[Image: ${alt}]`;
      } else if (name === "li") {
        endBlock(1, true);
        if (!closing) line = "- ";
      } else if (BLOCKS.has(name)) {
        endBlock(name === "tr" || name === "dt" || name === "dd" ? 1 : 2);
      }
    } else if (!skipping && (text !== undefined || cdata !== undefined)) {
      const decoded = cdata ?? decodeEntities(text);
      if (pre > 0) {
        line += line === "" ? decoded.replace(/^\s*\n/, "") : decoded;
      } else {
        const collapsed = decoded.replace(/\s+/g, " ");
        line += line === "" || line.endsWith(" ") ? collapsed.trimStart() : collapsed;
      }
    }
  }
  endBlock(0, true);
  return out.join("");
}
