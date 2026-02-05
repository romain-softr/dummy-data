# Softr DB Seeder (LLM + Faker)

Generate a complete Softr database schema and seed it with dummy data from a single natural-language description. The schema is produced by Claude (Haiku) and the records are generated with Faker.

## Requirements

- Python 3.9+
- Softr API key
- Softr workspace ID (to create a database)
- Anthropic API key (Claude)

## Install

Create and activate a virtual environment:

```bash
python -m venv .venv
source .venv/bin/activate
```

If `python` is not found, create a shell alias (zsh):

```bash
echo 'alias python=python3' >> ~/.zshrc
source ~/.zshrc
```

On Windows (PowerShell):

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

```bash
pip install -r requirements.txt
```

## Configure

Copy `.env.dist` to `.env` (auto-loaded via `python-dotenv`) or export env vars directly:

```bash
SOFTR_API_KEY=
SOFTR_DATABASE_ID=
SOFTR_WORKSPACE_ID=
SOFTR_DATABASE_NAME=
SOFTR_DATABASE_DESCRIPTION=
SOFTR_BASE_URL=https://tables-api.softr.io/api/v1
SOFTR_RECORDS_ENDPOINT_TEMPLATE=
SOFTR_LINKED_RECORD_MODE=array
SOFTR_LINKED_RECORD_OPTION_KEY=linkedTableId
SOFTR_LINKED_RECORD_OPTION_KEYS=linkedTableId,linkedTable,linkedRecordTableId
SOFTR_ADD_RECIPROCAL_LINKS=false

ANTHROPIC_API_BASE=https://api.anthropic.com
ANTHROPIC_API_KEY=
ANTHROPIC_MODEL=claude-3-5-haiku-latest
ANTHROPIC_VERSION=2023-06-01
```

You can also point to a custom prompt file with `SYSTEM_PROMPT_FILE` (defaults to `system_prompt.md`).
You can set `LOG_LEVEL=DEBUG` to increase logging verbosity.
Set `LOG_FILE` (or pass `--log-file`) to write logs to a file.
If you want to use an existing database, set `SOFTR_DATABASE_ID` and pass `--use-existing-database`.
Set `LLM_LOG_FILE` to log each raw LLM response as JSONL (one line per attempt).
Set `LLM_JSON_DIR` to write one JSON file per response (parsed from `response_text`).
Set `LOG_FILE` to write logs to a file and `LOG_LEVEL=DEBUG` for verbose output.
You can override cost rates using `ANTHROPIC_COST_*_PER_M` env vars.

## Usage

Provide a short description of the database purpose and run the script (it will create a new database by default):

```bash
    python softr_seed.py --description "crm for a small construction firm"
```

Dry run (prints payloads, no API calls):

```bash
python softr_seed.py --description "crm for a small construction firm" --dry-run
```

From a file:

```bash
python softr_seed.py --description-file ./desc.txt
```

From stdin:

```bash
echo "equipment rental management" | python softr_seed.py
```

Use an existing database:

```bash
python softr_seed.py --description "crm for a small construction firm" --use-existing-database --database-id YOUR_DB_ID
```

Enable detailed request payload logs:

```bash
python softr_seed.py --description "crm for a small construction firm" --log-payloads
```

## Notes

- The LLM **must** return JSON only, matching the rules in `system_prompt.md`.
- Records are posted after tables are created. If the records endpoint differs in your workspace, set `SOFTR_RECORDS_ENDPOINT_TEMPLATE` or pass `--records-endpoint-template`.
- Linked fields are created as `LINKED_RECORD` when `fk->table.column` appears in column `desc`.
- `SOFTR_LINKED_RECORD_MODE` controls whether linked record values are sent as a single id or an array (default: array).
- `SOFTR_LINKED_RECORD_OPTION_KEYS` lets you try multiple option keys if Softr expects a different one.
- `SOFTR_ADD_RECIPROCAL_LINKS` controls whether reciprocal linked fields are created (default: false).
- If the API returns 400/404 for records, capture the response and adjust the endpoint or inspect payloads with `--log-payloads`.

## Files

- `softr_seed.py` — main script
- `system_prompt.md` — LLM system prompt
- `.env.dist` — environment template
- `.env` — local environment file (ignored by git)
- `requirements.txt` — dependencies
