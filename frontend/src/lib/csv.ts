/**
 * Spreadsheet-safe CSV building, shared by every "download as CSV" button.
 *
 * Free text in an export (an exit detail, an exchange warning, an order reference) is data we do
 * not control, and Excel, LibreOffice and Google Sheets all evaluate a cell that *starts* with
 * `=`, `+`, `-`, `@`, a tab or a carriage return as a formula ("CSV injection"). Such text cells are
 * prefixed with `'` so they open as plain text (OWASP's recommendation).
 *
 * Finite numbers are written as they are: a number can never be a formula, and quoting `-12.5`
 * would turn a P&L column into text a spreadsheet can no longer sum.
 */

const FORMULA_PREFIX = /^[=+\-@\t\r]/;

/** One CSV field: formula-neutralised, newline-flattened and quoted when it needs to be. */
export function csvCell(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "number") return Number.isFinite(value) ? String(value) : "";
  let text = String(value);
  // Neutralise before flattening newlines, so a leading "\r" is still seen as a formula prefix.
  if (FORMULA_PREFIX.test(text)) text = `'${text}`;
  text = text.replace(/\r\n|\r|\n/g, " | ");
  return /[",]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

/** A whole CSV document: one header line, then one line per row. */
export function toCsv(header: readonly string[], rows: readonly (readonly unknown[])[]): string {
  return [header, ...rows].map((row) => row.map(csvCell).join(",")).join("\n");
}

/** Hands a CSV document to the browser as a file download. */
export function downloadCsv(csv: string, filename: string): void {
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
