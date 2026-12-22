# Alembic migrations — frozen (history only)

Since ADR-041 the schema lives in **`supabase/migrations/*.sql`** (repository root). Revisions
0001–0004 here are kept as history: `20261222000100_baseline.sql` was generated from them and
verified identical (schema, privileges, RLS and policies).

Do not add revisions here (`tests/architecture` fails if you do). To change the schema:

```powershell
npx supabase migration new <name>     # repo root; write the SQL
npm run db:migrate                    # apply to the local Supabase stack
```

Update the SQLAlchemy models in `src/db/models/` in the same change;
`tests/integration/test_schema_drift.py` fails if models and migrations disagree.
