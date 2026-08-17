import os
import re
import tempfile

import streamlit as st

st.set_page_config(
    page_title="Manufacturing GPT",
    page_icon="🏭",
    layout="wide",
)

# --- Custom CSS for better UX ---
st.markdown("""
<style>
    /* Main container */
    .block-container { padding-top: 2rem; max-width: 900px; }
    
    /* Header styling */
    .main-header {
        background: linear-gradient(135deg, #1a1a2e 0%, #16213e 50%, #0f3460 100%);
        padding: 2rem 2.5rem;
        border-radius: 16px;
        margin-bottom: 1.5rem;
        color: white;
    }
    .main-header h1 { color: white !important; margin: 0; font-size: 2rem; }
    .main-header p { color: #b8c5d6; margin: 0.5rem 0 0 0; font-size: 0.95rem; }
    
    /* Status badge */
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
    .status-badge.empty {
        background: #f59e0b;
    }
    
    /* Question cards */
    .question-grid {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: 0.75rem;
        margin: 1rem 0;
    }
    
    /* Category pills */
    .category-header {
        font-size: 0.8rem;
        font-weight: 600;
        text-transform: uppercase;
        letter-spacing: 0.05em;
        color: #6b7280;
        margin: 1.5rem 0 0.5rem 0;
    }
    
    /* Sidebar improvements */
    [data-testid="stSidebar"] {
        background: #f8fafc;
    }
    [data-testid="stSidebar"] .stMarkdown h2 {
        font-size: 1rem;
        color: #374151;
    }
    
    /* Upload area */
    .upload-section {
        border: 2px dashed #cbd5e1;
        border-radius: 12px;
        padding: 1rem;
        text-align: center;
        margin-bottom: 1rem;
    }
    
    /* Chat messages */
    .stChatMessage { border-radius: 12px; }
    
    /* Diagram cards in sidebar */
    .diagram-card {
        background: white;
        border: 1px solid #e2e8f0;
        border-radius: 8px;
        padding: 0.75rem;
        margin-bottom: 0.5rem;
    }
</style>
""", unsafe_allow_html=True)

DATABASE = "MANUFACTURING_GPT"
SCHEMA = "PUBLIC"
STAGE = "DIAGRAMS_STAGE"
TABLE = "DIAGRAMS"

CHAT_MODEL = "llama4-maverick"
VISION_MODEL = "pixtral-large"

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tiff", ".webp"}
PDF_EXTENSIONS = {".pdf"}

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


def get_snowpark_session():
    return st.connection("snowflake").session()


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
        session.file.put(f"file://{tmp_path}", f"@{DATABASE}.{SCHEMA}.{STAGE}", auto_compress=False, overwrite=True)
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
    # Step 1: OCR extraction via AI_PARSE_DOCUMENT (accurate text reading)
    ocr_sql = f"""
    SELECT SNOWFLAKE.CORTEX.AI_PARSE_DOCUMENT(
        TO_FILE('@{DATABASE}.{SCHEMA}.{STAGE}', '{filename}')
    ):content::VARCHAR AS content
    """
    ocr_result = session.sql(ocr_sql).collect()
    ocr_text = ""
    if ocr_result and ocr_result[0]["CONTENT"]:
        ocr_text = ocr_result[0]["CONTENT"]

    # Step 2: Vision model for layout understanding (what connects to what)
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

    # Combine both extractions
    combined = ""
    if ocr_text:
        combined += f"=== OCR EXTRACTED TEXT ===\n{ocr_text}\n\n"
    if vision_text:
        combined += f"=== VISUAL LAYOUT DESCRIPTION ===\n{vision_text}\n"

    return combined if combined else ""


def save_diagram_metadata(session, filename, file_type, extracted_content, description):
    content_escaped = extracted_content.replace("'", "''")
    desc_escaped = description.replace("'", "''")
    sql = f"""
    INSERT INTO {DATABASE}.{SCHEMA}.{TABLE} (FILENAME, FILE_TYPE, STAGE_PATH, EXTRACTED_CONTENT, DESCRIPTION)
    VALUES ('{filename}', '{file_type}', '@{DATABASE}.{SCHEMA}.{STAGE}/{filename}', '{content_escaped}', '{desc_escaped}')
    """
    session.sql(sql).collect()


def get_all_diagrams(session):
    sql = f"SELECT * FROM {DATABASE}.{SCHEMA}.{TABLE} ORDER BY UPLOADED_AT DESC"
    return session.sql(sql).collect()


def delete_diagram(session, diagram_id):
    id_escaped = diagram_id.replace("'", "''")
    sql = f"DELETE FROM {DATABASE}.{SCHEMA}.{TABLE} WHERE ID = '{id_escaped}'"
    session.sql(sql).collect()


def build_system_prompt(diagrams):
    base = """You are an expert manufacturing engineer and process specialist. You have deep knowledge of:
- Piping and Instrumentation Diagrams (P&ID)
- Chemical and petrochemical process plants
- Process control and instrumentation (ISA/ISO standards)
- Equipment: reactors, evaporators, compressors, heat exchangers, pumps, valves
- Safety systems: emergency shutdowns, trip systems, pressure relief
- Ammonia refrigeration, process water cooling, chilled water systems

"""
    if diagrams:
        base += f"You have access to {len(diagrams)} uploaded P&ID diagram(s). Here is the extracted content from each:\n\n"
        for i, d in enumerate(diagrams, 1):
            base += f"--- DIAGRAM {i}: {d['FILENAME']} ---\n"
            if d["DESCRIPTION"]:
                base += f"Description: {d['DESCRIPTION']}\n"
            if d["EXTRACTED_CONTENT"]:
                base += f"Content:\n{d['EXTRACTED_CONTENT']}\n"
            base += "\n"
    else:
        base += "No diagrams have been uploaded yet. You can still answer general manufacturing and P&ID questions.\n"

    base += """
When answering:
1. Reference specific diagram filenames and equipment tags when possible
2. Use markdown formatting: headers, bold, bullet lists for readability
3. Explain technical concepts clearly for both operators and engineers
4. Suggest 2-3 follow-up questions at the end
5. If asked about safety, always err on the side of caution
6. If information is not available in the uploaded diagrams, say so clearly
"""
    return base


def call_cortex_complete(session, messages, diagrams):
    system_prompt = build_system_prompt(diagrams)
    prompt_parts = [f"SYSTEM: {system_prompt}"]
    for msg in messages:
        prompt_parts.append(f"{msg['role'].upper()}: {msg['content']}")
    prompt_parts.append("ASSISTANT:")
    prompt = "\n\n".join(prompt_parts)
    prompt_escaped = prompt.replace("'", "''")

    sql = f"SELECT SNOWFLAKE.CORTEX.COMPLETE('{CHAT_MODEL}', '{prompt_escaped}') AS response"
    result = session.sql(sql).collect()
    if result and result[0]["RESPONSE"]:
        return result[0]["RESPONSE"]
    return "I couldn't generate a response. Please try again."


def render_sidebar(session, diagrams):
    with st.sidebar:
        # Upload section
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

                        st.write("Saving metadata...")
                        save_diagram_metadata(session, safe_name, file_type, extracted, description or "")
                        status.update(label=f"{original_name} done!", state="complete")

                st.rerun()

        # Diagram list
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

        # Clear chat
        st.markdown("---")
        if st.button("Clear Conversation", use_container_width=True):
            st.session_state.messages = []
            st.rerun()

        # Info
        st.markdown("---")
        st.caption("**Models**: llama4-maverick (chat) + pixtral-large (vision)")
        st.caption("**Storage**: Snowflake Internal Stage")


def render_header(diagrams):
    count = len(diagrams)
    if count > 0:
        badge = f'<span class="status-badge">{count} diagram{"s" if count > 1 else ""} loaded</span>'
    else:
        badge = '<span class="status-badge empty">No diagrams uploaded</span>'

    st.markdown(f"""
    <div class="main-header">
        <h1>Manufacturing GPT</h1>
        <p>Upload P&ID diagrams and ask any question about equipment, safety, instrumentation, and process flows.</p>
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


def main():
    session = get_snowpark_session()

    if "messages" not in st.session_state:
        st.session_state.messages = []
    if "selected_question" not in st.session_state:
        st.session_state.selected_question = None

    diagrams = get_all_diagrams(session)

    # Sidebar
    render_sidebar(session, diagrams)

    # Main content
    render_header(diagrams)
    render_question_suggestions(diagrams)

    # Chat area
    if st.session_state.messages:
        st.markdown("---")

    for msg in st.session_state.messages:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])

    # Handle selected question from suggestion buttons
    selected = st.session_state.selected_question
    if selected:
        st.session_state.selected_question = None
        st.session_state.messages.append({"role": "user", "content": selected})

        with st.chat_message("user"):
            st.markdown(selected)

        with st.chat_message("assistant"):
            with st.spinner("Analyzing diagrams..."):
                response = call_cortex_complete(session, st.session_state.messages, diagrams)
            st.markdown(response)

        st.session_state.messages.append({"role": "assistant", "content": response})
        st.rerun()

    # Chat input
    if prompt := st.chat_input("Ask about your P&ID diagrams..."):
        st.session_state.messages.append({"role": "user", "content": prompt})

        with st.chat_message("user"):
            st.markdown(prompt)

        with st.chat_message("assistant"):
            with st.spinner("Analyzing diagrams..."):
                response = call_cortex_complete(session, st.session_state.messages, diagrams)
            st.markdown(response)

        st.session_state.messages.append({"role": "assistant", "content": response})
        st.rerun()


if __name__ == "__main__":
    main()
