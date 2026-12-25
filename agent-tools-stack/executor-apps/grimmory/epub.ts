import { attribute, documentText, plainText, tags } from "./markup.js";
import { readZip } from "./zip.js";

const MEDIA = /\.(jpe?g|png|gif|webp|svg|tiff?|bmp|ttf|otf|woff2?|css|js|mp[34]|m4[av]|og[gv]|wav|pdf)$/i;

export type Chapter = { chapter: number; title: string; level: number };
type Entry = Chapter & { path: string; fragment: string };
type Position = { document: number; offset: number };

/** Reads the table of contents and chapter text of one EPUB. */
export class Epub {
  readonly #files: Map<string, () => Uint8Array>;
  readonly #documents: string[]; // content files in reading order
  readonly #entries: Entry[];
  readonly #cache = new Map<string, string | undefined>();

  static async open(download: () => Promise<ReadableStream<Uint8Array>>): Promise<Epub> {
    return new Epub(await readZip(download, (name) => !MEDIA.test(name)));
  }

  private constructor(files: Map<string, () => Uint8Array>) {
    this.#files = files;

    const container = this.#read("META-INF/container.xml") ?? "";
    const packagePath = attribute(tags(container, "rootfile")[0] ?? "", "full-path");
    const opf = packagePath ? this.#read(packagePath) : undefined;
    if (!packagePath || !opf) throw new Error("This EPUB has no readable package file.");

    const items = new Map(
      tags(opf, "item").map((tag) => [
        attribute(tag, "id") ?? "",
        {
          path: resolvePath(packagePath, attribute(tag, "href") ?? "").path,
          properties: (attribute(tag, "properties") ?? "").split(/\s+/),
          type: attribute(tag, "media-type"),
        },
      ]),
    );
    this.#documents = tags(opf, "itemref").flatMap((tag) => items.get(attribute(tag, "idref") ?? "")?.path ?? []);
    if (this.#documents.length === 0) throw new Error("This EPUB lists no content files.");

    const all = [...items.values()];
    const nav = all.find((item) => item.properties.includes("nav"))?.path;
    const ncx = all.find((item) => item.type === "application/x-dtbncx+xml")?.path;
    let entries = nav ? parseNav(nav, this.#read(nav) ?? "") : [];
    if (entries.length === 0 && ncx) entries = parseNcx(ncx, this.#read(ncx) ?? "");
    entries = entries.filter((entry) => this.#documents.includes(entry.path));
    if (entries.length === 0) {
      entries = this.#documents.map((path, i) => ({ title: `Section ${i + 1}`, level: 1, path, fragment: "" }));
    }
    this.#entries = entries.map((entry, i) => ({ ...entry, chapter: i + 1 }));
  }

  get chapters(): Chapter[] {
    return this.#entries.map(({ chapter, title, level }) => ({ chapter, title, level }));
  }

  /** The text from a chapter's start up to the next entry of the same or a higher level. */
  chapterText(chapter: number): { title: string; text: string } {
    const entry = this.#entries[chapter - 1];
    if (!entry) throw new Error(`Chapter ${chapter} does not exist; this book has 1 to ${this.#entries.length}.`);
    this.#refuseEncrypted(entry.path);

    const start = this.#position(entry);
    let end: Position = { document: this.#documents.length, offset: 0 };
    for (const next of this.#entries.slice(chapter)) {
      if (next.level > entry.level) continue;
      const position = this.#position(next);
      if (position.document > start.document || (position.document === start.document && position.offset > start.offset)) {
        end = position;
        break;
      }
    }

    const texts: string[] = [];
    for (let i = start.document; i <= end.document && i < this.#documents.length; i++) {
      const html = this.#read(this.#documents[i]) ?? "";
      const from = i === start.document ? start.offset : 0;
      const to = i === end.document ? end.offset : html.length;
      if (to > from) texts.push(documentText(html.slice(from, to)));
    }
    return { title: entry.title, text: texts.filter(Boolean).join("\n\n") };
  }

  #position({ path, fragment }: Entry): Position {
    const document = this.#documents.indexOf(path);
    if (!fragment) return { document, offset: 0 };
    const html = this.#read(path) ?? "";
    const escaped = fragment.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const at = html.search(new RegExp(`\\s(?:id|name)\\s*=\\s*["']${escaped}["']`));
    return { document, offset: at < 0 ? 0 : Math.max(0, html.lastIndexOf("<", at)) };
  }

  #refuseEncrypted(path: string): void {
    // Font obfuscation also uses encryption.xml, so only a listed chapter means DRM.
    const encrypted = tags(this.#read("META-INF/encryption.xml") ?? "", "CipherReference")
      .map((tag) => resolvePath("", attribute(tag, "URI") ?? "").path);
    if (encrypted.includes(path)) throw new Error("This EPUB is DRM-protected and cannot be read.");
  }

  #read(path: string): string | undefined {
    if (!this.#cache.has(path)) {
      const bytes = this.#files.get(path)?.();
      this.#cache.set(path, bytes && decodeText(bytes));
    }
    return this.#cache.get(path);
  }
}

function decodeText(bytes: Uint8Array): string {
  let encoding = "utf-8";
  if (bytes[0] === 0xff && bytes[1] === 0xfe) encoding = "utf-16le";
  else if (bytes[0] === 0xfe && bytes[1] === 0xff) encoding = "utf-16be";
  else {
    const head = String.fromCharCode(...bytes.subarray(0, 200));
    encoding = head.match(/<\?xml[^>]*encoding=["']([\w-]+)["']/)?.[1] ?? encoding;
  }
  try {
    return new TextDecoder(encoding).decode(bytes);
  } catch {
    return new TextDecoder().decode(bytes);
  }
}

/** Resolves a link inside the EPUB against the file that contains it. */
function resolvePath(from: string, href: string): { path: string; fragment: string } {
  const [file, fragment = ""] = href.split("#");
  const segments = file === "" ? from.split("/") : [...from.split("/").slice(0, -1), ...safeDecode(file).split("/")];
  const path: string[] = [];
  for (const segment of segments) {
    if (segment === "..") path.pop();
    else if (segment !== "." && segment !== "") path.push(segment);
  }
  return { path: path.join("/"), fragment: safeDecode(fragment) };
}

function safeDecode(text: string): string {
  try {
    return decodeURIComponent(text);
  } catch {
    return text;
  }
}

type TocEntry = Omit<Entry, "chapter">;

// EPUB 3: nested lists of links in <nav epub:type="toc">.
function parseNav(path: string, html: string): TocEntry[] {
  const navs = html.match(/<nav[\s>][\s\S]*?<\/nav>/g) ?? [];
  const toc = navs.find((nav) => /^<nav[^>]*:type\s*=\s*["'][^"']*\btoc\b/.test(nav)) ?? navs[0] ?? "";
  const entries: TocEntry[] = [];
  let level = 0;
  for (const [token, inner] of toc.matchAll(/<ol[\s>]|<\/ol>|<a\s[^>]*>([\s\S]*?)<\/a>/g)) {
    if (token.startsWith("<ol")) level++;
    else if (token === "</ol>") level--;
    else {
      const title = plainText(inner);
      const href = attribute(token.slice(0, token.indexOf(">") + 1), "href");
      if (title && href) entries.push({ title, level: Math.max(1, level), ...resolvePath(path, href) });
    }
  }
  return entries;
}

// EPUB 2: nested <navPoint> elements, each with its label before its link.
function parseNcx(path: string, xml: string): TocEntry[] {
  const map = xml.match(/<(?:\w+:)?navMap[\s>][\s\S]*?<\/(?:\w+:)?navMap>/)?.[0] ?? "";
  const entries: TocEntry[] = [];
  let level = 0;
  let title = "";
  const tokens = /<(?:\w+:)?navPoint[\s>]|<\/(?:\w+:)?navPoint>|<(?:\w+:)?text>([\s\S]*?)<\/(?:\w+:)?text>|<(?:\w+:)?content\s[^>]*>/g;
  for (const [token, text] of map.matchAll(tokens)) {
    if (text !== undefined) title = plainText(text);
    else if (token.startsWith("</")) level--;
    else if (/navPoint[\s>]$/.test(token)) level++;
    else {
      const src = attribute(token, "src");
      if (title && src) entries.push({ title, level: Math.max(1, level), ...resolvePath(path, src) });
    }
  }
  return entries;
}
