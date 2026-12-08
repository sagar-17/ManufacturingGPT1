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
VISION_MODEL = "claude-sonnet-4-5"  # llama4-maverick is legacy in newer accounts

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

# Page preparation / deep scan
PDF_RENDER_DPI = 200          # rasterize PDF pages before AI_EXTRACT
MAX_PDF_PAGES = 10
MAX_IMAGE_LONG_SIDE = 5000    # cap staged page images
DEEP_SCAN_GRID = 3            # 3x3 overlapping tiles per page
TILE_MIN_LONG_SIDE = 1600     # upscale small tiles to at least this
EXTRACTION_WORKERS = 6        # parallel Cortex calls per upload
OCR_MIN_WORDS = 15            # below this, OCR output on a drawing is noise
# Source resolution thresholds (long side, px). An A3 sheet at 300 DPI is ~4960 px.
LOW_RES_LONG_SIDE = 2000
GOOD_RES_LONG_SIDE = 3500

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
# Pipeline (measured on a ground-truth P&ID and on real uploads):
#   * PDFs are rasterized per page: AI_EXTRACT on a raw PDF recovered ~84% fewer
#     items than on the same page as an image, and PDFs previously skipped vision.
#   * Each page is read once whole and, with deep scan, as 3x3 overlapping
#     upscaled tiles; small instrument/valve bubbles only come through on tiles.
#     Whole-page results are always kept, so tiles can only add items.
#   * A PDF's own text layer is exact, so it is preferred over OCR.
def _image_to_png_bytes(img):
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def load_pages(file_bytes, ext):
    """Return (pages, quality). pages: [{'image': PIL.Image (L), 'text': str}]."""
    from PIL import Image

    pages, source_long_sides, vector = [], [], False
    if ext in PDF_EXTENSIONS:
        import fitz  # PyMuPDF

        doc = fitz.open(stream=file_bytes, filetype="pdf")
        for page in list(doc)[:MAX_PDF_PAGES]:
            text = page.get_text().strip()
            embedded = [doc.extract_image(i[0]) for i in page.get_images()]
            if text or not embedded:
                vector = True
            else:
                source_long_sides.append(max(max(e["width"], e["height"]) for e in embedded))
            if not text and len(embedded) == 1:
                # Scanned page: use the scan itself; re-rendering it only blurs small text.
                img = Image.open(io.BytesIO(embedded[0]["image"])).convert("L")
            else:
                pix = page.get_pixmap(dpi=PDF_RENDER_DPI, colorspace=fitz.csGRAY)
                img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
            pages.append({"image": img, "text": text})
    else:
        img = Image.open(io.BytesIO(file_bytes)).convert("L")
        source_long_sides.append(max(img.size))
        pages.append({"image": img, "text": ""})

    for p in pages:
        if max(p["image"].size) > MAX_IMAGE_LONG_SIDE:
            p["image"].thumbnail((MAX_IMAGE_LONG_SIDE, MAX_IMAGE_LONG_SIDE), Image.LANCZOS)

    worst = min(source_long_sides) if source_long_sides else None
    if worst is None:
        rating = "good"
    elif worst < LOW_RES_LONG_SIDE:
        rating = "low"
    elif worst < GOOD_RES_LONG_SIDE:
        rating = "fair"
    else:
        rating = "good"
    quality = {"rating": rating, "source_long_side_px": worst, "vector_pdf": vector, "pages": len(pages)}
    return pages, quality


def make_tiles(img, grid=DEEP_SCAN_GRID, overlap=0.15):
    from PIL import Image, ImageFilter, ImageOps

    W, H = img.size
    tw, th = W / grid, H / grid
    tiles = []
    for r in range(grid):
        for c in range(grid):
            box = (max(0, int(c * tw - tw * overlap)), max(0, int(r * th - th * overlap)),
                   min(W, int((c + 1) * tw + tw * overlap)), min(H, int((r + 1) * th + th * overlap)))
            tile = img.crop(box)
            scale = TILE_MIN_LONG_SIDE / max(tile.size)
            if scale > 1:
                tile = tile.resize((int(tile.width * scale), int(tile.height * scale)), Image.LANCZOS)
                tile = ImageOps.autocontrast(tile).filter(ImageFilter.UnsharpMask(radius=2, percent=150, threshold=3))
            tiles.append(tile)
    return tiles


def stage_work_images(session, safe_name, named_images):
    """PUT derived page/tile images under _work/<file>/ and return their stage-relative paths."""
    stem = os.path.splitext(safe_name)[0]
    tmp_dir = tempfile.mkdtemp()
    paths = []
    try:
        for name, img in named_images:
            local = os.path.join(tmp_dir, name)
            with open(local, "wb") as f:
                f.write(_image_to_png_bytes(img))
            session.file.put(f"file://{local}", f"@{DATABASE}.{SCHEMA}.{STAGE}/_work/{stem}",
                             auto_compress=False, overwrite=True)
            paths.append(f"_work/{stem}/{name}")
    finally:
        for f in os.listdir(tmp_dir):
            os.unlink(os.path.join(tmp_dir, f))
        os.rmdir(tmp_dir)
    return paths


def _ai_extract(session, stage_file, schema):
    sql = f"""
    SELECT AI_EXTRACT(
        file => TO_FILE('@{DATABASE}.{SCHEMA}.{STAGE}', ?),
        responseFormat => PARSE_JSON(?)
    ) AS result
    """
    result = session.sql(sql, params=[stage_file, json.dumps(schema)]).collect()
    raw = result[0]["RESULT"] if result else None
    if not raw:
        return {}
    parsed = json.loads(raw) if isinstance(raw, str) else raw
    return _normalize_extraction(parsed.get("response", parsed))


def _ocr(session, stage_file):
    sql = f"""
    SELECT AI_PARSE_DOCUMENT(
        TO_FILE('@{DATABASE}.{SCHEMA}.{STAGE}', ?)
    ):content::VARCHAR AS content
    """
    result = session.sql(sql, params=[stage_file]).collect()
    text = (result[0]["CONTENT"] or "") if result else ""
    # On low-resolution drawings OCR returns stray glyphs; keep it only if it has real words.
    words = re.findall(r"[A-Za-z]{3,}", text)
    return text if len(words) >= OCR_MIN_WORDS else ""


VISION_PROMPT = """Analyze this engineering diagram. Describe ONLY what you can clearly see:
1. The type of system shown (refrigeration, reactor, distillation, piping, etc.)
2. How equipment is connected (flow direction, piping layout)
3. Any symbols you recognize (valves, instruments, pumps, heat exchangers)
4. The general layout (left to right flow, top to bottom, etc.)
5. Any tables, notes, or legend information visible

Be precise and factual. Preserve all tag numbers, line numbers, and labels EXACTLY as shown.
Do NOT modify, correct, or reformat any engineering tags or identifiers."""


def _vision(session, stage_file):
    sql = f"""
    SELECT AI_COMPLETE(?, ?, TO_FILE('@{DATABASE}.{SCHEMA}.{STAGE}', ?)) AS response
    """
    result = session.sql(sql, params=[VISION_MODEL, VISION_PROMPT, stage_file]).collect()
    text = result[0]["RESPONSE"] if result else ""
    if isinstance(text, str) and text.startswith('"'):
        try:
            text = json.loads(text)
        except json.JSONDecodeError:
            pass
    return text or ""


TILE_RELATIONSHIP_SCHEMA = {k: v for k, v in RELATIONSHIP_EXTRACT_SCHEMA.items() if k != "process_flow_path"}


def merge_extractions(results):
    """Union per-key lists from several passes, de-duplicating near-identical readings."""
    merged = {}
    for res in results:
        for key, value in (res or {}).items():
            if key == "process_flow_path":
                continue
            merged.setdefault(key, [])
            for item in value or []:
                merged[key] = _add_unique(merged[key], item)
    for key in merged:
        merged[key] = merged[key][:MAX_ITEMS_PER_FIELD]
    return merged


def _norm_key(item):
    key = re.sub(r"[^A-Z0-9]", "", str(item).upper())
    # Letter O misread for zero next to digits (O301 vs 0301) is the commonest OCR slip.
    return re.sub(r"O(?=\d)|(?<=\d)O", "0", key)


def _same_reading(short, long):
    """True if `long` is `short` plus a name/description (>=2 extra letters),
    e.g. 'LV-1' vs 'LV-1 FC'; but '...-8E577' vs '...-8E577-30K' stay distinct."""
    if len(short) < 3 or short not in long:
        return False
    extra = long.replace(short, "", 1)
    return sum(ch.isalpha() for ch in extra) >= 2


def _add_unique(items, new):
    """Add `new` unless an equivalent reading exists; prefer the more complete string."""
    nk = _norm_key(new)
    for i, old in enumerate(items):
        ok = _norm_key(old)
        if nk == ok or _same_reading(nk, ok):
            return items
        if _same_reading(ok, nk):
            items[i] = new
            return items
    return items + [new]


def process_document(session, file_bytes, original_name, deep_scan=True, on_step=None):
    """Run the full extraction pipeline; returns everything save_diagram_metadata needs."""
    from concurrent.futures import ThreadPoolExecutor

    step = on_step or (lambda msg: None)
    ext = os.path.splitext(original_name)[1].lower()
    file_type = "pdf" if ext in PDF_EXTENSIONS else "image"

    step("📤 Uploading to Snowflake stage...")
    safe_name = upload_file_to_stage(session, file_bytes, original_name)

    step("🖼️ Preparing pages" + (" and deep-scan tiles..." if deep_scan else "..."))
    pages, quality = load_pages(file_bytes, ext)
    quality["deep_scan"] = deep_scan
    named = []
    for n, page in enumerate(pages, start=1):
        named.append((f"p{n}_full.png", page["image"]))
        if deep_scan:
            named += [(f"p{n}_t{i}.png", t) for i, t in enumerate(make_tiles(page["image"]))]
    staged = stage_work_images(session, safe_name, named)
    per_page = DEEP_SCAN_GRID ** 2 + 1 if deep_scan else 1

    step(f"🔬 Extracting 9 asset categories and relationships ({len(staged)} image passes)...")
    jobs = []  # (page_index, kind, fn)
    for n, page in enumerate(pages):
        full, tiles = staged[n * per_page], staged[n * per_page + 1:(n + 1) * per_page]
        jobs.append((n, "fields", lambda f=full: _ai_extract(session, f, AI_EXTRACT_SCHEMA)))
        jobs.append((n, "rels", lambda f=full: _ai_extract(session, f, RELATIONSHIP_EXTRACT_SCHEMA)))
        jobs.append((n, "vision", lambda f=full: _vision(session, f)))
        if not page["text"]:
            jobs.append((n, "ocr", lambda f=full: _ocr(session, f)))
        for t in tiles:
            jobs.append((n, "tile_fields", lambda f=t: _ai_extract(session, f, AI_EXTRACT_SCHEMA)))
            jobs.append((n, "tile_rels", lambda f=t: _ai_extract(session, f, TILE_RELATIONSHIP_SCHEMA)))

    def run(job):
        try:
            return job[0], job[1], job[2](), None
        except Exception as e:  # keep the other passes; report failures after
            return job[0], job[1], None, f"{job[1]} (page {job[0] + 1}): {str(e)[:150]}"

    with ThreadPoolExecutor(max_workers=EXTRACTION_WORKERS) as pool:
        outputs = list(pool.map(run, jobs))

    errors = [err for *_, err in outputs if err]
    by_kind = lambda kind: [out for _, k, out, err in outputs if k == kind and out]
    # Whole-page passes first so their (more complete) readings win ties.
    fields = merge_extractions(by_kind("fields") + by_kind("tile_fields"))
    relationships = merge_extractions(by_kind("rels") + by_kind("tile_rels"))
    flows = [r.get("process_flow_path") for r in by_kind("rels") if r.get("process_flow_path")]
    relationships["process_flow_path"] = " | ".join(flows)
    fields["_source_quality"] = quality

    step("📝 Assembling searchable content...")
    content_parts = []
    for n, page in enumerate(pages):
        label = f" (page {n + 1})" if len(pages) > 1 else ""
        text = page["text"] or next((o for i, k, o, _ in outputs if i == n and k == "ocr" and o), "")
        vision = next((o for i, k, o, _ in outputs if i == n and k == "vision" and o), "")
        if text:
            header = "PDF TEXT LAYER" if page["text"] else "OCR TEXT (may contain misreads on drawings)"
            content_parts.append(f"=== {header}{label} ===\n{text}\n")
        if vision:
            content_parts.append(f"=== VISUAL LAYOUT DESCRIPTION{label} ===\n{vision}\n")
    return {
        "safe_name": safe_name, "file_type": file_type, "content": "\n".join(content_parts),
        "fields": fields, "relationships": relationships, "quality": quality, "errors": errors,
    }


def _normalize_extraction(parsed):
    """Turn AI_EXTRACT values into clean lists: split on ';', drop 'None' and
    fragments without letters, and de-duplicate equivalent readings.

    De-duplication also collapses the runaway repetition the model sometimes produces.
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
            if not p or p.lower() in ("none", "n/a") or not re.search(r"[A-Za-z]", p) or len(_norm_key(p)) < 3:
                continue
            items = _add_unique(items, p)
        cleaned[key] = items[:MAX_ITEMS_PER_FIELD]
    return cleaned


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


def _document_quality(diagram):
    try:
        fields = diagram["EXTRACTED_FIELDS"]
        fields = json.loads(fields) if isinstance(fields, str) else fields
        return (fields or {}).get("_source_quality") or {}
    except (KeyError, IndexError, json.JSONDecodeError):
        return {}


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
            deep_scan = st.toggle(
                "Deep scan (tiled)", value=True,
                help="Also reads each page as 3x3 zoomed tiles to catch small instrument and valve tags. "
                     "About 10x more AI_EXTRACT calls per page; takes ~30-60s per page.",
            )
            if st.button("Process & Upload", use_container_width=True, type="primary"):
                notes = []
                for uploaded_file in uploaded_files:
                    original_name = uploaded_file.name
                    with st.status(f"Processing {original_name}...", expanded=True) as status:
                        result = process_document(
                            session, uploaded_file.read(), original_name,
                            deep_scan=deep_scan, on_step=st.write,
                        )
                        st.write("💾 Saving metadata...")
                        save_diagram_metadata(
                            session, result["safe_name"], result["file_type"], result["content"],
                            description or "", result["fields"], result["relationships"], doc_type,
                        )
                        status.update(label=f"✅ {original_name} done!", state="complete")
                    q = result["quality"]
                    if q["rating"] == "low":
                        notes.append(("warning", f"**{original_name}** is low resolution "
                                      f"({q['source_long_side_px']} px on the long side). Tags may be "
                                      f"misread or missed; for full extraction upload the original CAD PDF "
                                      f"or a scan of at least {GOOD_RES_LONG_SIDE} px (~300 DPI on A3)."))
                    if result["errors"]:
                        notes.append(("warning", f"**{original_name}**: {len(result['errors'])} extraction "
                                      f"pass(es) failed: {result['errors'][0]}"))
                st.session_state.upload_notes = notes
                st.rerun()

        for level, note in st.session_state.get("upload_notes", []):
            getattr(st, level)(note)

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
                    quality = _document_quality(d)
                    if quality.get("rating") == "low":
                        st.caption(f"⚠️ Low resolution ({quality.get('source_long_side_px')} px): "
                                   "extraction may be incomplete")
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
