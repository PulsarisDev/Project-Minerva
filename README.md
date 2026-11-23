# Minerva

Deterministic Wolfram worker for the first version. It checks calculations. It does not read manuscripts or call a language model.

## License

Put the Wolfram `mathpass` file in `license/` at the repository root. That directory is gitignored. The root `.env` points Compose at it:

```bash
cp .env.example .env
# WOLFRAM_LICENSE_DIR=/absolute/path/to/Minerva/license
```

## Run

```bash
docker compose --env-file .env -f deploy/docker-compose.yml up -d --build
cd backend
uv sync
uv run pytest
uv run uvicorn minerva.api:app --factory --host 127.0.0.1 --port 8000
```

Postgres data stays in the `minerva_pgdata` volume. Tests use the `minerva_test` database and a private schema per test.

The kernel pool listens on `127.0.0.1:8088`. Pool size defaults to 2.
