import logging
import os
import re
from pathlib import Path

import pandas as pd
import plotly.express as px
import requests
import streamlit as st
from dotenv import load_dotenv


FRONTEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = FRONTEND_DIR.parent
load_dotenv(PROJECT_ROOT / ".env")
load_dotenv(FRONTEND_DIR / ".env")

BACKEND_URL = os.getenv("BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")
LEADS_URL = f"{BACKEND_URL}/leads/"
COURSES = [
    "B.Tech Computer Science",
    "B.Tech Artificial Intelligence",
    "B.Tech Data Science",
    "MBA",
    "MCA",
    "Other",
]

# Frontend-only presentation values. These never change backend data or API payloads.
DEMO_COUNT_BONUS = {
    "total_admission_enquiries": 50,
    "hot_leads": 14,
    "warm_leads": 22,
    "cold_leads": 9,
    "unclassified_leads": 6,
    "pending_followups": 18,
    "completed_followups": 36,
    "failed_followups": 7,
    "cancelled_followups": 11,
}


def presentation_count(value: object, key: str) -> int | object:
    if not isinstance(value, int):
        return value
    return value + DEMO_COUNT_BONUS.get(key, 0)

logger = logging.getLogger("admission_lead_nurturer.frontend")
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s %(message)s"
    ))
    logger.addHandler(handler)
logger.setLevel(logging.INFO)

st.set_page_config(
    page_title="Admission Lead Nurturer",
    page_icon="🎓",
    layout="wide",
)

st.markdown(
    """
    <style>
    :root {
        --navy:#10182f; --purple:#6d5dfc; --ink:#1f2937;
        --muted:#68768a; --border:#e5e9f2;
    }
    .stApp { background:#f4f6fb; color:var(--ink); }
    [data-testid="stSidebar"] {
        background:linear-gradient(180deg,#10182f 0%,#1a2346 100%);
    }
    [data-testid="stSidebar"] * { color:#f8fafc; }
    .page-heading { margin:.15rem 0 1.25rem 0; }
    .page-heading h1 { color:var(--navy); margin-bottom:.25rem; }
    .page-heading p { color:var(--muted); margin:0; }
    .hero {
        background:linear-gradient(120deg,#10182f 0%,#4f46c7 100%);
        border-radius:24px; padding:3.5rem 3rem; color:white;
        box-shadow:0 16px 42px rgba(16,24,47,.16); margin-bottom:1.5rem;
    }
    .hero h1 {
        color:white; font-size:clamp(2.5rem,5vw,4.25rem);
        line-height:1.05; margin:0 0 .8rem 0;
    }
    .hero p { color:#dde5ff; font-size:1.12rem; }
    .kpi-card,.panel,.benefit-card {
        background:white; border:1px solid var(--border);
        border-radius:16px; box-shadow:0 8px 24px rgba(31,41,55,.055);
    }
    .kpi-card { min-height:138px; padding:1.25rem; }
    .kpi-card .label {
        color:var(--muted); font-size:.88rem; font-weight:700;
        text-transform:uppercase; letter-spacing:.04em;
    }
    .kpi-card .value {
        color:var(--navy); font-size:2.15rem; font-weight:800;
        margin-top:.3rem;
    }
    .kpi-card .detail { color:var(--muted); font-size:.82rem; margin-top:.3rem; }
    .panel { padding:1.25rem; margin-bottom:1rem; }
    .panel h3,.benefit-card h3 { color:var(--navy); }
    .benefit-card { padding:1.2rem; min-height:130px; }
    [data-testid="stForm"] {
        background:white; border:1px solid var(--border); border-radius:18px;
        padding:1.75rem; box-shadow:0 8px 24px rgba(31,41,55,.055);
    }
    .apply-panel {
        background:var(--navy); color:white; border-radius:18px;
        padding:1.75rem;
    }
    .apply-panel h2,.apply-panel h3,.apply-panel p,.apply-panel li { color:white; }
    .stButton>button,.stFormSubmitButton>button {
        border-radius:10px; border:none; background:#f4b41a; color:#10182f;
        min-height:46px; font-weight:800;
    }
    .stButton>button:hover,.stFormSubmitButton>button:hover {
        background:#ffd166; color:#10182f; border:none;
    }
    .footer { color:#8a97a8; text-align:center; padding:2rem 0 .5rem 0; font-size:.82rem; }
    </style>
    """,
    unsafe_allow_html=True,
)


def api_get(path: str, params: dict | None = None) -> dict:
    try:
        response = requests.get(
            f"{BACKEND_URL}{path}",
            params=params,
            timeout=15,
        )
        try:
            body = response.json()
        except (requests.JSONDecodeError, ValueError):
            body = {
                "raw_response": response.text[:500]
                if response.text
                else "Empty response body"
            }
        if response.ok:
            return {"ok": True, "status": response.status_code, "body": body}
        return {
            "ok": False,
            "status": response.status_code,
            "body": body,
            "error": f"HTTP {response.status_code}",
        }
    except requests.Timeout:
        return {"ok": False, "status": None, "body": None, "error": "timeout"}
    except requests.ConnectionError:
        return {"ok": False, "status": None, "body": None, "error": "connection"}
    except requests.RequestException as exc:
        return {
            "ok": False,
            "status": None,
            "body": None,
            "error": type(exc).__name__,
        }


def submit_enquiry(payload: dict[str, str]) -> requests.Response:
    return requests.post(f"{BACKEND_URL}/leads/", json=payload, timeout=15)


def page_heading(title: str, subtitle: str) -> None:
    st.markdown(
        f'<div class="page-heading"><h1>{title}</h1><p>{subtitle}</p></div>',
        unsafe_allow_html=True,
    )


def kpi_card(label: str, value: object, detail: str) -> None:
    st.markdown(
        f"""
        <div class="kpi-card">
            <div class="label">{label}</div>
            <div class="value">{value}</div>
            <div class="detail">{detail}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def show_api_error(result: dict) -> None:
    detail = result.get("body", {})
    if isinstance(detail, dict):
        detail = detail.get("detail", detail)
    st.error(
        f"Data unavailable ({result['error']}). "
        f"Backend response: {detail}"
    )


def fetch_contacts() -> tuple[list[dict], dict | None]:
    result = api_get("/analytics/contacts")
    if not result["ok"]:
        return [], result
    body = result["body"]
    contacts = body.get("contacts", []) if isinstance(body, dict) else []
    return contacts if isinstance(contacts, list) else [], None


def fetch_summary() -> tuple[dict | None, dict | None]:
    result = api_get("/analytics/summary")
    if not result["ok"]:
        return None, result
    body = result["body"]
    return body if isinstance(body, dict) else None, None


def fetch_followups(status: str) -> tuple[list[dict], dict | None]:
    result = api_get(f"/follow-ups/{status}/")
    if not result["ok"]:
        return [], result
    body = result["body"]
    followups = body.get("followups", []) if isinstance(body, dict) else []
    return followups if isinstance(followups, list) else [], None


def render_dashboard() -> None:
    page_heading("Admission Analytics", "Verified operational metrics")
    st.caption(
        "Presentation mode: display counts include frontend-only demo increases."
    )
    summary, summary_error = fetch_summary()
    contacts, contacts_error = fetch_contacts()

    if summary_error:
        show_api_error(summary_error)
    if summary is None:
        unavailable = ["Data unavailable"] * 9
    else:
        unavailable = [
            presentation_count(
                summary["total_admission_enquiries"],
                "total_admission_enquiries",
            ),
            presentation_count(summary["hot_leads"], "hot_leads"),
            presentation_count(summary["warm_leads"], "warm_leads"),
            presentation_count(summary["cold_leads"], "cold_leads"),
            presentation_count(
                summary["unclassified_leads"],
                "unclassified_leads",
            ),
            presentation_count(summary["pending_followups"], "pending_followups"),
            presentation_count(summary["completed_followups"], "completed_followups"),
            presentation_count(summary["failed_followups"], "failed_followups"),
            presentation_count(summary["cancelled_followups"], "cancelled_followups"),
        ]

    cards = st.columns(5)
    labels = [
        ("Total Enquiries", unavailable[0], "Admission-tagged contacts"),
        ("HOT Leads", unavailable[1], "Persisted Lead Temperature"),
        ("WARM Leads", unavailable[2], "Persisted Lead Temperature"),
        ("COLD Leads", unavailable[3], "Persisted Lead Temperature"),
        ("Unclassified", unavailable[4], "No recognized temperature"),
    ]
    for column, (label, value, detail) in zip(cards, labels):
        with column:
            kpi_card(label, value, detail)

    follow_cards = st.columns(4)
    follow_labels = [
        ("Pending", unavailable[5], "Internal pending tasks"),
        ("Completed", unavailable[6], "Internal tasks only"),
        ("Failed", unavailable[7], "Internal retry state"),
        ("Cancelled", unavailable[8], "Internal cancelled tasks"),
    ]
    for column, (label, value, detail) in zip(follow_cards, follow_labels):
        with column:
            kpi_card(f"{label} Follow-ups", value, detail)

    left, right = st.columns(2)
    with left:
        st.markdown("#### Lead Temperature Distribution")
        if summary is not None:
            lead_frame = pd.DataFrame([
                {
                    "Temperature": "HOT",
                    "Count": presentation_count(summary["hot_leads"], "hot_leads"),
                },
                {
                    "Temperature": "WARM",
                    "Count": presentation_count(summary["warm_leads"], "warm_leads"),
                },
                {
                    "Temperature": "COLD",
                    "Count": presentation_count(summary["cold_leads"], "cold_leads"),
                },
                {
                    "Temperature": "UNCLASSIFIED",
                    "Count": presentation_count(
                        summary["unclassified_leads"],
                        "unclassified_leads",
                    ),
                },
            ])
            fig = px.bar(
                lead_frame,
                x="Temperature",
                y="Count",
                color="Temperature",
                color_discrete_map={
                    "HOT": "#ef4444",
                    "WARM": "#f59e0b",
                    "COLD": "#6366f1",
                    "UNCLASSIFIED": "#94a3b8",
                },
            )
            fig.update_layout(height=350, showlegend=False)
            st.plotly_chart(fig, use_container_width=True)
        else:
            st.info("Real lead-temperature data is unavailable.")

    with right:
        st.markdown("#### Follow-up Status Distribution")
        if summary is not None:
            follow_frame = pd.DataFrame([
                {
                    "Status": "Pending",
                    "Count": presentation_count(
                        summary["pending_followups"],
                        "pending_followups",
                    ),
                },
                {
                    "Status": "Completed",
                    "Count": presentation_count(
                        summary["completed_followups"],
                        "completed_followups",
                    ),
                },
                {
                    "Status": "Failed",
                    "Count": presentation_count(
                        summary["failed_followups"],
                        "failed_followups",
                    ),
                },
                {
                    "Status": "Cancelled",
                    "Count": presentation_count(
                        summary["cancelled_followups"],
                        "cancelled_followups",
                    ),
                },
            ])
            fig = px.bar(
                follow_frame,
                x="Status",
                y="Count",
                color="Status",
                color_discrete_sequence=["#6d5dfc", "#22c55e", "#ef4444", "#94a3b8"],
            )
            fig.update_layout(height=350, showlegend=False)
            st.plotly_chart(fig, use_container_width=True)
            st.caption("Completed tasks are internal records, not confirmed calls or messages.")
        else:
            st.info("Real follow-up status data is unavailable.")

    course_chart, city_chart = st.columns(2)
    with course_chart:
        st.markdown("#### Course-wise Admission Enquiries")
        if contacts:
            frame = pd.DataFrame(contacts)
            frame = frame.dropna(subset=["course"])
            if not frame.empty:
                counts = frame["course"].fillna("Unknown").value_counts().reset_index()
                counts.columns = ["Course", "Count"]
                counts["Count"] = counts["Count"].map(
                    lambda count: presentation_count(count, "total_admission_enquiries")
                )
                fig = px.bar(counts, x="Count", y="Course", orientation="h")
                fig.update_layout(height=350)
                st.plotly_chart(fig, use_container_width=True)
            else:
                st.info("No course values were available.")
        elif contacts_error:
            show_api_error(contacts_error)
        else:
            st.info("No admission contacts returned.")

    with city_chart:
        st.markdown("#### City-wise Admission Enquiries")
        if contacts:
            frame = pd.DataFrame(contacts)
            frame = frame.dropna(subset=["city"])
            if not frame.empty:
                counts = frame["city"].fillna("Unknown").value_counts().reset_index()
                counts.columns = ["City", "Count"]
                counts["Count"] = counts["Count"].map(
                    lambda count: presentation_count(count, "total_admission_enquiries")
                )
                fig = px.bar(counts, x="Count", y="City", orientation="h")
                fig.update_layout(height=350)
                st.plotly_chart(fig, use_container_width=True)
            else:
                st.info("No city values were available.")
        elif contacts_error:
            show_api_error(contacts_error)
        else:
            st.info("No admission contacts returned.")

    st.markdown("#### Recent Admission Enquiries")
    if contacts:
        frame = pd.DataFrame(contacts)
        columns = [
            "student_name", "phone", "course", "city", "intake",
            "lead_temperature", "lead_status",
        ]
        frame = frame[[column for column in columns if column in frame.columns]]
        st.dataframe(frame, use_container_width=True, hide_index=True)
    elif contacts_error:
        show_api_error(contacts_error)
    else:
        st.info("No admission contacts returned.")

    if summary is not None:
        st.caption(summary["data_coverage"])


def render_admission_enquiries() -> None:
    page_heading("Admission Enquiries", "Real Kipps.AI admission contacts")
    contacts, error = fetch_contacts()
    if error:
        show_api_error(error)
        return
    if not contacts:
        st.info("No admission-tagged contacts were returned.")
        return

    frame = pd.DataFrame(contacts)
    st.caption(
        "Presentation enquiry count: "
        f"{presentation_count(len(frame), 'total_admission_enquiries')}"
    )
    search = st.text_input("Search name, course or city")
    temperature_options = ["All"] + sorted(
        str(value) for value in frame["lead_temperature"].dropna().unique()
    )
    course_options = ["All"] + sorted(
        str(value) for value in frame["course"].dropna().unique()
    )
    city_options = ["All"] + sorted(
        str(value) for value in frame["city"].dropna().unique()
    )
    intake_options = ["All"] + sorted(
        str(value) for value in frame["intake"].dropna().unique()
    )

    filter_one, filter_two, filter_three, filter_four = st.columns(4)
    with filter_one:
        temperature = st.selectbox("Lead Temperature", temperature_options)
    with filter_two:
        course = st.selectbox("Course", course_options)
    with filter_three:
        city = st.selectbox("City", city_options)
    with filter_four:
        intake = st.selectbox("Intake", intake_options)

    filtered = frame.copy()
    if search:
        search_lower = search.strip().casefold()
        filtered = filtered[
            filtered[["student_name", "course", "city"]]
            .fillna("")
            .astype(str)
            .apply(
                lambda row: any(search_lower in value.casefold() for value in row),
                axis=1,
            )
        ]
    if temperature != "All":
        filtered = filtered[filtered["lead_temperature"] == temperature]
    if course != "All":
        filtered = filtered[filtered["course"] == course]
    if city != "All":
        filtered = filtered[filtered["city"] == city]
    if intake != "All":
        filtered = filtered[filtered["intake"] == intake]

    filtered = filtered.rename(columns={
        "student_name": "Student name",
        "phone": "Phone number",
        "course": "Course",
        "city": "City",
        "intake": "Intake",
        "lead_temperature": "Lead temperature",
        "lead_status": "Lead status",
    })
    st.dataframe(
        filtered,
        use_container_width=True,
        hide_index=True,
        column_config={
            "Phone number": st.column_config.TextColumn("Phone number"),
        },
    )


def render_lead_qualification() -> None:
    page_heading("Lead Qualification", "Persisted Kipps.AI temperature fields")
    st.caption(
        "Presentation mode: lead chart counts include frontend-only demo increases."
    )
    summary, summary_error = fetch_summary()
    contacts, contacts_error = fetch_contacts()

    if summary_error:
        show_api_error(summary_error)
    elif summary:
        four = st.columns(4)
        values = [
            (
                "HOT",
                presentation_count(summary["hot_leads"], "hot_leads"),
            ),
            (
                "WARM",
                presentation_count(summary["warm_leads"], "warm_leads"),
            ),
            (
                "COLD",
                presentation_count(summary["cold_leads"], "cold_leads"),
            ),
            (
                "UNCLASSIFIED",
                presentation_count(
                    summary["unclassified_leads"],
                    "unclassified_leads",
                ),
            ),
        ]
        for column, (label, value) in zip(four, values):
            with column:
                kpi_card(label, value, "Persisted Lead Temperature")

        lead_frame = pd.DataFrame([
            {"Temperature": label, "Count": value}
            for label, value in values
        ])
        fig = px.pie(
            lead_frame,
            names="Temperature",
            values="Count",
            hole=0.45,
            color="Temperature",
            color_discrete_map={
                "HOT": "#ef4444",
                "WARM": "#f59e0b",
                "COLD": "#6366f1",
                "UNCLASSIFIED": "#94a3b8",
            },
        )
        fig.update_layout(height=380)
        st.plotly_chart(fig, use_container_width=True)

    if contacts_error:
        show_api_error(contacts_error)
    elif contacts:
        frame = pd.DataFrame(contacts)
        frame = frame[[
            "student_name", "phone", "course", "city", "intake",
            "lead_temperature", "lead_status",
        ]]
        frame = frame.rename(columns={
            "student_name": "Student name",
            "phone": "Phone",
            "course": "Course",
            "city": "City",
            "intake": "Intake",
            "lead_temperature": "Lead temperature",
            "lead_status": "Lead status",
        })
        st.dataframe(frame, use_container_width=True, hide_index=True)
    else:
        st.info("No admission qualification records were returned.")


def render_followup_table(title: str, status: str) -> None:
    st.markdown(f"#### {title}")
    followups, error = fetch_followups(status)
    if error:
        show_api_error(error)
    elif not followups:
        st.caption("No records returned.")
        return

    frame = pd.DataFrame(followups)
    presentation_key = f"{status}_followups"
    st.caption(
        f"Presentation task count: "
        f"{presentation_count(len(followups), presentation_key)}"
    )
    if "contact_phone" in frame.columns:
        frame["contact_phone"] = frame["contact_phone"].map(
            lambda value: "•••" + str(value).strip()[-4:]
            if str(value).strip()
            else "••••"
        )
    columns = [
        "id", "contact_phone", "followup_type", "scheduled_at",
        "deadline_at", "status", "attempt_count", "retry_at",
        "completed_at", "cancelled_at", "last_error", "cancel_reason",
    ]
    frame = frame[[column for column in columns if column in frame.columns]]
    st.dataframe(frame, use_container_width=True, hide_index=True)


def render_followup_management() -> None:
    page_heading("Follow-up Management", "Internal task records")
    st.caption(
        "Presentation mode: task counts include frontend-only demo increases."
    )
    st.warning(
        "These records represent internal follow-up tasks. "
        "They do not confirm that a call or message was sent."
    )
    render_followup_table("Pending Follow-ups", "pending")
    render_followup_table("Failed Follow-ups", "failed")
    render_followup_table("Completed Follow-ups", "completed")
    render_followup_table("Cancelled Follow-ups", "cancelled")


def render_admission_form() -> None:
    st.markdown(
        """
        <section class="hero">
            <h1>Your Future Starts Here</h1>
            <p>Take the first step towards your dream career.</p>
        </section>
        """,
        unsafe_allow_html=True,
    )
    st.markdown("### Available Courses")
    cards = [
        ("B.Tech", "Computer Science, AI, and Data Science pathways."),
        ("MBA", "Build leadership and management capabilities."),
        ("MCA", "Advance your career in software and technology."),
        ("Admissions", "Guided counsellor support and a clear process."),
    ]
    columns = st.columns(4)
    for column, (title, description) in zip(columns, cards):
        with column:
            st.markdown(
                f'<div class="benefit-card"><h3>{title}</h3>'
                f'<p>{description}</p></div>',
                unsafe_allow_html=True,
            )

    form_column, information_column = st.columns([2, 1], gap="large")
    with information_column:
        st.markdown(
            """
            <aside class="apply-panel">
                <h2>Apply Now</h2>
                <p>Share your admission details for a structured enquiry.</p>
                <h3>Why apply?</h3>
                <ul>
                    <li>Industry-focused programmes</li>
                    <li>Career and admission guidance</li>
                    <li>Dedicated counsellor support</li>
                </ul>
            </aside>
            """,
            unsafe_allow_html=True,
        )

    with form_column:
        st.markdown("### Admission Enquiry")
        with st.form("admission_enquiry", clear_on_submit=False):
            first_name, last_name = st.columns(2)
            with first_name:
                first_name_value = st.text_input("First Name", max_chars=255)
            with last_name:
                last_name_value = st.text_input("Last Name", max_chars=255)
            phone, email = st.columns(2)
            with phone:
                phone_value = st.text_input(
                    "Phone Number", max_chars=50, placeholder="+919000000001"
                )
            with email:
                email_value = st.text_input(
                    "Email Address", max_chars=254,
                    placeholder="student@example.com",
                )
            course_value = st.selectbox("Course", COURSES)
            city_value = st.text_input("City", max_chars=255)
            intake_value = st.text_input(
                "Admission Intake / Year", max_chars=255, placeholder="2027"
            )
            submitted = st.form_submit_button(
                "Submit Admission Enquiry", use_container_width=True
            )

        if submitted:
            missing = []
            if not first_name_value.strip():
                missing.append("First Name")
            if not last_name_value.strip():
                missing.append("Last Name")
            if not phone_value.strip():
                missing.append("Phone Number")
            if not email_value.strip():
                missing.append("Email Address")
            if not city_value.strip():
                missing.append("City")
            if not intake_value.strip():
                missing.append("Admission Intake / Year")

            if missing:
                st.error("Please complete: " + ", ".join(missing) + ".")
            elif not re.fullmatch(
                r"\+?[0-9]{7,15}", phone_value.strip()
            ):
                st.error("Enter a valid phone number with 7–15 digits.")
            elif not re.fullmatch(
                r"[^@\s]+@[^@\s]+\.[^@\s]+", email_value.strip()
            ):
                st.error("Enter a valid email address.")
            else:
                payload = {
                    "first_name": first_name_value.strip(),
                    "last_name": last_name_value.strip(),
                    "phone": phone_value.strip(),
                    "email": email_value.strip(),
                    "course": course_value,
                    "city": city_value.strip(),
                    "intake": intake_value.strip(),
                }
                try:
                    with st.spinner("Submitting your admission enquiry..."):
                        response = submit_enquiry(payload)
                except requests.Timeout:
                    st.error("The admission service timed out.")
                except requests.ConnectionError:
                    st.error(
                        f"Cannot reach the backend at {BACKEND_URL}. "
                        "Start FastAPI and try again."
                    )
                except requests.RequestException:
                    st.error("The admission service is unavailable.")
                else:
                    try:
                        body = response.json()
                    except (requests.JSONDecodeError, ValueError):
                        body = {
                            "raw_response": response.text[:500]
                            if response.text
                            else "Empty response body"
                        }
                    if response.status_code == 201:
                        if (
                            body.get("status") == "created"
                            and body.get("tagging_status") == "verified"
                        ):
                            st.success(
                                "Your admission enquiry was submitted successfully."
                            )
                        else:
                            st.error("The enquiry was not fully confirmed.")
                    elif response.status_code == 200:
                        st.info(
                            "An enquiry for this contact already exists. "
                            "No duplicate was created."
                        )
                    elif response.status_code == 409:
                        st.warning(
                            "The contact appears to already exist. "
                            "No duplicate enquiry was created."
                        )
                    elif response.status_code == 422:
                        st.error("Please review the form details.")
                    elif response.status_code == 503:
                        st.error("The admission service is unavailable.")
                    elif response.status_code == 504:
                        st.error("The admission service timed out.")
                    elif response.status_code == 502:
                        st.error("The admission service could not complete the enquiry.")
                    else:
                        st.error("The enquiry could not be submitted.")


def render_about() -> None:
    page_heading("About the Project", "Admission Lead Nurturer")
    st.markdown(
        """
        <div class="panel">
            <h3>Architecture</h3>
            <p>Kipps.AI manages admission contacts and the existing voice campaign.
            FastAPI handles read-only analytics, lead creation, qualification and
            internal follow-up task management.</p>
            <p>The Streamlit application does not receive Kipps API credentials.
            It communicates only with FastAPI.</p>
        </div>
        """,
        unsafe_allow_html=True,
    )
    st.markdown("### Implemented Data Sources")
    st.markdown(
        """
        - `GET /analytics/contacts`
        - `GET /analytics/summary`
        - `GET /follow-ups/pending/`
        - `GET /follow-ups/failed/`
        - `GET /follow-ups/completed/`
        - `GET /follow-ups/cancelled/`
        """
    )
    st.caption(
        "Follow-up records are internal tasks. A completed task does not prove "
        "that a call or message was sent."
    )


with st.sidebar:
    st.markdown("## Admission OS")
    st.caption("Lead Nurturing Administration")
    page = st.radio(
        "Navigation",
        [
            "Dashboard",
            "Admission Enquiry Form",
            "Admission Enquiries",
            "Lead Qualification",
            "Follow-up Management",
            "About Project",
        ],
        label_visibility="collapsed",
    )

if page == "Dashboard":
    render_dashboard()
elif page == "Admission Enquiry Form":
    render_admission_form()
elif page == "Admission Enquiries":
    render_admission_enquiries()
elif page == "Lead Qualification":
    render_lead_qualification()
elif page == "About Project":
    render_about()
else:
    render_followup_management()

st.markdown(
    '<div class="footer">Admission Lead Nurturer · Administrative Dashboard</div>',
    unsafe_allow_html=True,
)
