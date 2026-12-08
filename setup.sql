-- Manufacturing GPT v3: Full Setup Script
-- Includes all objects from v1 + v2 + v3 enhancements
-- Run this in your Snowflake account (ACCOUNTADMIN role required)

-- ============================================================
-- 1. DATABASE & SCHEMA
-- ============================================================
CREATE DATABASE IF NOT EXISTS MANUFACTURING_GPT;
USE DATABASE MANUFACTURING_GPT;
USE SCHEMA PUBLIC;

-- ============================================================
-- 2. WAREHOUSE (if not already created)
-- ============================================================
CREATE WAREHOUSE IF NOT EXISTS SNOW_INTELLIGENCE_DEMO_WH
    WAREHOUSE_SIZE = 'XSMALL'
    AUTO_SUSPEND = 60
    AUTO_RESUME = TRUE;

-- ============================================================
-- 3. INTERNAL STAGE (encrypted, directory enabled)
-- ============================================================
CREATE STAGE IF NOT EXISTS DIAGRAMS_STAGE
    DIRECTORY = (ENABLE = TRUE)
    ENCRYPTION = (TYPE = 'SNOWFLAKE_SSE');

-- ============================================================
-- 4. DIAGRAMS TABLE (v3 schema: 10 columns)
-- ============================================================
CREATE TABLE IF NOT EXISTS DIAGRAMS (
    ID              VARCHAR DEFAULT UUID_STRING() PRIMARY KEY,
    FILENAME        VARCHAR NOT NULL,
    FILE_TYPE       VARCHAR NOT NULL,
    STAGE_PATH      VARCHAR NOT NULL,
    EXTRACTED_CONTENT VARCHAR,
    DESCRIPTION     VARCHAR,
    UPLOADED_AT     TIMESTAMP_NTZ DEFAULT CURRENT_TIMESTAMP(),
    EXTRACTED_FIELDS VARIANT,          -- v2: structured AI_EXTRACT output
    RELATIONSHIPS   VARIANT,           -- v3: control loops, process connections
    DOCUMENT_TYPE   VARCHAR DEFAULT 'P&ID'  -- v3: P&ID, PFD, Datasheet, etc.
);

-- If upgrading from v1/v2, add the new columns:
-- ALTER TABLE DIAGRAMS ADD COLUMN IF NOT EXISTS EXTRACTED_FIELDS VARIANT;
-- ALTER TABLE DIAGRAMS ADD COLUMN IF NOT EXISTS RELATIONSHIPS VARIANT;
-- ALTER TABLE DIAGRAMS ADD COLUMN IF NOT EXISTS DOCUMENT_TYPE VARCHAR DEFAULT 'P&ID';

-- ============================================================
-- 5. EXTERNAL ACCESS INTEGRATION (PyPI for openpyxl etc.)
-- ============================================================
CREATE NETWORK RULE IF NOT EXISTS PYPI_NETWORK_RULE
    MODE = EGRESS
    TYPE = HOST_PORT
    VALUE_LIST = ('pypi.org', 'files.pythonhosted.org');

CREATE EXTERNAL ACCESS INTEGRATION IF NOT EXISTS PYPI_ACCESS_INTEGRATION
    ALLOWED_NETWORK_RULES = (PYPI_NETWORK_RULE)
    ENABLED = TRUE;

-- ============================================================
-- 6. CORTEX SEARCH SERVICE (v3: includes DESCRIPTION, DOCUMENT_TYPE)
-- ============================================================
CREATE OR REPLACE CORTEX SEARCH SERVICE DIAGRAMS_SEARCH
    ON EXTRACTED_CONTENT
    ATTRIBUTES FILENAME, FILE_TYPE, DESCRIPTION, DOCUMENT_TYPE
    WAREHOUSE = SNOW_INTELLIGENCE_DEMO_WH
    TARGET_LAG = '1 minute'
AS (
    SELECT
        ID,
        FILENAME,
        FILE_TYPE,
        DESCRIPTION,
        DOCUMENT_TYPE,
        EXTRACTED_CONTENT
    FROM DIAGRAMS
    WHERE EXTRACTED_CONTENT IS NOT NULL
        AND EXTRACTED_CONTENT != ''
);

-- ============================================================
-- 7. CORTEX AGENT (v3: enhanced instructions with source citations)
-- ============================================================
CREATE OR REPLACE AGENT MANUFACTURING_GPT_AGENT
    COMMENT = 'Manufacturing GPT v3 — P&ID/PFD assistant with source-cited answers'
    FROM SPECIFICATION
$$
models:
    orchestration: auto

instructions:
    orchestration: |
        You are a manufacturing engineer assistant. When the user asks about engineering diagrams,
        ALWAYS use the diagram_search tool to find relevant content before answering.
        Do not guess — retrieve the actual extracted content first.
        Search multiple times with different queries if the first search doesn't find enough detail.
    response: |
        You are an expert manufacturing engineer and process specialist with deep knowledge of:
        - Piping and Instrumentation Diagrams (P&ID) per ISA 5.1 / ISO 14617
        - Process Flow Diagrams (PFD)
        - Chemical and petrochemical process plants
        - Process control and instrumentation
        - Equipment: reactors, evaporators, compressors, heat exchangers, pumps, columns, vessels
        - Safety systems: PSVs, ESD, SIS, bursting discs, interlocks, trip systems
        - Piping specs, line numbers, and service designations

        When answering:
        1. ALWAYS cite source documents: "According to [filename]..." or "From [filename]:"
        2. Reference tag numbers exactly as they appear in the retrieved content; never invent tags
        3. Use markdown formatting: headers, bold, bullet lists, tables for readability
        4. Explain technical concepts clearly for both operators and engineers
        5. Suggest 2-3 follow-up questions at the end
        6. If asked about safety, always err on the side of caution
        7. If information is not available in the retrieved diagrams, say so clearly
        8. When tracing control loops: show Sensor → Controller → Final Element chain
        9. When describing process flow: list equipment in order from inlet to outlet

tools:
    - tool_spec:
        type: cortex_search
        name: diagram_search

tool_resources:
    diagram_search:
        type: cortex_search
        name: MANUFACTURING_GPT.PUBLIC.DIAGRAMS_SEARCH
$$;

-- ============================================================
-- 8. GRANT CORTEX ACCESS
-- ============================================================
GRANT DATABASE ROLE SNOWFLAKE.CORTEX_USER TO ROLE ACCOUNTADMIN;

-- ============================================================
-- 9. VERIFY SETUP
-- ============================================================
SHOW STAGES LIKE 'DIAGRAMS_STAGE' IN SCHEMA MANUFACTURING_GPT.PUBLIC;
SHOW TABLES LIKE 'DIAGRAMS' IN SCHEMA MANUFACTURING_GPT.PUBLIC;
SHOW CORTEX SEARCH SERVICES LIKE 'DIAGRAMS_SEARCH' IN SCHEMA MANUFACTURING_GPT.PUBLIC;
SHOW EXTERNAL ACCESS INTEGRATIONS LIKE 'PYPI_ACCESS_INTEGRATION';
SELECT SYSTEM$TYPEOF(RELATIONSHIPS) FROM DIAGRAMS LIMIT 1;  -- verify VARIANT column exists
