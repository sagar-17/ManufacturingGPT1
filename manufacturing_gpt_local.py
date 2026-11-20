import io
import json
import os
import re
import tempfile

import streamlit as st
from snowflake.core import Root
from snowflake.snowpark import Session

st.set_page_config(page_title="Manufacturing GPT v3", page_icon="🏭", layout="wide")

st.markdown("""
<style>
    .block-container { padding-top: 2rem; max-width: 950px; }
    .main-header {
        background: linear-gradient(135deg, #0f172a 0%, #1e3a5f 50%, #0d9488 100%);
        padding: 2rem 2.5rem; border-radius: 16px; margin-bottom: 1.5rem; color: white;
    }
    .main-header h1 { color: white !important; margin: 0; font-size: 2rem; }
    .main-header p { color: #b8c5d6; margin: 0.5rem 0 0 0; font-size: 0.95rem; }
    .version-badge {
        display: inline-block; background: #0d9488; color: white;
        padding: 0.2rem 0.6rem; border-radius: 12px; font-size: 0.7rem;
        font-weight: 600; margin-left: 0.75rem; vertical-align: middle;
    }
    .status-badge {
        display: inline-block; background: #22c55e; color: white;
        padding: 0.25rem 0.75rem; border-radius: 20px; font-size: 0.75rem;
        font-weight: 600; margin-top: 0.75rem;
    }
    .status-badge.empty { background: #f59e0b; }
    .category-header {
        font-size: 0.8rem; font-weight: 600; text-transform: uppercase;
        letter-spacing: 0.05em; color: #6b7280; margin: 1.5rem 0 0.5rem 0;
    }
    [data-testid="stSidebar"] { background: #f8fafc; }
    .stChatMessage { border-radius: 12px; }
    .asset-tab { margin-top: 0.5rem; }
    .dup-highlight { background-color: #fef3c7; border-left: 3px solid #f59e0b; padding: 0.25rem 0.5rem; }
</style>
""", unsafe_allow_html=True)

# ── Constants ──
DATABASE = "MANUFACTURING_GPT"
SCHEMA = "PUBLIC"
STAGE = "DIAGRAMS_STAGE"
TABLE = "DIAGRAMS"
SEARCH_SERVICE = "DIAGRAMS_SEARCH"
AGENT_NAME = "MANUFACTURING_GPT_AGENT"
VISION_MODEL = "llama4-maverick"

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tiff", ".webp", ".tif"}
PDF_EXTENSIONS = {".pdf"}

DOCUMENT_TYPES = ["P&ID", "PFD", "Equipment Drawing", "Datasheet", "SOP", "Other"]

# ── Expanded AI_EXTRACT schema (US-01, US-03, US-04) ──
# Prompts deliberately contain no example tags: AI_EXTRACT copied example tags
# (P-101, FT-101 ...) into its output instead of reading the drawing.
_GROUNDING = ("Use only tags and labels printed on this drawing, exactly as printed. "
              "Separate items with a semicolon. If none are shown, answer None.")

AI_EXTRACT_SCHEMA = {
    "equipment": f"Which equipment items (vessels, tanks, columns, pumps, compressors, heat exchangers, coolers, evaporators, filters) are labeled on this drawing? Give tag number and name. {_GROUNDING}",
    "instruments_sensors": f"Which instruments and sensors (transmitters, indicators, gauges, switches) are labeled? Give tag number and measured variable. {_GROUNDING}",
    "controllers": f"Which controllers are labeled? Give tag number and controlled variable. {_GROUNDING}",
    "control_valves": f"Which control valves are labeled? Give tag number, and valve type and fail position if printed. {_GROUNDING}",
    "manual_valves": f"Which manual, block, or isolation valves are labeled? Give tag number and line number if printed. {_GROUNDING}",
    "pipelines": f"Which pipeline line numbers are printed? Give line number, and size, spec, and service if printed. {_GROUNDING}",
    "motors": f"Which motors are labeled? Give tag number and driven equipment if shown. {_GROUNDING}",
    "alarms_interlocks": f"Which alarms, trips, and interlocks are labeled? Give tag, and setpoint and action if printed. {_GROUNDING}",
    "process_streams": f"Which process streams are labeled? Give stream ID or name, and conditions if printed. {_GROUNDING}",
}

RELATIONSHIP_EXTRACT_SCHEMA = {
    "control_loops": f"Which control loops are drawn, written as sensor tag -> controller tag -> final element tag? {_GROUNDING}",
    "process_connections": f"Which equipment-to-equipment connections are drawn, written as from tag -> to tag, with line number or service if printed? {_GROUNDING}",
    "process_flow_path": "Describe the main process flow from inlet to outlet as an ordered sequence of equipment tags or names printed on the drawing, joined with ->. If it cannot be determined, answer None.",
}

MAX_ITEMS_PER_FIELD = 200

# ── Asset category display config ──
ASSET_CATEGORIES = {
    "equipment": {"label": "Equipment", "icon": "⚙️"},
    "instruments_sensors": {"label": "Instruments-Sensors", "icon": "📡"},
    "controllers": {"label": "Controllers", "icon": "🎛️"},
    "control_valves": {"label": "Control Valves", "icon": "🔧"},
    "manual_valves": {"label": "Manual Valves", "icon": "🔩"},
    "pipelines": {"label": "Pipelines", "icon": "🔗"},
    "motors": {"label": "Motors", "icon": "⚡"},
    "alarms_interlocks": {"label": "Alarms & Interlocks", "icon": "🚨"},
    "process_streams": {"label": "Process Streams", "icon": "🌊"},
}

QUESTION_CATEGORIES = {
    "Equipment & Layout": [
        "What are the main equipment and their tag numbers?",
        "How are the equipment connected to each other?",
    ],
    "Safety & Emergency": [
        "What safety systems and emergency shutdowns are present?",
        "What pressure relief devices and trip systems exist?",
    ],
    "Control & Instrumentation": [
        "What control loops are shown and how are they configured?",
        "Describe the control valve configurations and fail positions",
    ],
    "Process & Flow": [
        "Trace the main process flow from start to finish",
        "What are the input and output streams and their conditions?",
    ],
    "Maintenance & Piping": [
        "What isolation valves and drain points exist for maintenance?",
        "List all pipeline line numbers, sizes, and services",
    ],
}


# ── Session ──
@st.cache_resource
def get_snowpark_session():
    return Session.builder.config("connection_name", "SFSEAPAC-SPAWAR_AWSEAST1").create()


# ── File Operations ──
def sanitize_filename(filename):
    name, ext = os.path.splitext(filename)
    name = re.sub(r'[^a-zA-Z0-9_\-]', '_', name)
    return f"{name}{ext}"


def upload_file_to_stage(session, file_bytes, filename):
    safe_name = sanitize_filename(filename)
    tmp_dir = tempfile.mkdtemp()
    tmp_path = os.path.join(tmp_dir, safe_name)
    with open(tmp_path, 'wb') as f:
        f.write(file_bytes)
    try:
        session.file.put(
            f"file://{tmp_path}",
            f"@{DATABASE}.{SCHEMA}.{STAGE}",
            auto_compress=False, overwrite=True,
        )
    finally:
        os.unlink(tmp_path)
        os.rmdir(tmp_dir)
    return safe_name


# ── Extraction (US-01, US-02) ──
def extract_content_from_pdf(session, filename):
    sql = f"""
    SELECT SNOWFLAKE.CORTEX.AI_PARSE_DOCUMENT(
        TO_FILE('@{DATABASE}.{SCHEMA}.{STAGE}', '{filename}')
    ):content::VARCHAR AS content
    """
    result = session.sql(sql).collect()
    if result and result[0]["CONTENT"]:
        return result[0]["CONTENT"]
    return ""


def extract_content_from_image(session, filename):
    ocr_sql = f"""
    SELECT SNOWFLAKE.CORTEX.AI_PARSE_DOCUMENT(
        TO_FILE('@{DATABASE}.{SCHEMA}.{STAGE}', '{filename}')
    ):content::VARCHAR AS content
    """
    ocr_result = session.sql(ocr_sql).collect()
    ocr_text = ocr_result[0]["CONTENT"] if ocr_result and ocr_result[0]["CONTENT"] else ""

    prompt = """Analyze this engineering diagram. Describe ONLY what you can clearly see:
1. The type of system shown (refrigeration, reactor, distillation, piping, etc.)
2. How equipment is connected (flow direction, piping layout)
3. Any symbols you recognize (valves, instruments, pumps, heat exchangers)
4. The general layout (left to right flow, top to bottom, etc.)
5. Any tables, notes, or legend information visible

Be precise and factual. Preserve all tag numbers, line numbers, and labels EXACTLY as shown.
Do NOT modify, correct, or reformat any engineering tags or identifiers."""

    prompt_escaped = prompt.replace("'", "''")
    vision_sql = f"""
    SELECT SNOWFLAKE.CORTEX.AI_COMPLETE(
        '{VISION_MODEL}', '{prompt_escaped}',
        TO_FILE('@{DATABASE}.{SCHEMA}.{STAGE}', '{filename}')
    ) AS response
    """
    vision_text = ""
    try:
        vision_result = session.sql(vision_sql).collect()
        if vision_result and vision_result[0]["RESPONSE"]:
            vision_text = vision_result[0]["RESPONSE"]
    except Exception:
        pass

    combined = ""
    if ocr_text:
        combined += f"=== OCR EXTRACTED TEXT ===\n{ocr_text}\n\n"
    if vision_text:
        combined += f"=== VISUAL LAYOUT DESCRIPTION ===\n{vision_text}\n"
    return combined if combined else ""


def _normalize_extraction(parsed):
    """Turn AI_EXTRACT values into clean lists: split on ';', drop 'None', dedupe.

    Dedupe also collapses the runaway repetition the model sometimes produces.
    process_flow_path stays a single string because its order is the content.
    """
    if not isinstance(parsed, dict):
        return {}
    cleaned = {}
    for key, value in parsed.items():
        if key == "process_flow_path":
            text = value if isinstance(value, str) else " -> ".join(map(str, value or []))
            cleaned[key] = "" if text.strip().lower() in ("", "none", "n/a") else text.strip()
            continue
        if isinstance(value, str):
            parts = value.split(";")
        elif isinstance(value, list):
            parts = [p if isinstance(p, str) else json.dumps(p) for p in value]
        else:
            parts = []
        items = []
        for p in parts:
            p = p.strip()
            if p and p.lower() not in ("none", "n/a") and p not in items:
                items.append(p)
        cleaned[key] = items[:MAX_ITEMS_PER_FIELD]
    return cleaned


def extract_structured_fields(session, filename):
    """US-01/US-03: Extract 9 asset categories using AI_EXTRACT."""
    response_format = json.dumps(AI_EXTRACT_SCHEMA)
    sql = f"""
    SELECT SNOWFLAKE.CORTEX.AI_EXTRACT(
        file => TO_FILE('@{DATABASE}.{SCHEMA}.{STAGE}', ?),
        responseFormat => PARSE_JSON(?)
    ) AS result
    """
    try:
        result = session.sql(sql, params=[filename, response_format]).collect()
        if result and result[0]["RESULT"]:
            raw = result[0]["RESULT"]
            if isinstance(raw, str):
                parsed = json.loads(raw)
            else:
                parsed = raw
            return _normalize_extraction(parsed.get("response", parsed))
    except Exception as e:
        st.warning(f"AI_EXTRACT (fields): {e}")
    return {}


def extract_relationships(session, filename):
    """US-04: Extract process and control relationships."""
    response_format = json.dumps(RELATIONSHIP_EXTRACT_SCHEMA)
    sql = f"""
    SELECT SNOWFLAKE.CORTEX.AI_EXTRACT(
        file => TO_FILE('@{DATABASE}.{SCHEMA}.{STAGE}', ?),
        responseFormat => PARSE_JSON(?)
    ) AS result
    """
    try:
        result = session.sql(sql, params=[filename, response_format]).collect()
        if result and result[0]["RESULT"]:
            raw = result[0]["RESULT"]
            if isinstance(raw, str):
                parsed = json.loads(raw)
            else:
                parsed = raw
            return _normalize_extraction(parsed.get("response", parsed))
    except Exception as e:
        st.warning(f"AI_EXTRACT (relationships): {e}")
    return {}


# ── Database Operations ──
def format_extraction_for_search(extracted_fields, relationships):
    """Render AI_EXTRACT output as text so Cortex Search (and the agent) can see
    the clean tags; OCR text from low-resolution drawings is often garbled."""
    lines = []
    for cat, config in ASSET_CATEGORIES.items():
        items = (extracted_fields or {}).get(cat) or []
        if items:
            lines.append(f"{config['label']}: " + "; ".join(map(str, items)))
    for key, label in [("control_loops", "Control Loops"),
                       ("process_connections", "Process Connections"),
                       ("process_flow_path", "Process Flow Path")]:
        value = (relationships or {}).get(key)
        if isinstance(value, list):
            value = "; ".join(map(str, value))
        if value:
            lines.append(f"{label}: {value}")
    if not lines:
        return ""
    return "=== EXTRACTED TAGS AND RELATIONSHIPS ===\n" + "\n".join(lines) + "\n\n"


def save_diagram_metadata(session, filename, file_type, extracted_content,
                          description, extracted_fields, relationships, doc_type):
    extracted_content = format_extraction_for_search(extracted_fields, relationships) + (extracted_content or "")
    fields_json = json.dumps(extracted_fields) if extracted_fields else '{}'
    rel_json = json.dumps(relationships) if relationships else '{}'
    stage_path = f'@{DATABASE}.{SCHEMA}.{STAGE}/{filename}'
    sql = f"""
    INSERT INTO {DATABASE}.{SCHEMA}.{TABLE}
        (FILENAME, FILE_TYPE, STAGE_PATH, EXTRACTED_CONTENT, DESCRIPTION,
         EXTRACTED_FIELDS, RELATIONSHIPS, DOCUMENT_TYPE)
    SELECT ?, ?, ?, ?, ?, PARSE_JSON(?), PARSE_JSON(?), ?
    """
    session.sql(sql, params=[
        filename, file_type, stage_path,
        extracted_content, description,
        fields_json, rel_json, doc_type
    ]).collect()


def get_all_diagrams(session):
    sql = f"SELECT * FROM {DATABASE}.{SCHEMA}.{TABLE} ORDER BY UPLOADED_AT DESC"
    return session.sql(sql).collect()


def delete_diagram(session, diagram_id):
    id_escaped = str(diagram_id).replace("'", "''")
    sql = f"DELETE FROM {DATABASE}.{SCHEMA}.{TABLE} WHERE ID = '{id_escaped}'"
    session.sql(sql).collect()


# ── Search (US-05) ──
def search_diagrams(session, query, limit=5):
    root = Root(session)
    search_svc = (
        root.databases[DATABASE].schemas[SCHEMA]
        .cortex_search_services[SEARCH_SERVICE]
    )
    try:
        resp = search_svc.search(
            query=query,
            columns=["EXTRACTED_CONTENT", "FILENAME", "DESCRIPTION", "DOCUMENT_TYPE"],
            limit=limit,
        )
        return resp.results
    except Exception as e:
        st.error(f"Cortex Search error: {e}")
        return []


# ── Agent (US-05) ──
def call_cortex_agent(session, messages):
    """Call Cortex Agent with history folded into single user message.
    Uses parameterized query to avoid SQL escaping issues."""
    current_question = messages[-1]["content"]
    history = messages[:-1]

    if history:
        context_parts = ["Here is our conversation so far:"]
        for msg in history:
            role = "User" if msg["role"] == "user" else "Assistant"
            context_parts.append(f"{role}: {msg['content']}")
        context_parts.append(f"\nNow answer this follow-up question: {current_question}")
        full_text = "\n".join(context_parts)
    else:
        full_text = current_question

    agent_messages = [{"role": "user", "content": [{"type": "text", "text": full_text}]}]
    payload = json.dumps({"messages": agent_messages})

    agent_name = f"{DATABASE}.{SCHEMA}.{AGENT_NAME}"
    sql = "SELECT SNOWFLAKE.CORTEX.DATA_AGENT_RUN(?, ?, TRUE) AS response"
    try:
        result = session.sql(sql, params=[agent_name, payload]).collect()
        if result and result[0]["RESPONSE"]:
            resp = json.loads(result[0]["RESPONSE"])
            if isinstance(resp, dict):
                content = resp.get("content", [])
                text_parts = []
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "text":
                        text_parts.append(block["text"])
                if text_parts:
                    return "\n".join(text_parts)
                return json.dumps(resp, indent=2)
            return str(resp)
    except Exception as e:
        return f"Agent error: {e}\n\nFalling back to direct search..."
    return "I couldn't generate a response. Please try again."


# ── Excel Export (US-03) ──
def build_excel_export(diagrams):
    """Generate an Excel file with one sheet per asset category + relationships."""
    try:
        import openpyxl
        from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    except ImportError:
        return None

    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    header_font = Font(bold=True, color="FFFFFF", size=11)
    header_fill = PatternFill(start_color="0D9488", end_color="0D9488", fill_type="solid")
    header_align = Alignment(horizontal="center", vertical="center", wrap_text=True)
    dup_fill = PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid")
    thin_border = Border(
        left=Side(style='thin'), right=Side(style='thin'),
        top=Side(style='thin'), bottom=Side(style='thin'),
    )

    def style_header(ws, num_cols):
        for col in range(1, num_cols + 1):
            cell = ws.cell(row=1, column=col)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = header_align
            cell.border = thin_border

    def auto_width(ws):
        for col in ws.columns:
            max_len = 0
            col_letter = col[0].column_letter
            for cell in col:
                if cell.value:
                    max_len = max(max_len, len(str(cell.value)))
            ws.column_dimensions[col_letter].width = min(max_len + 4, 50)

    # Collect all extracted data across diagrams
    all_data = {}
    for cat in ASSET_CATEGORIES:
        all_data[cat] = []

    all_relationships = {"control_loops": [], "process_connections": []}

    for d in diagrams:
        filename = d["FILENAME"]
        # Parse extracted fields
        try:
            fields = d["EXTRACTED_FIELDS"]
            if isinstance(fields, str):
                fields = json.loads(fields)
        except (KeyError, IndexError):
            fields = None
        if not fields:
            fields = {}

        for cat in ASSET_CATEGORIES:
            items = fields.get(cat, [])
            if isinstance(items, str):
                items = [items]
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict):
                        item["_source"] = filename
                        all_data[cat].append(item)
                    elif isinstance(item, str) and item.strip():
                        all_data[cat].append({"description": item, "_source": filename})

        # Parse relationships
        try:
            rels = d["RELATIONSHIPS"]
            if isinstance(rels, str):
                rels = json.loads(rels)
        except (KeyError, IndexError):
            rels = None
        if rels:
            for rtype in ["control_loops", "process_connections"]:
                items = rels.get(rtype, [])
                if isinstance(items, str):
                    items = [items]
                if isinstance(items, list):
                    for item in items:
                        if isinstance(item, dict):
                            item["_source"] = filename
                            all_relationships[rtype].append(item)
                        elif isinstance(item, str) and item.strip():
                            all_relationships[rtype].append({"description": item, "_source": filename})

    # Create sheets for each asset category
    for cat, config in ASSET_CATEGORIES.items():
        items = all_data[cat]
        ws = wb.create_sheet(title=config["label"][:31])

        if not items:
            ws.append(["No data extracted for this category"])
            continue

        # Determine columns from all items
        all_keys = []
        for item in items:
            for k in item:
                if k not in all_keys and k != "_source":
                    all_keys.append(k)
        all_keys.append("Source Document")

        ws.append(all_keys)
        style_header(ws, len(all_keys))

        # Track tags for duplicate detection
        seen_tags = {}
        tag_key = all_keys[0] if all_keys else None

        for row_idx, item in enumerate(items, start=2):
            row = []
            for k in all_keys[:-1]:
                val = item.get(k, "")
                if isinstance(val, (list, dict)):
                    val = json.dumps(val)
                row.append(str(val) if val else "")
            row.append(item.get("_source", ""))
            ws.append(row)

            # Highlight duplicates
            if tag_key and row[0]:
                tag_val = row[0]
                if tag_val in seen_tags:
                    for col in range(1, len(all_keys) + 1):
                        ws.cell(row=row_idx, column=col).fill = dup_fill
                    prev_row = seen_tags[tag_val]
                    for col in range(1, len(all_keys) + 1):
                        ws.cell(row=prev_row, column=col).fill = dup_fill
                seen_tags[tag_val] = row_idx

        auto_width(ws)
        ws.freeze_panes = "A2"

    # Control Loops sheet
    ws = wb.create_sheet(title="Control Loops")
    cl_items = all_relationships["control_loops"]
    if cl_items:
        cl_keys = []
        for item in cl_items:
            for k in item:
                if k not in cl_keys and k != "_source":
                    cl_keys.append(k)
        cl_keys.append("Source Document")
        ws.append(cl_keys)
        style_header(ws, len(cl_keys))
        for item in cl_items:
            row = [str(item.get(k, "")) for k in cl_keys[:-1]]
            row.append(item.get("_source", ""))
            ws.append(row)
        auto_width(ws)
        ws.freeze_panes = "A2"
    else:
        ws.append(["No control loop data extracted"])

    # Process Connections sheet
    ws = wb.create_sheet(title="Process Connections")
    pc_items = all_relationships["process_connections"]
    if pc_items:
        pc_keys = []
        for item in pc_items:
            for k in item:
                if k not in pc_keys and k != "_source":
                    pc_keys.append(k)
        pc_keys.append("Source Document")
        ws.append(pc_keys)
        style_header(ws, len(pc_keys))
        for item in pc_items:
            row = [str(item.get(k, "")) for k in pc_keys[:-1]]
            row.append(item.get("_source", ""))
            ws.append(row)
        auto_width(ws)
        ws.freeze_panes = "A2"
    else:
        ws.append(["No process connection data extracted"])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


# ── UI Components ──
def render_sidebar(session, diagrams):
    with st.sidebar:
        st.markdown("### Upload Documents")
        uploaded_files = st.file_uploader(
            "Drop engineering documents here",
            type=["png", "jpg", "jpeg", "pdf", "bmp", "tiff", "tif", "webp"],
            accept_multiple_files=True,
            key="file_uploader",
            label_visibility="collapsed",
        )

        if uploaded_files:
            doc_type = st.selectbox("Document Type", DOCUMENT_TYPES, index=0)
            description = st.text_input(
                "Description", placeholder="e.g., Ammonia refrigeration P&ID",
                label_visibility="collapsed",
            )
            if st.button("Process & Upload", use_container_width=True, type="primary"):
                for uploaded_file in uploaded_files:
                    original_name = uploaded_file.name
                    ext = os.path.splitext(original_name)[1].lower()

                    with st.status(f"Processing {original_name}...", expanded=True) as status:
                        st.write("📤 Uploading to Snowflake stage...")
                        file_bytes = uploaded_file.read()
                        safe_name = upload_file_to_stage(session, file_bytes, original_name)

                        st.write("📄 Extracting content (OCR + Vision)...")
                        if ext in PDF_EXTENSIONS:
                            extracted = extract_content_from_pdf(session, safe_name)
                            file_type = "pdf"
                        else:
                            extracted = extract_content_from_image(session, safe_name)
                            file_type = "image"

                        st.write("🔬 Extracting structured fields (9 asset categories)...")
                        fields = extract_structured_fields(session, safe_name)

                        st.write("🔗 Extracting process & control relationships...")
                        relationships = extract_relationships(session, safe_name)

                        st.write("💾 Saving metadata...")
                        save_diagram_metadata(
                            session, safe_name, file_type, extracted,
                            description or "", fields, relationships, doc_type,
                        )
                        status.update(label=f"✅ {original_name} done!", state="complete")

                st.rerun()

        st.markdown("---")

        # Excel export button (US-03)
        if diagrams:
            excel_buf = build_excel_export(diagrams)
            if excel_buf:
                st.download_button(
                    "📥 Export to Excel",
                    data=excel_buf,
                    file_name="engineering_extraction.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    use_container_width=True,
                )
            else:
                st.caption("Install openpyxl for Excel export")

        st.markdown("---")
        st.markdown(f"### Loaded Documents ({len(diagrams)})")

        if not diagrams:
            st.caption("No documents uploaded yet")
        else:
            for d in diagrams:
                col1, col2 = st.columns([4, 1])
                with col1:
                    icon = "📄" if d["FILE_TYPE"] == "pdf" else "🖼️"
                    try:
                        dtype = d["DOCUMENT_TYPE"] or ""
                    except (KeyError, IndexError):
                        dtype = ""
                    st.markdown(f"{icon} **{d['FILENAME'][:25]}**")
                    if dtype:
                        st.caption(f"Type: {dtype}")
                with col2:
                    if st.button("✕", key=f"del_{d['ID']}", help="Delete"):
                        delete_diagram(session, d["ID"])
                        st.rerun()

        st.markdown("---")
        if st.button("Clear Conversation", use_container_width=True):
            st.session_state.messages = []
            st.rerun()

        st.markdown("---")
        st.caption("**v3**: Cortex Agent + Search + AI_EXTRACT + Excel Export")
        st.caption("**Covers**: US-01 to US-05")
        st.caption("**Storage**: Snowflake Internal Stage (data never leaves Snowflake)")


def render_header(diagrams):
    count = len(diagrams)
    badge = (f'<span class="status-badge">{count} document{"s" if count != 1 else ""} loaded</span>'
             if count > 0 else '<span class="status-badge empty">No documents uploaded</span>')
    st.markdown(f"""
    <div class="main-header">
        <h1>Manufacturing GPT <span class="version-badge">v3</span></h1>
        <p>Upload P&IDs, PFDs, Datasheets, Equipment Drawings, and SOPs.
           Ask questions, export structured data, and trace process relationships.</p>
        <p style="color: #5eead4; font-size: 0.8rem; margin-top: 0.5rem;">
            Cortex Agent + Cortex Search + AI_EXTRACT + Excel Export &middot; All data stays in Snowflake
        </p>
        {badge}
    </div>
    """, unsafe_allow_html=True)


def render_structured_data_tabs(diagrams):
    """US-03: Show structured fields organized by asset category in tabs."""
    has_fields = False
    for d in diagrams:
        try:
            if d["EXTRACTED_FIELDS"]:
                has_fields = True
                break
        except (KeyError, IndexError):
            pass
    if not has_fields:
        return

    with st.expander("📊 Structured Engineering Data (by Asset Category)", expanded=False):
        tab_labels = [f"{c['icon']} {c['label']}" for c in ASSET_CATEGORIES.values()]
        tabs = st.tabs(tab_labels)

        for tab, (cat, config) in zip(tabs, ASSET_CATEGORIES.items()):
            with tab:
                all_items = []
                for d in diagrams:
                    try:
                        fields = d["EXTRACTED_FIELDS"]
                        if isinstance(fields, str):
                            fields = json.loads(fields)
                    except (KeyError, IndexError):
                        fields = None
                    if not fields:
                        continue
                    items = fields.get(cat, [])
                    if isinstance(items, str):
                        items = [items]
                    if isinstance(items, list):
                        for item in items:
                            if isinstance(item, dict):
                                item["_source"] = d["FILENAME"]
                                all_items.append(item)
                            elif isinstance(item, str) and item.strip():
                                all_items.append({"value": item, "_source": d["FILENAME"]})

                if not all_items:
                    st.caption(f"No {config['label'].lower()} data extracted")
                else:
                    # Check for duplicates
                    seen = {}
                    for item in all_items:
                        key = list(item.values())[0] if item else ""
                        if key in seen and key != "":
                            seen[key] += 1
                        else:
                            seen[key] = 1
                    dups = {k for k, v in seen.items() if v > 1}

                    for item in all_items:
                        first_val = list(item.values())[0] if item else ""
                        is_dup = first_val in dups
                        display_parts = []
                        for k, v in item.items():
                            if k == "_source":
                                continue
                            display_parts.append(f"**{k}**: {v}")
                        line = " | ".join(display_parts)
                        src = item.get("_source", "")
                        if is_dup:
                            st.markdown(f'<div class="dup-highlight">⚠️ {line} <em>(Source: {src})</em></div>',
                                        unsafe_allow_html=True)
                        else:
                            st.markdown(f"- {line} *(Source: {src})*")


def render_relationships(diagrams):
    """US-04: Show process and control relationships."""
    has_rels = False
    for d in diagrams:
        try:
            if d["RELATIONSHIPS"]:
                has_rels = True
                break
        except (KeyError, IndexError):
            pass
    if not has_rels:
        return

    with st.expander("🔗 Process & Control Relationships", expanded=False):
        tab_cl, tab_pc, tab_flow = st.tabs(["Control Loops", "Process Connections", "Flow Path"])

        for d in diagrams:
            try:
                rels = d["RELATIONSHIPS"]
                if isinstance(rels, str):
                    rels = json.loads(rels)
            except (KeyError, IndexError):
                rels = None
            if not rels:
                continue
            fname = d["FILENAME"]

            with tab_cl:
                loops = rels.get("control_loops", [])
                if isinstance(loops, str):
                    loops = [loops]
                if loops:
                    st.markdown(f"**{fname}**")
                    for loop in loops:
                        if isinstance(loop, dict):
                            parts = [f"**{k}**: {v}" for k, v in loop.items()]
                            st.markdown(f"- {' | '.join(parts)}")
                        else:
                            st.markdown(f"- {loop}")

            with tab_pc:
                conns = rels.get("process_connections", [])
                if isinstance(conns, str):
                    conns = [conns]
                if conns:
                    st.markdown(f"**{fname}**")
                    for conn in conns:
                        if isinstance(conn, dict):
                            parts = [f"**{k}**: {v}" for k, v in conn.items()]
                            st.markdown(f"- {' | '.join(parts)}")
                        else:
                            st.markdown(f"- {conn}")

            with tab_flow:
                flow = rels.get("process_flow_path", "")
                if flow:
                    st.markdown(f"**{fname}**")
                    if isinstance(flow, list):
                        for step in flow:
                            st.markdown(f"- {step}")
                    else:
                        st.markdown(str(flow))


def render_question_suggestions(diagrams):
    if not diagrams:
        st.markdown("#### Get Started")
        st.markdown("Upload an engineering document using the sidebar, then ask questions about it here.")
        return

    with st.expander("💡 Suggested Questions", expanded=not st.session_state.messages):
        for category, questions in QUESTION_CATEGORIES.items():
            st.markdown(f"<div class='category-header'>{category}</div>", unsafe_allow_html=True)
            cols = st.columns(2)
            for i, q in enumerate(questions):
                with cols[i % 2]:
                    if st.button(q, key=f"sq_{category}_{i}", use_container_width=True):
                        st.session_state.selected_question = q
                        st.rerun()


def handle_user_message(session, user_input, diagrams):
    st.session_state.messages.append({"role": "user", "content": user_input})
    with st.chat_message("user"):
        st.markdown(user_input)
    with st.chat_message("assistant"):
        with st.spinner("Agent is analyzing documents..."):
            response = call_cortex_agent(session, st.session_state.messages)
        st.markdown(response)
    st.session_state.messages.append({"role": "assistant", "content": response})
    st.rerun()


# ── Main ──
def main():
    session = get_snowpark_session()

    if "messages" not in st.session_state:
        st.session_state.messages = []
    if "selected_question" not in st.session_state:
        st.session_state.selected_question = None

    diagrams = get_all_diagrams(session)

    render_sidebar(session, diagrams)
    render_header(diagrams)
    render_structured_data_tabs(diagrams)
    render_relationships(diagrams)
    render_question_suggestions(diagrams)

    if st.session_state.messages:
        st.markdown("---")

    for msg in st.session_state.messages:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])

    selected = st.session_state.selected_question
    if selected:
        st.session_state.selected_question = None
        handle_user_message(session, selected, diagrams)

    if prompt := st.chat_input("Ask about your engineering documents..."):
        handle_user_message(session, prompt, diagrams)


if __name__ == "__main__":
    main()
