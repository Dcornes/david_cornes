"""Copy the GPX ski days (the gpx_days table) from the dev database to the prod database.

The rows are copied as they are: the analysed results (resort, lift rides, laps, runs skied, the
packed heat grid and the date), never the GPX files or GPS points. Both databases must be on the
same migration, so deploy first: Render brings prod up to date when the new code starts.

Reads DATABASE_URL_DEV and DATABASE_URL_PROD from backend/.env. From backend/:

    .venv/Scripts/python scripts/copy_gpx_days_to_prod.py          # shows what would change
    .venv/Scripts/python scripts/copy_gpx_days_to_prod.py --write  # copies

Adds new days and replaces changed ones (by file hash). Days only in prod are left alone (listed).
"""

import argparse
import os
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv

BACKEND = Path(__file__).resolve().parents[1]
COLUMNS = "file_hash, file_name, resort, start_date, rides, laps, runs, heat, points, analysed_at"
UPSERT = f"""
INSERT INTO gpx_days ({COLUMNS}) VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s, %s, %s)
ON CONFLICT (file_hash) DO UPDATE SET file_name = EXCLUDED.file_name, resort = EXCLUDED.resort,
    start_date = EXCLUDED.start_date, rides = EXCLUDED.rides, laps = EXCLUDED.laps, runs = EXCLUDED.runs,
    heat = EXCLUDED.heat, points = EXCLUDED.points, analysed_at = EXCLUDED.analysed_at
"""
# jsonb as text, so it's copied without being reparsed in Python.
SELECT = ("SELECT file_hash, file_name, resort, start_date, rides::text, laps::text, runs::text, heat, points, "
          "analysed_at FROM gpx_days ORDER BY start_date, file_hash")


def version(connection) -> str | None:
    row = connection.execute("SELECT version_num FROM alembic_version").fetchone()
    return row[0] if row else None


def rows(connection) -> dict[str, tuple]:
    return {row[0]: tuple(bytes(v) if isinstance(v, memoryview) else v for v in row)
            for row in connection.execute(SELECT)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--write", action="store_true", help="copy the days (otherwise, only show what would change)")
    args = parser.parse_args()
    load_dotenv(BACKEND / ".env")
    dev_url = os.environ.get("DATABASE_URL_DEV", "").strip()
    prod_url = os.environ.get("DATABASE_URL_PROD", "").strip()
    if not dev_url or not prod_url:
        print("Set DATABASE_URL_DEV and DATABASE_URL_PROD in backend/.env first.")
        return 1
    if dev_url == prod_url:
        print("DATABASE_URL_DEV and DATABASE_URL_PROD are the same database: nothing to copy.")
        return 1

    with psycopg.connect(dev_url, connect_timeout=15) as dev, psycopg.connect(prod_url, connect_timeout=15) as prod:
        dev_version, prod_version = version(dev), version(prod)
        if dev_version != prod_version:
            print(f"The databases are on different migrations (dev {dev_version}, prod {prod_version}). "
                  "Deploy the code with the newest migration first; Render brings prod up to date when it starts.")
            return 1
        source, target = rows(dev), rows(prod)

        new = [k for k in source if k not in target]
        changed = [k for k in source if k in target and source[k] != target[k]]
        only_prod = [k for k in target if k not in source]
        print(f"Migration {dev_version}. Dev: {len(source)} days; prod: {len(target)} days.")
        print(f"  {len(new)} new, {len(changed)} changed, {len(source) - len(new) - len(changed)} already the same.")
        if only_prod:
            print(f"  {len(only_prod)} only in prod (left alone): " + ", ".join(target[k][1] for k in only_prod[:10]))

        todo = new + changed
        if not todo:
            print("Nothing to copy.")
            return 0
        if not args.write:
            print("Nothing was written. Run again with --write to copy them.")
            return 0
        with prod.transaction(), prod.cursor() as cursor:
            cursor.executemany(UPSERT, [source[k] for k in todo])
        print(f"Copied {len(todo)} days to prod.")
        after = rows(prod)
        missing = [k for k in source if after.get(k) != source[k]]
        print("Checked: prod has every dev day, unchanged." if not missing
              else f"Warning: {len(missing)} days in prod don't match dev after copying.")
        return 0 if not missing else 1


if __name__ == "__main__":
    sys.exit(main())
