# scripts

- `seed.py` — org, first admin, demo docs (phase 1/2). Run: `docker compose exec backend python scripts/seed.py` (or `uv run python scripts/seed.py` from `backend/`).
  - `--demo-users`: also creates `user_a@example.com` and `user_b@example.com` in the seed org and `user_c@example.com` in org "Globex Corp" (they sign in with the same value as `SEED_ADMIN_PASSWORD`).
  - `--reset`: first deletes the database rows of the seed org and "Globex Corp" (refused when `APP_ENV=production`).
- `run_eval.py` — evaluation set runner (phase 3/5)
