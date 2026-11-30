# Database migrations

Every change to the database is a numbered file in `versions/`, made with
[Alembic](https://alembic.sqlalchemy.org/). The tables are defined in `app/models.py`
(SQLAlchemy); a migration changes the database to match. The server applies any new
migrations when it starts (`app.db.migrate`), and Alembic records what has run in the
`alembic_version` table, so each runs once.

From `backend/` (with `DATABASE_URL` set, e.g. in `backend/.env`):

```powershell
# After changing app/models.py: write a migration from the difference, then read and fix it
.venv\Scripts\alembic.exe revision --autogenerate -m "add something"

# Apply new migrations by hand (the server also does this on start)
.venv\Scripts\alembic.exe upgrade head

# Where the database is, and the history
.venv\Scripts\alembic.exe current
.venv\Scripts\alembic.exe history
```

Name new files with the next number, e.g. `0004_add_something.py` (set `revision` to match).
