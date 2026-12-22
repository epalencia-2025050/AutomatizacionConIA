import json
import sqlite3
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS runs(
 id TEXT PRIMARY KEY, started TEXT, event TEXT, state TEXT, report TEXT);
CREATE TABLE IF NOT EXISTS invoices(
 uuid TEXT PRIMARY KEY, vendor TEXT, series TEXT, serial TEXT,
 digest TEXT UNIQUE, path TEXT, document TEXT, state TEXT, move INTEGER,
 reserved INTEGER DEFAULT 0, confirmed TEXT, UNIQUE(vendor, series, serial));
CREATE TABLE IF NOT EXISTS review(
 uuid TEXT REFERENCES invoices, line INTEGER, vendor TEXT, description TEXT,
 reason TEXT, product INTEGER, PRIMARY KEY(uuid,line));
CREATE TABLE IF NOT EXISTS aliases(
 vendor TEXT, description TEXT, product INTEGER, PRIMARY KEY(vendor,description));
CREATE TABLE IF NOT EXISTS audit(
 time TEXT DEFAULT CURRENT_TIMESTAMP, role TEXT, action TEXT, reference TEXT);
CREATE TABLE IF NOT EXISTS invoice_history(
 line_id INTEGER PRIMARY KEY, move_id INTEGER, move_name TEXT, date TEXT,
 move_type TEXT DEFAULT 'in_invoice',
 vendor_nit TEXT, vendor_name TEXT, description TEXT, description_norm TEXT,
 product_id INTEGER, product_name TEXT, account_id INTEGER,
 account_code TEXT, account_name TEXT);
CREATE INDEX IF NOT EXISTS idx_history_vendor_desc
 ON invoice_history(move_type, vendor_nit, description_norm);
"""


@contextmanager
def database(company):
    company.folder.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(company.folder / "agent.db", isolation_level=None, timeout=5)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(SCHEMA)
        cols = {r[1] for r in db.execute("PRAGMA table_info(invoice_history)").fetchall()}
        if "move_type" not in cols:
            db.execute("ALTER TABLE invoice_history ADD COLUMN move_type TEXT DEFAULT 'in_invoice'")
        identity = json.dumps([company.nit, company.url, company.database, company.company_id])
        db.execute("INSERT OR IGNORE INTO meta VALUES('identity',?)", (identity,))
        previous = json.dumps([company.nit, company.url, company.database, None])
        if company.company_id and get(db, "identity") == previous and not db.execute(
                "SELECT 1 FROM invoices WHERE reserved=1 OR move IS NOT NULL LIMIT 1").fetchone():
            db.execute("UPDATE meta SET v=? WHERE k='identity' AND v=?", (identity, previous))
        if get(db, "identity") != identity:
            raise PermissionError
        yield db
    finally:
        db.close()


def get(db, key):
    row = db.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
    return row[0] if row else None


def save(db, key, value):
    db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (key, str(value)))


def audit(db, role, action, reference):
    db.execute("INSERT INTO audit(role,action,reference) VALUES(?,?,?)", (role, action, reference))
