# Manufacturing GPT

An AI-powered engineering document assistant built on **Snowflake Cortex AI**. Upload P&IDs, PFDs, datasheets, equipment drawings, and SOPs — then ask questions, extract structured data, and export asset registers to Excel. All processing runs inside Snowflake; no data leaves your account.

## Features

- **Upload** P&IDs, PFDs, datasheets, equipment drawings, SOPs (PNG, JPG, PDF)
- **AI_EXTRACT** across 9 asset categories + 3 relationship types
- **Cortex Search** for scalable retrieval (only relevant chunks, not full context)
- **Cortex Agent** with source-cited responses
- **Excel export** with styled sheets per category and duplicate tag highlighting
- **Multi-turn chat** with conversation history folding
- **Data sovereignty** — all processing inside Snowflake, no data egress

---

## Architecture

```
┌──────────────────────────────────────────────────────────────────────────────┐
│                        SNOWFLAKE ACCOUNT                                     │
│                                                                              │
│  ┌─────────────────────────────────────────────────────────────────────┐     │
│  │  Streamlit in Snowflake (SPCS Container Runtime)                    │     │
│  │  ├── streamlit_app.py             (SiS entry point)                 │     │
│  │  ├── pyproject.toml               (openpyxl, snowpark, streamlit)   │     │
│  │  └── PYPI_ACCESS_INTEGRATION      (downloads packages at runtime)   │     │
│  └────────────────┬────────────────────────────────────────────────────┘     │
│                   │                                                          │
│  ┌────────────────▼────────────────────────────────────────────────────┐     │
│  │  Upload Pipeline (per document)                                     │     │
│  │                                                                     │     │
│  │  1. PUT original file → @DIAGRAMS_STAGE                             │     │
│  │  2. Prepare pages: images as-is; PDFs per page (scan image or       │     │
│  │     200-DPI render) + text layer; resolution check                  │     │
│  │  3. Deep scan: 3×3 overlapping upscaled tiles → @stage/_work/       │     │
│  │  4. In parallel per page:                                           │     │
│  │     AI_EXTRACT × 9 categories + relationships (page + each tile)    │     │
│  │     AI_COMPLETE + llama4-maverick → visual layout description       │     │
│  │     AI_PARSE_DOCUMENT OCR (only if no PDF text layer)               │     │
│  │  5. Merge + de-duplicate → EXTRACTED_FIELDS / RELATIONSHIPS         │     │
│  │  6. INSERT → DIAGRAMS table      → triggers Cortex Search indexing  │     │
│  └─────────────────────────────────────────────────────────────────────┘     │
│                                                                              │
│  ┌─────────────────────────────────────────────────────────────────────┐     │
│  │  Query Pipeline (per question)                                      │     │
│  │                                                                     │     │
│  │  User Question                                                      │     │
│  │       │                                                             │     │
│  │       ▼                                                             │     │
│  │  DATA_AGENT_RUN (parameterized SQL)                                 │     │
│  │       │                                                             │     │
│  │       ├── Cortex Search (DIAGRAMS_SEARCH)                           │     │
│  │       │   └── snowflake-arctic-embed-m-v1.5 (embeddings)            │     │
│  │       │                                                             │     │
│  │       └── LLM Orchestration (auto-selected model)                   │     │
│  │            └── Generates source-cited response                      │     │
│  │                                                                     │     │
│  │  Follow-up: conversation history folded into single payload         │     │
│  │  (DATA_AGENT_RUN requires exactly 1 user message)                   │     │
│  └─────────────────────────────────────────────────────────────────────┘     │
│                                                                              │
│  ┌─────────────────────────────────────────────────────────────────────┐     │
│  │  Storage Layer                                                      │     │
│  │                                                                     │     │
│  │  DIAGRAMS_STAGE          Internal stage, SSE encrypted              │     │
│  │  DIAGRAMS table          10 columns (see schema below)              │     │
│  │  DIAGRAMS_SEARCH         Cortex Search Service (incremental)        │     │
│  │  MANUFACTURING_GPT_AGENT Cortex Agent with search tool              │     │
│  └─────────────────────────────────────────────────────────────────────┘     │
│                                                                              │
│  Data Sovereignty: ALL processing runs inside Snowflake.                     │
│  No data leaves your account boundary.                                       │
└──────────────────────────────────────────────────────────────────────────────┘
```

### Table Schema (DIAGRAMS)

| Column | Type | Description |
|--------|------|-------------|
| ID | VARCHAR (PK) | Auto-generated UUID |
| FILENAME | VARCHAR | Sanitized upload filename |
| FILE_TYPE | VARCHAR | `image` or `pdf` |
| STAGE_PATH | VARCHAR | `@DIAGRAMS_STAGE/filename` |
| EXTRACTED_CONTENT | VARCHAR | Extracted tags/relationships summary + OCR text + vision description (indexed by Cortex Search) |
| DESCRIPTION | VARCHAR | AI-generated summary |
| UPLOADED_AT | TIMESTAMP_NTZ | Auto-set on insert |
| EXTRACTED_FIELDS | VARIANT | 9-category structured extraction (v2+) |
| RELATIONSHIPS | VARIANT | Control loops, process connections (v3) |
| DOCUMENT_TYPE | VARCHAR | P&ID, PFD, Datasheet, Equipment Drawing, SOP |

### AI_EXTRACT Categories (9 asset types)

| Category | What it extracts |
|----------|-----------------|
| Equipment | Vessels, pumps, exchangers with tag numbers |
| Instruments-Sensors | Transmitters, gauges with measured variables |
| Controllers | PID controllers with controlled variables |
| Control Valves | Valves with type and fail position |
| Manual Valves | Block/isolation valves with line numbers |
| Pipelines | Line numbers, sizes, specs, services |
| Motors | Motors with driven equipment |
| Alarms & Interlocks | Trips, alarms with setpoints and actions |
| Process Streams | Stream IDs, descriptions, conditions |

### Relationship Extraction (3 types)

| Type | What it maps |
|------|-------------|
| Control Loops | Sensor -> Controller -> Final Element chains |
| Process Connections | Equipment-to-equipment with line number and service |
| Process Flow Path | Ordered equipment list from inlet to outlet |

### Cortex AI Models Used

| Function / Model | Purpose |
|-------|---------|
| AI_PARSE_DOCUMENT | OCR text from images and PDFs (Snowflake-managed model) |
| AI_COMPLETE + llama4-maverick | Visual layout description of image uploads (`VISION_MODEL`) |
| AI_EXTRACT | 9 asset categories + 3 relationship types (Snowflake-managed model) |
| Cortex Agent (`orchestration: auto`) | Chat answers; Snowflake selects the model |
| snowflake-arctic-embed-m-v1.5 | Embeddings (managed by Cortex Search) |

To try a different vision model, change `VISION_MODEL` near the top of the app file.

---

## Prerequisites

- Snowflake account with **Cortex AI** enabled
- `ACCOUNTADMIN` role
- Python 3.11+ (for local development)
- Snowflake CLI (`snow`) or `connections.toml` configured

---

## Deployment

### Option A: Streamlit in Snowflake (Production)

#### Step 1: Run the setup SQL

Open a Snowsight worksheet and execute `setup.sql`:

```sql
-- Creates: database, stage, table (10 columns), search service,
-- agent, external access integration, network rule
-- See setup.sql for full script
```

This creates all Snowflake objects. Run it once per account.

#### Step 2: Upload app files to a stage

```sql
-- Create a stage for the Streamlit app code
CREATE STAGE IF NOT EXISTS MANUFACTURING_GPT.PUBLIC.STREAMLIT_STAGE
  DIRECTORY = (ENABLE = TRUE)
  ENCRYPTION = (TYPE = 'SNOWFLAKE_SSE');
```

Upload the files (via Snowpark, SnowSQL, or Snowsight UI):
```python
# Using Snowpark (Python)
from snowflake.snowpark import Session
session = Session.builder.config("connection_name", "YOUR_CONNECTION").create()
session.file.put("streamlit_app.py", "@MANUFACTURING_GPT.PUBLIC.STREAMLIT_STAGE", auto_compress=False, overwrite=True)
session.file.put("pyproject.toml", "@MANUFACTURING_GPT.PUBLIC.STREAMLIT_STAGE", auto_compress=False, overwrite=True)
```

#### Step 3: Create the Streamlit app

```sql
CREATE STREAMLIT MANUFACTURING_GPT.PUBLIC.MANUFACTURING_GPT
  FROM @MANUFACTURING_GPT.PUBLIC.STREAMLIT_STAGE
  MAIN_FILE = 'streamlit_app.py'
  QUERY_WAREHOUSE = 'SNOW_INTELLIGENCE_DEMO_WH'
  RUNTIME_NAME = 'SYSTEM$ST_CONTAINER_RUNTIME_PY3_11'
  COMPUTE_POOL = 'SYSTEM_COMPUTE_POOL_CPU'
  EXTERNAL_ACCESS_INTEGRATIONS = (PYPI_ACCESS_INTEGRATION)
  TITLE = 'Manufacturing GPT v3';
```

#### Step 4: Open the app

Navigate to **Snowsight > Projects > Streamlit > MANUFACTURING_GPT** and open it. The container takes ~60 seconds to provision on first load.

#### Redeploying after code changes

```sql
-- Upload updated files to stage, then:
DROP STREAMLIT IF EXISTS MANUFACTURING_GPT.PUBLIC.MANUFACTURING_GPT;
-- Re-run the CREATE STREAMLIT statement from Step 3
```

### Option B: Local Development

```bash
# Install dependencies
pip install streamlit snowflake-snowpark-python snowflake-connector-python openpyxl pymupdf pillow

# Ensure your connection is configured in ~/.snowflake/connections.toml
# Then edit manufacturing_gpt_local.py line 117 with your connection name

# Run the app
streamlit run manufacturing_gpt_local.py --server.port 8503
```

The local version uses `Session.builder.config("connection_name", "YOUR_CONNECTION").create()` instead of `st.connection("snowflake").session()`.

---

## File Structure

```
manufacturing-gpt-repo/
├── streamlit_app.py                    # SiS entry point (uses st.connection)
├── manufacturing_gpt_local.py          # Local dev version (uses Session.builder)
├── setup.sql                           # Full Snowflake setup (all objects)
├── snowflake.yml                       # Snow CLI deployment config
├── pyproject.toml                      # Python dependencies (openpyxl, snowpark, streamlit)
├── manufacturing_gpt_architecture.html # Interactive architecture diagram
├── .gitignore
└── README.md
```

---

## User Stories (v3)

| ID | Story | Implementation |
|----|-------|---------------|
| US-01 | **Asset Register** — Extract all equipment, instruments, valves, piping into structured categories | AI_EXTRACT × 9 categories → EXTRACTED_FIELDS VARIANT |
| US-02 | **Control Loop Tracing** — Map sensor → controller → final element chains | AI_EXTRACT relationships → RELATIONSHIPS VARIANT |
| US-03 | **Structured Export** — Export all extracted data to Excel with styled sheets | openpyxl: 9 asset sheets + 2 relationship sheets, duplicate highlighting |
| US-04 | **Process Flow** — Trace equipment connections and flow paths | Relationship extraction + agent Q&A with source citations |
| US-05 | **Cross-Diagram Comparison** — Detect duplicate tags across multiple drawings | Yellow highlight in Excel export when same tag appears in multiple documents |

---

## Cost Estimate

### Per Upload (per page)

| Operation | Function / Model | Calls (deep scan on / off) |
|-----------|-------|------|
| 9 asset categories | AI_EXTRACT | 10 / 1 (page + 9 tiles) |
| Relationships | AI_EXTRACT | 10 / 1 |
| Vision description | AI_COMPLETE + llama4-maverick | 1 |
| OCR (skipped when the PDF has a text layer) | AI_PARSE_DOCUMENT | 0-1 |

Deep scan is a toggle on the upload form (default on); a page takes ~30-40 s either way because calls run in parallel. Actual credits depend on page count and token volume; see the Snowflake Service Consumption Table for current rates, and `SNOWFLAKE.ACCOUNT_USAGE.CORTEX_FUNCTIONS_USAGE_HISTORY` for measured usage.

### Per Question

| Turn | Est. Credits | Notes |
|------|-------------|-------|
| Turn 1 (first question) | ~0.02 | Search + LLM |
| Turn 2 (follow-up) | ~0.03 | Includes Turn 1 history |
| Turn 3 | ~0.04 | Includes Turn 1+2 history |
| Excel Export | 0 | Reads pre-extracted data, no AI calls |

### Cost Controls

```sql
-- Hard monthly cap on Cortex AI credits (account-level)
ALTER ACCOUNT SET CORTEX_CREDITS_QUOTA = 100;

-- Per-user cap
ALTER USER my_user SET CORTEX_CREDITS_QUOTA = 50;

-- Reduce search indexing cost (default is 1 minute)
ALTER CORTEX SEARCH SERVICE MANUFACTURING_GPT.PUBLIC.DIAGRAMS_SEARCH
  SET TARGET_LAG = '1 hour';
```

---

## Key Technical Decisions

### Parameterized SQL (Critical Fix)

All Cortex AI function calls use parameterized queries to avoid SQL parsing errors:

```python
# WRONG — breaks when payload contains quotes, backticks, newlines
sql = f"SELECT DATA_AGENT_RUN('{agent_name}', '{payload}', TRUE)"

# CORRECT — payload bypasses SQL parser as a bind variable
sql = "SELECT SNOWFLAKE.CORTEX.DATA_AGENT_RUN(?, ?, TRUE) AS response"
session.sql(sql, params=[agent_name, payload]).collect()
```

This is essential for follow-up questions where the payload includes the agent's previous response (which contains markdown formatting, special characters, etc.).

### Multi-Turn Conversation

`DATA_AGENT_RUN` requires exactly one user message. Multi-turn is achieved by folding the full conversation history into a single message:

```python
context_parts = ["Here is our conversation so far:"]
for msg in history:
    role = "User" if msg["role"] == "user" else "Assistant"
    context_parts.append(f"{role}: {msg['content']}")
context_parts.append(f"\nNow answer this follow-up question: {current_question}")
full_text = "\n".join(context_parts)
```

Payload grows linearly per turn. By turn 5-6, expect 5,000-10,000+ tokens.

### Grounded Extraction

`AI_EXTRACT` prompts contain **no example tags**. Earlier prompts included examples such as `P-101` or `FT-101 → FIC-101 → FV-101`, and the model copied them into its output (e.g. `PAHH-301 … PAHH-330`) instead of reading the drawing. Each prompt now asks only for tags printed on the drawing and to answer `None` otherwise. Results are normalized before saving: values are split on `;`, `None` is dropped, and duplicates are removed, which also collapses runaway repetition.

The clean extracted tags are also prepended to `EXTRACTED_CONTENT`, so Cortex Search and the agent can see them. OCR text from low-resolution drawings is often garbled, so OCR output with fewer than 15 real words is discarded.

### Page Preparation and Deep Scan

Measured on a synthetic P&ID with 49 known items (all 9 categories + control loops) and on a real 949 × 772 px scanned P&ID PDF:

| Finding | Evidence | Design decision |
|---|---|---|
| `AI_EXTRACT` on a scanned PDF misses most content | Same page: 6 items from the PDF vs 37 from its embedded image | PDFs are split into page images before extraction; a scanned page uses its embedded scan at native resolution |
| Small instrument/valve bubbles are missed on a whole-sheet pass | Real drawing: 37 items whole-page vs 77 with 3×3 tiles | Deep scan reads overlapping, upscaled tiles and merges them with the whole-page result |
| `AI_EXTRACT` beats vision LLMs for transcription | Synthetic, full page: AI_EXTRACT 49/49; llama4-maverick 45/49; claude-sonnet-4-5 33/49 (more invented tags) | AI_EXTRACT does the structured extraction; the vision model only writes the layout description |
| `AI_PARSE_DOCUMENT` OCR returns noise on drawings | Real drawing: `中山 中 田田 H` | The PDF text layer is used when present; noisy OCR is dropped |
| Source resolution is the hard limit | Synthetic at 949 px: 49/49 (large clean fonts); real 949 px scan: wrong characters (`0301` read as `G301`), and controllers/loops not readable by any method | Upload warns when the long side is < 2000 px; the sidebar flags low-resolution documents |

**For complete extraction, upload the original CAD-exported PDF (vector text) or a scan of at least ~3500 px on the long side (about 300 DPI on A3).**

### Data Sovereignty

All processing runs inside Snowflake:
- File storage: internal encrypted stage
- OCR/Vision: Cortex AI functions
- Search: Cortex Search Service
- Chat: Cortex Agent
- No external API calls, no data egress

---

## Troubleshooting

| Error | Cause | Fix |
|-------|-------|-----|
| `SQL compilation error: Request is malformed` | f-string SQL with special characters in payload | Use parameterized queries (`params=[...]`) |
| `Invalid expression [PARSE_JSON('{}')]` | `PARSE_JSON()` used in VALUES clause | Use `INSERT INTO ... SELECT ?, ... PARSE_JSON(?)` with params |
| `Error parsing JSON: missing comma` | LLM returned malformed JSON from AI_EXTRACT | Handled gracefully — falls back to empty `{}` |
| `Invalid character / found in sheet title` | openpyxl rejects `/` in Excel sheet names | Use `-` instead of `/` in category labels |
| `Database does not exist` | Wrong Snowflake connection | Verify `connection_name` in local file or `st.connection` in SiS |
| Container takes long to start | First load provisions SPCS container | Wait ~60s; subsequent loads are faster |
| Excel / tabs show sequential fake tags (`PIC-101, PIC-102, …`) | Document was processed with the old example-based prompts | Delete the document (✕ in sidebar) and re-upload it |
| Agent cites garbled text (`AMUCHA`, `PHOCESS`) | Low-resolution image; OCR misread it | Upload a higher-resolution scan or PDF; the agent also uses the extracted tags section |
| Few instruments/controllers/loops extracted, "Low resolution" warning | Tag text is only a few pixels tall | Upload the CAD PDF or a ≥300 DPI scan; keep Deep scan on |
| Same tag appears with different characters (`0301-E-042`, `G301-E-042`) | Character misreads on low-resolution scans | Higher-resolution source; `O`/`0` confusions are merged automatically |
| Same file appears twice | Uploads don't de-duplicate | Delete the older entry with ✕ |

---

## License

Internal use.
