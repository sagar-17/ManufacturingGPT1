import json
import os
import re
import tempfile

import streamlit as st
from snowflake.core import Root
from snowflake.snowpark import Session

st.set_page_config(
    page_title="Manufacturing GPT v2",
    page_icon="🏭",
    layout="wide",
)

st.markdown("""
<style>
    .block-container { padding-top: 2rem; max-width: 900px; }
    .main-header {
        background: linear-gradient(135deg, #1a1a2e 0%, #16213e 50%, #0f3460 100%);
        padding: 2rem 2.5rem;
        border-radius: 16px;
        margin-bottom: 1.5rem;
        color: white;
    }
    .main-header h1 { color: white !important; margin: 0; font-size: 2rem; }
    .main-header p { color: #b8c5d6; margin: 0.5rem 0 0 0; font-size: 0.95rem; }
    .version-badge {
        display: inline-block;
        background: #6366f1;
        color: white;
        padding: 0.2rem 0.6rem;
        border-radius: 12px;
        font-size: 0.7rem;
        font-weight: 600;
        margin-left: 0.75rem;
        vertical-align: middle;
    }
    .status-badge {
        display: inline-block;
        background: #22c55e;
        color: white;
        padding: 0.25rem 0.75rem;
        border-radius: 20px;
        font-size: 0.75rem;
        font-weight: 600;
        margin-top: 0.75rem;
    }
    .status-badge.empty { background: #f59e0b; }
    .category-header {
        font-size: 0.8rem;
        font-weight: 600;
        text-transform: uppercase;
        letter-spacing: 0.05em;
        color: #6b7280;
        margin: 1.5rem 0 0.5rem 0;
    }
    [data-testid="stSidebar"] { background: #f8fafc; }
    .stChatMessage { border-radius: 12px; }
    .equipment-card {
        background: #f0f9ff;
        border: 1px solid #bae6fd;
        border-radius: 8px;
        padding: 0.75rem;
        margin: 0.5rem 0;
    }
</style>
""", unsafe_allow_html=True)

DATABASE = "MANUFACTURING_GPT"
SCHEMA = "PUBLIC"
STAGE = "DIAGRAMS_STAGE"
TABLE = "DIAGRAMS"
SEARCH_SERVICE = "DIAGRAMS_SEARCH"
AGENT_NAME = "MANUFACTURING_GPT_AGENT"

VISION_MODEL = "pixtral-large"

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tiff", ".webp"}
PDF_EXTENSIONS = {".pdf"}

AI_EXTRACT_SCHEMA = {
    "equipment_tags": "List all equipment tag numbers (e.g., P-101, V-201, E-301)",
    "valve_types": "List all valve types and their identifiers",
    "instrument_tags": "List all instrument tags and control loop identifiers",
    "safety_devices": "List all safety devices, relief valves, and emergency shutdown components",
    "flow_direction": "Describe the main process flow direction",
    "system_type": "What type of system is shown (refrigeration, reactor, piping, etc.)?",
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
    "Instrumentation": [
        "What instruments and control loops are shown?",
        "Describe the control valve configurations",
    ],
    "Process & Flow": [
        "Trace the main process flow from start to finish",
        "What are the input and output streams?",
    ],
    "Maintenance": [
        "What isolation valves and drain points exist for maintenance?",
        "What are the key maintenance access points?",
    ],
}


@st.cache_resource
def get_snowpark_session():
    return Session.builder.config("connection_name", "SFSEAPAC-SPAWAR_AWSEAST1").create()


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
            auto_compress=False,
            overwrite=True,
        )
    finally:
        os.unlink(tmp_path)
        os.rmdir(tmp_dir)
    return safe_name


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
    # OCR extraction
    ocr_sql = f"""
    SELECT SNOWFLAKE.CORTEX.AI_PARSE_DOCUMENT(
        TO_FILE('@{DATABASE}.{SCHEMA}.{STAGE}', '{filename}')
    ):content::VARCHAR AS content
    """
    ocr_result = session.sql(ocr_sql).collect()
    ocr_text = ""
    if ocr_result and ocr_result[0]["CONTENT"]:
        ocr_text = ocr_result[0]["CONTENT"]

    # Vision model for layout understanding
    prompt = """Look at this engineering diagram. Describe ONLY what you can clearly see:
1. The type of system shown (refrigeration, reactor, piping, etc.)
2. How equipment is connected (flow direction, piping layout)
3. Any symbols you recognize (valves, instruments, pumps)
4. The general layout (left to right flow, top to bottom, etc.)

Be brief and factual. Do NOT list equipment tag numbers - those are extracted separately via OCR.
Do NOT guess or infer details that are not clearly visible."""

    prompt_escaped = prompt.replace("'", "''")
    vision_sql = f"""
    SELECT SNOWFLAKE.CORTEX.AI_COMPLETE(
        '{VISION_MODEL}',
        '{prompt_escaped}',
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


def extract_structured_fields(session, filename):
    """Use AI_EXTRACT to pull structured equipment data from the diagram."""
    response_format = json.dumps(AI_EXTRACT_SCHEMA).replace("'", "''")
    sql = f"""
    SELECT SNOWFLAKE.CORTEX.AI_EXTRACT(
        file => TO_FILE('@{DATABASE}.{SCHEMA}.{STAGE}', '{filename}'),
        responseFormat => PARSE_JSON('{response_format}')
    ) AS result
    """
    try:
        result = session.sql(sql).collect()
        if result and result[0]["RESULT"]:
            parsed = json.loads(result[0]["RESULT"])
            return parsed.get("response", {})
    except Exception as e:
        st.warning(f"AI_EXTRACT: {e}")
    return {}


def save_diagram_metadata(session, filename, file_type, extracted_content, description, extracted_fields):
    content_escaped = extracted_content.replace("'", "''")
    desc_escaped = description.replace("'", "''")
    fields_json = json.dumps(extracted_fields).replace("'", "''")
    sql = f"""
    INSERT INTO {DATABASE}.{SCHEMA}.{TABLE}
        (FILENAME, FILE_TYPE, STAGE_PATH, EXTRACTED_CONTENT, DESCRIPTION, EXTRACTED_FIELDS)
    VALUES (
        '{filename}',
        '{file_type}',
        '@{DATABASE}.{SCHEMA}.{STAGE}/{filename}',
        '{content_escaped}',
        '{desc_escaped}',
        PARSE_JSON('{fields_json}')
    )
    """
    session.sql(sql).collect()


def get_all_diagrams(session):
    sql = f"SELECT * FROM {DATABASE}.{SCHEMA}.{TABLE} ORDER BY UPLOADED_AT DESC"
    return session.sql(sql).collect()


def delete_diagram(session, diagram_id):
    id_escaped = diagram_id.replace("'", "''")
    sql = f"DELETE FROM {DATABASE}.{SCHEMA}.{TABLE} WHERE ID = '{id_escaped}'"
    session.sql(sql).collect()


def search_diagrams(session, query, limit=5):
    """Use Cortex Search to retrieve relevant diagram content."""
    root = Root(session)
    search_svc = (
        root
        .databases[DATABASE]
        .schemas[SCHEMA]
        .cortex_search_services[SEARCH_SERVICE]
    )
    try:
        resp = search_svc.search(
            query=query,
            columns=["EXTRACTED_CONTENT", "FILENAME", "DESCRIPTION"],
            limit=limit,
        )
        return resp.results
    except Exception as e:
        st.error(f"Cortex Search error: {e}")
        return []


def call_cortex_agent(session, messages):
    """Call the Cortex Agent via SQL (DATA_AGENT_RUN).
    
    DATA_AGENT_RUN requires exactly one user message, so we fold
    conversation history into the current question as context.
    Uses parameterized query to avoid SQL string escaping issues.
    """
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
            # Extract text from response
            if isinstance(resp, dict):
                content = resp.get("content", [])
                text_parts = []
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "text":
                        text_parts.append(block["text"])
                if text_parts:
                    return "\n".join(text_parts)
                # Fallback: return raw response
                return json.dumps(resp, indent=2)
            return str(resp)
    except Exception as e:
        return f"Agent error: {e}\n\nFalling back to direct search..."

    return "I couldn't generate a response. Please try again."


def render_equipment_cards(extracted_fields):
    """Render structured equipment data as cards."""
    if not extracted_fields:
        return

    with st.expander("Structured Equipment Data (AI_EXTRACT)", expanded=False):
        cols = st.columns(2)
        field_labels = {
            "equipment_tags": "Equipment Tags",
            "valve_types": "Valve Types",
            "instrument_tags": "Instrument Tags",
            "safety_devices": "Safety Devices",
            "flow_direction": "Flow Direction",
            "system_type": "System Type",
        }
        i = 0
        for key, label in field_labels.items():
            value = extracted_fields.get(key, "")
            if value:
                with cols[i % 2]:
                    st.markdown(f"**{label}**")
                    if isinstance(value, list):
                        st.markdown("  \n".join(f"- {v}" for v in value))
                    else:
                        st.markdown(str(value))
                i += 1


def render_sidebar(session, diagrams):
    with st.sidebar:
        st.markdown("### Upload Diagrams")
        uploaded_files = st.file_uploader(
            "Drop P&ID images or PDFs here",
            type=["png", "jpg", "jpeg", "pdf", "bmp", "tiff", "webp"],
            accept_multiple_files=True,
            key="file_uploader",
            label_visibility="collapsed",
        )

        if uploaded_files:
            description = st.text_input(
                "Description",
                placeholder="e.g., Ammonia refrigeration system",
                label_visibility="collapsed",
            )
            if st.button("Process & Upload", use_container_width=True, type="primary"):
                for uploaded_file in uploaded_files:
                    original_name = uploaded_file.name
                    ext = os.path.splitext(original_name)[1].lower()

                    with st.status(f"Processing {original_name}...", expanded=True) as status:
                        st.write("Uploading to Snowflake stage...")
                        file_bytes = uploaded_file.read()
                        safe_name = upload_file_to_stage(session, file_bytes, original_name)

                        st.write("Extracting content with AI...")
                        if ext in PDF_EXTENSIONS:
                            extracted = extract_content_from_pdf(session, safe_name)
                            file_type = "pdf"
                        else:
                            extracted = extract_content_from_image(session, safe_name)
                            file_type = "image"

                        st.write("Extracting structured fields (AI_EXTRACT)...")
                        fields = extract_structured_fields(session, safe_name)

                        st.write("Saving metadata...")
                        save_diagram_metadata(
                            session, safe_name, file_type, extracted,
                            description or "", fields,
                        )
                        status.update(label=f"{original_name} done!", state="complete")

                st.rerun()

        st.markdown("---")
        st.markdown(f"### Loaded Diagrams ({len(diagrams)})")

        if not diagrams:
            st.caption("No diagrams uploaded yet")
        else:
            for d in diagrams:
                col1, col2 = st.columns([4, 1])
                with col1:
                    icon = "📄" if d["FILE_TYPE"] == "pdf" else "🖼️"
                    st.markdown(f"{icon} **{d['FILENAME'][:25]}**")
                    if d["DESCRIPTION"]:
                        st.caption(d["DESCRIPTION"])
                with col2:
                    if st.button("✕", key=f"del_{d['ID']}", help="Delete this diagram"):
                        delete_diagram(session, d["ID"])
                        st.rerun()

        st.markdown("---")
        if st.button("Clear Conversation", use_container_width=True):
            st.session_state.messages = []
            st.rerun()

        st.markdown("---")
        st.caption("**v2**: Cortex Agent + Cortex Search + AI_EXTRACT")
        st.caption("**Vision**: pixtral-large | **Orchestration**: auto")
        st.caption("**Storage**: Snowflake Internal Stage")


def render_header(diagrams):
    count = len(diagrams)
    if count > 0:
        badge = f'<span class="status-badge">{count} diagram{"s" if count > 1 else ""} loaded</span>'
    else:
        badge = '<span class="status-badge empty">No diagrams uploaded</span>'

    st.markdown(f"""
    <div class="main-header">
        <h1>Manufacturing GPT <span class="version-badge">v2</span></h1>
        <p>Upload P&ID diagrams and ask any question about equipment, safety, instrumentation, and process flows.</p>
        <p style="color: #93c5fd; font-size: 0.8rem; margin-top: 0.5rem;">
            Powered by Cortex Agent + Cortex Search + AI_EXTRACT
        </p>
        {badge}
    </div>
    """, unsafe_allow_html=True)


def render_question_suggestions(diagrams):
    if not diagrams:
        st.markdown("#### Get Started")
        st.markdown("Upload a P&ID diagram using the sidebar, then ask questions about it here.")
        return

    with st.expander("Suggested Questions", expanded=not st.session_state.messages):
        for category, questions in QUESTION_CATEGORIES.items():
            st.markdown(f"<div class='category-header'>{category}</div>", unsafe_allow_html=True)
            cols = st.columns(2)
            for i, q in enumerate(questions):
                with cols[i % 2]:
                    if st.button(q, key=f"sq_{category}_{i}", use_container_width=True):
                        st.session_state.selected_question = q
                        st.rerun()


def render_structured_data(diagrams):
    """Show structured fields extracted via AI_EXTRACT for each diagram."""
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

    with st.expander("Structured Equipment Data (AI_EXTRACT)", expanded=False):
        for d in diagrams:
            try:
                fields = d["EXTRACTED_FIELDS"]
            except (KeyError, IndexError):
                fields = None
            if not fields:
                continue
            if isinstance(fields, str):
                fields = json.loads(fields)

            st.markdown(f"**{d['FILENAME']}**")
            field_labels = {
                "equipment_tags": "Equipment Tags",
                "valve_types": "Valve Types",
                "instrument_tags": "Instrument Tags",
                "safety_devices": "Safety Devices",
                "flow_direction": "Flow Direction",
                "system_type": "System Type",
            }
            cols = st.columns(3)
            i = 0
            for key, label in field_labels.items():
                value = fields.get(key, "")
                if value:
                    with cols[i % 3]:
                        st.markdown(f"**{label}**")
                        if isinstance(value, list):
                            st.markdown("  \n".join(f"- `{v}`" for v in value))
                        else:
                            st.markdown(str(value))
                    i += 1
            st.markdown("---")


def handle_user_message(session, user_input, diagrams):
    """Process a user message: add to history, call agent, display response."""
    st.session_state.messages.append({"role": "user", "content": user_input})

    with st.chat_message("user"):
        st.markdown(user_input)

    with st.chat_message("assistant"):
        with st.spinner("Agent is analyzing diagrams..."):
            response = call_cortex_agent(session, st.session_state.messages)
        st.markdown(response)

    st.session_state.messages.append({"role": "assistant", "content": response})
    st.rerun()


def main():
    session = get_snowpark_session()

    if "messages" not in st.session_state:
        st.session_state.messages = []
    if "selected_question" not in st.session_state:
        st.session_state.selected_question = None

    diagrams = get_all_diagrams(session)

    render_sidebar(session, diagrams)
    render_header(diagrams)
    render_structured_data(diagrams)
    render_question_suggestions(diagrams)

    # Chat history
    if st.session_state.messages:
        st.markdown("---")

    for msg in st.session_state.messages:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])

    # Handle selected question from suggestion buttons
    selected = st.session_state.selected_question
    if selected:
        st.session_state.selected_question = None
        handle_user_message(session, selected, diagrams)

    # Chat input
    if prompt := st.chat_input("Ask about your P&ID diagrams..."):
        handle_user_message(session, prompt, diagrams)


if __name__ == "__main__":
    main()
