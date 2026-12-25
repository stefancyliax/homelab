import { inflateSync } from "fflate";

const KEPT_BYTES = 16_000_000; // end of the file held in memory during the first download
const MAX_ENTRY_BYTES = 20_000_000; // one unpacked file

type Entry = { name: string; method: number; packed: number; size: number; start: number; end: number };

/**
 * Reads selected files of a ZIP that may be larger than an app worker's memory.
 * The index at the end of a ZIP says where each file is, so this keeps the end of
 * the download, and downloads a second time only when wanted files came before it.
 */
export async function readZip(
  download: () => Promise<ReadableStream<Uint8Array>>,
  wanted: (name: string) => boolean,
): Promise<Map<string, () => Uint8Array>> {
  const tail = await readTail(await download());
  const entries = readIndex(tail.bytes, tail.offset).filter((entry) => wanted(entry.name));
  const early = entries.filter((entry) => entry.start < tail.offset);
  const regions = early.length > 0 ? await readRegions(await download(), early) : new Map<Entry, Uint8Array>();
  return new Map(
    entries.map((entry) => {
      const region = regions.get(entry) ?? tail.bytes.subarray(entry.start - tail.offset, entry.end - tail.offset);
      return [entry.name, () => unpack(entry, region)];
    }),
  );
}

async function readTail(stream: ReadableStream<Uint8Array>): Promise<{ bytes: Uint8Array; offset: number }> {
  const chunks: Uint8Array[] = [];
  let kept = 0;
  let offset = 0;
  await eachChunk(stream, (chunk) => {
    chunks.push(chunk);
    kept += chunk.length;
    while (kept - chunks[0].length >= KEPT_BYTES) {
      const dropped = chunks.shift()!.length;
      kept -= dropped;
      offset += dropped;
    }
  });
  const bytes = new Uint8Array(kept);
  let at = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, at);
    at += chunk.length;
  }
  return { bytes, offset };
}

function readIndex(bytes: Uint8Array, offset: number): Entry[] {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.length);
  let footer = bytes.length - 22;
  while (footer >= 0 && view.getUint32(footer, true) !== 0x06054b50) footer--;
  if (footer < 0) throw new Error("This file is not a complete EPUB.");

  const indexStart = footer - view.getUint32(footer + 12, true);
  // Offsets are relative to the ZIP's start, which some tools put after other data.
  const shift = offset + indexStart - view.getUint32(footer + 16, true);
  const entries: Entry[] = [];
  for (let at = indexStart; at >= 0 && at < footer && view.getUint32(at, true) === 0x02014b50; ) {
    const nameLength = view.getUint16(at + 28, true);
    entries.push({
      name: new TextDecoder().decode(bytes.subarray(at + 46, at + 46 + nameLength)),
      method: view.getUint16(at + 10, true),
      packed: view.getUint32(at + 20, true),
      size: view.getUint32(at + 24, true),
      start: view.getUint32(at + 42, true) + shift,
      end: offset + indexStart,
    });
    at += 46 + nameLength + view.getUint16(at + 30, true) + view.getUint16(at + 32, true);
  }
  if (entries.length !== view.getUint16(footer + 10, true)) throw new Error("This EPUB has a damaged file index.");

  entries.sort((a, b) => a.start - b.start);
  for (let i = 0; i + 1 < entries.length; i++) entries[i].end = entries[i + 1].start;
  return entries;
}

async function readRegions(stream: ReadableStream<Uint8Array>, entries: Entry[]): Promise<Map<Entry, Uint8Array>> {
  const regions = new Map(entries.map((entry) => [entry, new Uint8Array(entry.end - entry.start)]));
  let offset = 0;
  let next = 0; // entries are sorted, so finished ones are never looked at again
  await eachChunk(stream, (chunk) => {
    const chunkEnd = offset + chunk.length;
    while (next < entries.length && entries[next].end <= offset) next++;
    for (let i = next; i < entries.length && entries[i].start < chunkEnd; i++) {
      const { start, end } = entries[i];
      const from = Math.max(start, offset);
      regions.get(entries[i])!.set(chunk.subarray(from - offset, Math.min(end, chunkEnd) - offset), from - start);
    }
    offset = chunkEnd;
  });
  return regions;
}

function unpack({ method, packed, size }: Entry, region: Uint8Array): Uint8Array {
  const view = new DataView(region.buffer, region.byteOffset, region.length);
  if (region.length < 30 || view.getUint32(0, true) !== 0x04034b50) throw new Error("This EPUB is damaged.");
  if (size > MAX_ENTRY_BYTES) throw new Error("A chapter file in this EPUB is too large to read.");
  const start = 30 + view.getUint16(26, true) + view.getUint16(28, true);
  const data = region.subarray(start, start + packed);
  if (method === 0) return data;
  if (method === 8) return inflateSync(data, { out: new Uint8Array(size) });
  throw new Error("This EPUB uses an unsupported compression.");
}

async function eachChunk(stream: ReadableStream<Uint8Array>, use: (chunk: Uint8Array) => void): Promise<void> {
  const reader = stream.getReader();
  for (let next = await reader.read(); !next.done; next = await reader.read()) {
    if (next.value.length > 0) use(next.value);
  }
}
