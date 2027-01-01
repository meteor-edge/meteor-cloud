/**
 * A plain zip (stored, not compressed) made in the browser: a folder someone picked goes to the
 * server as one archive, through the same checks as an uploaded zip, and an example can be saved.
 */
export type ZipEntry = { path: string; data: Uint8Array };

const CRC_TABLE = Array.from({ length: 256 }, (_, index) => {
  let value = index;
  for (let bit = 0; bit < 8; bit += 1) value = value & 1 ? 0xedb88320 ^ (value >>> 1) : value >>> 1;
  return value >>> 0;
});

function crc32(data: Uint8Array): number {
  let crc = 0xffffffff;
  for (const byte of data) crc = CRC_TABLE[(crc ^ byte) & 0xff] ^ (crc >>> 8);
  return (crc ^ 0xffffffff) >>> 0;
}

/** Numbers as [value, bytes] pairs, little endian. */
function header(fields: [number, 2 | 4][]): Uint8Array<ArrayBuffer> {
  const out = new Uint8Array(fields.reduce((sum, [, size]) => sum + size, 0));
  const view = new DataView(out.buffer);
  let at = 0;
  for (const [value, size] of fields) {
    if (size === 2) view.setUint16(at, value, true);
    else view.setUint32(at, value, true);
    at += size;
  }
  return out;
}

export function makeZip(entries: ZipEntry[], name: string): File {
  const parts: BlobPart[] = [];
  const directory: BlobPart[] = [];
  let offset = 0;
  let directorySize = 0;
  for (const { path, data } of entries) {
    const file = new TextEncoder().encode(path);
    // Version 2.0, UTF-8 names, stored, 1 January 1980.
    const shared: [number, 2 | 4][] = [
      [20, 2],
      [0x0800, 2],
      [0, 2],
      [0, 2],
      [0x21, 2],
      [crc32(data), 4],
      [data.length, 4],
      [data.length, 4],
      [file.length, 2],
      [0, 2],
    ];
    const local = header([[0x04034b50, 4], ...shared]);
    const central = header([
      [0x02014b50, 4],
      [20, 2],
      ...shared,
      [0, 2],
      [0, 2],
      [0, 2],
      [0, 4],
      [offset, 4],
    ]);
    parts.push(local, file, new Uint8Array(data));
    directory.push(central, file);
    offset += local.length + file.length + data.length;
    directorySize += central.length + file.length;
  }
  const end = header([
    [0x06054b50, 4],
    [0, 2],
    [0, 2],
    [entries.length, 2],
    [entries.length, 2],
    [directorySize, 4],
    [offset, 4],
    [0, 2],
  ]);
  return new File([...parts, ...directory, end], name, { type: "application/zip" });
}
