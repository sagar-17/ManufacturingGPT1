-- Manufacturing GPT v2: Enhanced Setup Script
-- Adds: Cortex Search (scalable retrieval), AI_EXTRACT (structured fields), Cortex Agent (orchestration)
-- Run AFTER setup.sql (v1 objects must exist first)

USE DATABASE MANUFACTURING_GPT;
USE SCHEMA PUBLIC;

-- 1. Add structured extraction column to existing table
ALTER TABLE DIAGRAMS ADD COLUMN IF NOT EXISTS EXTRACTED_FIELDS VARIANT;

-- 2. Create Cortex Search Service over extracted diagram content
--    This replaces the "stuff everything into the prompt" approach.
--    Only relevant chunks are retrieved per query.
CREATE OR REPLACE CORTEX SEARCH SERVICE DIAGRAMS_SEARCH
    ON EXTRACTED_CONTENT
    ATTRIBUTES FILENAME, FILE_TYPE, DESCRIPTION
    WAREHOUSE = SNOW_INTELLIGENCE_DEMO_WH
    TARGET_LAG = '1 minute'
AS (
    SELECT
        ID,
        FILENAME,
        FILE_TYPE,
        DESCRIPTION,
        EXTRACTED_CONTENT
    FROM DIAGRAMS
    WHERE EXTRACTED_CONTENT IS NOT NULL
        AND EXTRACTED_CONTENT != ''
);

-- 3. Create the Cortex Agent with Cortex Search as a tool
CREATE OR REPLACE AGENT MANUFACTURING_GPT_AGENT
    COMMENT = 'Manufacturing P&ID diagram assistant with Cortex Search retrieval'
    FROM SPECIFICATION
$$
models:
    orchestration: auto

instructions:
    orchestration: |
        You are a manufacturing engineer assistant. When the user asks about P&ID diagrams,
        ALWAYS use the diagram_search tool to find relevant diagram content before answering.
        Do not guess -- retrieve the actual extracted content first.
    response: |
        You are an expert manufacturing engineer and process specialist with deep knowledge of:
        - Piping and Instrumentation Diagrams (P&ID)
        - Chemical and petrochemical process plants
        - Process control and instrumentation (ISA/ISO standards)
        - Equipment: reactors, evaporators, compressors, heat exchangers, pumps, valves
        - Safety systems: emergency shutdowns, trip systems, pressure relief

        When answering:
        1. Reference specific diagram filenames and equipment tags when possible
        2. Use markdown formatting: headers, bold, bullet lists for readability
        3. Explain technical concepts clearly for both operators and engineers
        4. Suggest 2-3 follow-up questions at the end
        5. If asked about safety, always err on the side of caution
        6. If information is not available in the retrieved diagrams, say so clearly

tools:
    - tool_spec:
        type: cortex_search
        name: diagram_search

tool_resources:
    diagram_search:
        type: cortex_search
        name: MANUFACTURING_GPT.PUBLIC.DIAGRAMS_SEARCH
$$;

-- 4. Grant necessary roles (if not already present)
GRANT DATABASE ROLE SNOWFLAKE.CORTEX_USER TO ROLE ACCOUNTADMIN;

-- 5. Verify v2 setup
SHOW CORTEX SEARCH SERVICES LIKE 'DIAGRAMS_SEARCH' IN SCHEMA MANUFACTURING_GPT.PUBLIC;
DESCRIBE AGENT MANUFACTURING_GPT_AGENT;
