# Manufacturing GPT

A Streamlit-in-Snowflake (SiS) application that lets you upload P&ID (Piping & Instrumentation Diagrams) and chat with them using Snowflake Cortex AI.

## Features

- **Upload P&ID diagrams** (PNG, JPG, PDF) to a Snowflake internal stage
- **AI-powered extraction** using OCR (`AI_PARSE_DOCUMENT`) + vision (`pixtral-large`)
- **Conversational Q&A** powered by `llama4-maverick` via Snowflake Cortex
- **10 suggested questions** across 5 categories: Equipment, Safety, Instrumentation, Process Flow, Maintenance
- **Runs on SPCS** (Snowpark Container Services) with container runtime

## Architecture

```
┌─────────────────────────────────────────────────┐
│  Streamlit App (SPCS Container Runtime)         │
│  ├── streamlit_app.py (SiS entry point)         │
│  └── pyproject.toml (dependencies)              │
├─────────────────────────────────────────────────┤
│  Snowflake Cortex AI                            │
│  ├── AI_PARSE_DOCUMENT (OCR)                    │
│  ├── AI_COMPLETE + pixtral-large (vision)       │
│  └── COMPLETE + llama4-maverick (chat)          │
├─────────────────────────────────────────────────┤
│  Snowflake Storage                              │
│  ├── DIAGRAMS_STAGE (internal stage)            │
│  └── DIAGRAMS table (metadata + extracted text) │
└─────────────────────────────────────────────────┘
```

## Prerequisites

- Snowflake account with Cortex AI enabled
- `ACCOUNTADMIN` role (for creating EAI and compute pool access)
- Snowflake CLI (`snow`) v3.14.0+ or use `uvx --from snowflake-cli`

## Setup

### 1. Run the setup SQL

Execute `setup.sql` in your Snowflake account to create the database, stage, table, and external access integration:

```sql
-- Run in Snowsight or via SnowCLI
!source setup.sql
```

### 2. Configure Snowflake CLI connection

Ensure your `~/.snowflake/connections.toml` has a connection configured:

```toml
[my_connection]
account = "YOUR_ACCOUNT"
user = "YOUR_USER"
authenticator = "SNOWFLAKE_JWT"
private_key_file = "/path/to/rsa_key.p8"
role = "ACCOUNTADMIN"
```

### 3. Update `snowflake.yml`

Edit `snowflake.yml` to match your account settings:
- `query_warehouse`: Your warehouse name
- `compute_pool`: Your compute pool (or use `SYSTEM_COMPUTE_POOL_CPU`)
- `identifier.database` / `identifier.schema`: Where to deploy

### 4. Deploy to SPCS

```bash
snow streamlit deploy manufacturing_gpt --connection YOUR_CONNECTION --replace --prune
```

Or with `uvx` if your CLI version is below 3.14.0:

```bash
uvx --from snowflake-cli snow streamlit deploy manufacturing_gpt --connection YOUR_CONNECTION --replace --prune
```

## Running Locally

For local development/testing:

```bash
pip install streamlit snowflake-snowpark-python snowflake-connector-python
streamlit run manufacturing_gpt_local.py
```

This uses `Session.builder.config("connection_name", ...)` to authenticate via your local `connections.toml`.

## File Structure

```
├── streamlit_app.py            # SiS entry point (uses st.connection("snowflake"))
├── manufacturing_gpt_local.py  # Local dev version (uses Session.builder)
├── snowflake.yml               # Snowflake CLI deployment config
├── pyproject.toml              # Python dependencies for container runtime
├── setup.sql                   # One-time Snowflake setup script
└── README.md
```

## Key Configuration

| Setting | Value |
|---------|-------|
| Chat Model | `llama4-maverick` |
| Vision Model | `pixtral-large` |
| Runtime | `SYSTEM$ST_CONTAINER_RUNTIME_PY3_11` |
| Compute Pool | `SYSTEM_COMPUTE_POOL_CPU` |

## Troubleshooting

**"Failed to get the version of the Streamlit library"**
- Ensure `pyproject.toml` lists `streamlit>=1.48.0` in dependencies
- Ensure `PYPI_ACCESS_INTEGRATION` is configured and listed in `snowflake.yml`

**Container caches old error state after fix**
- Drop and redeploy: `DROP STREAMLIT IF EXISTS DB.SCHEMA.APP_NAME;` then deploy again

**Stale files on stage**
- Use `--prune` flag when deploying to remove old artifacts
