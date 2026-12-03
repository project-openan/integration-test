// One-shot backfill of the Automated Test column (col 13) in the openan-portal
// case CSV, per docs/templates/testcases-template-fields.md (field 13) and the
// e2e/workflow-engine-sdk precedent: <repo-root-relative test file>::<test id>.
// Minimal CSV parse/serialize preserving quoting and CRLF style.
import fs from 'node:fs';

const csvPath = 'docs/plans/26-winter/testcases-openan-portal.csv';
const base = 'e2e-frontend/openan-portal/';
const specs = {
  'portal-shell': 'test-portal-shell.spec.ts',
  'subapp-mount': 'test-subapp-mount.spec.ts',
  'plugin-registry': 'test-plugin-registry.spec.ts',
};

function parseCsv(text) {
  const rows = [];
  let row = [];
  let field = '';
  let inQuotes = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (inQuotes) {
      if (ch === '"') {
        if (text[i + 1] === '"') { field += '"'; i++; }
        else inQuotes = false;
      } else field += ch;
    } else if (ch === '"') {
      inQuotes = true;
    } else if (ch === ',') {
      row.push(field); field = '';
    } else if (ch === '\n') {
      row.push(field); rows.push(row); row = []; field = '';
    } else if (ch === '\r') {
      // keep \r inside unquoted content? None expected outside quotes.
    } else {
      field += ch;
    }
  }
  if (field.length > 0 || row.length > 0) { row.push(field); rows.push(row); }
  return rows;
}

function serializeCsv(rows) {
  const quote = (v) => (/[",\n]/.test(v) ? `"${v.replace(/"/g, '""')}"` : v);
  return rows.map((row) => row.map(quote).join(',')).join('\r\n') + '\r\n';
}

const text = fs.readFileSync(csvPath, 'utf8');
const rows = parseCsv(text);
const header = rows[0];
if (header[12] !== 'Automated Test') throw new Error(`Unexpected header col 13: ${header[12]}`);

let backfilled = 0;
for (const row of rows.slice(1)) {
  const caseId = row[2]?.replace(/^\[|\]$/g, '');
  if (!caseId) continue;
  const m = /^FIT-openan-portal-(portal-shell|subapp-mount|plugin-registry)-(\d{3})$/.exec(caseId);
  if (!m) throw new Error(`Unrecognized Case ID: ${caseId}`);
  const ref = `${base}${specs[m[1]]}::${caseId}`;
  if (row[12] && row[12] !== ref) throw new Error(`Col 13 already filled differently for ${caseId}: ${row[12]}`);
  row[12] = ref;
  backfilled++;
}

fs.writeFileSync(csvPath, serializeCsv(rows), 'utf8');
console.log(`Backfilled ${backfilled} rows into ${csvPath}`);
