# scripts

- `seed.py` — org, first admin, then the company documents in `seed_docs/` (`seed_documents.py`). Run: `docker compose exec backend python scripts/seed.py` (or `uv run python scripts/seed.py` from `backend/`).
  - `--demo-users`: also creates `user_a@example.com` and `user_b@example.com` in the seed org and `user_c@example.com` in org "Globex Corp" (they sign in with the same value as `SEED_ADMIN_PASSWORD`).
  - `--reset`: first deletes the Pinecone namespaces (knowledge base and personal) of the seed org and "Globex Corp", then their database rows (refused when `APP_ENV=production`). Stored files stay on the volume. If a namespace delete fails nothing is removed; re-run `--reset`.
  - Documents step: creates the Pinecone index if it is missing (3072 dims, cosine), then ingests every file in `seed_docs/` through the ingestion service and waits for each to settle. `HR_Leave_Policy_v1.pdf` goes up first and `HR_Leave_Policy_v2.pdf` replaces it (both are stored as `HR_Leave_Policy_v2.pdf`). It prints a table of every file.
  - `Scanned_Notice.pdf` is expected to fail with the scanned-PDF message; the table shows `failed (expected)` and the exit code stays 0.
  - Exit code 1 and a `seed: <file> failed: <reason>` line on stderr when any other file fails; re-running retries it.
  - Re-running is safe: a file whose content hash is already in the knowledge base is skipped (no embedding calls, no new rows).
- `run_eval.py` — evaluation set runner (phase 3/5)
