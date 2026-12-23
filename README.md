# Admission Lead Nurturer

Admission Lead Nurturer is a FastAPI backend for capturing admission enquiries, qualifying leads with deterministic rule-based logic, synchronizing lead data to Kipps.AI, and persisting internal follow-up tasks in SQLite.

Kipps.AI manages admission contacts and the existing voice campaign. This project does not replace or change that campaign configuration. It provides FastAPI operations for lead handling, internal SQLite follow-up management, and separate Kipps.AI WhatsApp API endpoints.

## Problem Statement

Admissions teams need a consistent way to capture enquiry details, identify near-term versus low-intent prospects, update the CRM accurately, and schedule appropriate follow-up work. Manual processes are difficult to audit and can update the wrong contact or send duplicate follow-ups.

## Proposed Solution

The application provides:

- Validated admission enquiry and qualification inputs.
- Rule-based HOT, WARM, and COLD lead classification.
- Exact-phone-match updates in Kipps.AI with update verification.
- Idempotent, temperature-based follow-up scheduling.
- SQLite persistence, worker leasing, retries, cancellation, and opt-out handling.
- Opt-in WhatsApp template discovery and sending through Kipps.AI. WhatsApp is not part of the active hackathon demonstration.

## Key Features

- Admission lead creation in Kipps.AI.
- Rule-based qualification by intent and timeline.
- Missing-information detection and clarification prompts.
- Lead status and temperature synchronization.
- HOT follow-up: immediate counsellor escalation task.
- WARM follow-up: brochure, fee reminder, and conditional counsellor follow-up tasks.
- COLD follow-up: one gentle information reminder after seven days.
- Persistent processing state and internal action records.
- Duplicate task prevention and contact-isolated opt-out/cancellation.
- Kipps WhatsApp agent, template, field, and conversation endpoints.
- Approved-template WhatsApp sending with sending disabled by default. These endpoints are available but are not part of the active hackathon demonstration.
- Sensitive response-field redaction and sanitized integration errors.

## Implemented Versus Planned

**Implemented**

- FastAPI routes for health, CRM connection checks, lead qualification, follow-up tasks, and WhatsApp APIs.
- WhatsApp endpoints are implemented but are outside the active hackathon demonstration.
- SQLite follow-up tables and migration support.
- Background follow-up worker and retry/lease logic.
- Internal action-record execution; no external call or message is sent by the worker.
- Guarded Kipps WhatsApp sending.

**Not Implemented**

- Automatic WhatsApp follow-up from the background worker.
- Actual inbound/outbound call placement.
- Lead persistence in SQLite; lead records are persisted in Kipps.AI.
- Authentication or authorization on FastAPI routes.
- Production deployment configuration or migrations framework.

## System Architecture

```text
Existing Kipps.AI voice campaign
  |- manages admission contacts
  '- manages campaign/voice automation

Client
  |
  v
FastAPI backend
  |- lead creation and admission-data updates
  |- deterministic lead qualification
  |- exact-phone Kipps.AI contact synchronization
  |- optional Kipps.AI WhatsApp API integration
  |- FollowUpService
  |    |- SQLite persistence
  |    '- idempotent follow-up scheduling
  '- FollowUpWorker
       |- due-task leasing and status-condition checks
       |- retry handling
       '- creates internal action records only
```

Kipps.AI manages admission contacts and the existing voice campaign. The FastAPI backend handles lead creation, qualification, contact synchronization, and internal SQLite follow-up task management. The background worker creates internal action records; it does not independently place calls or send messages. WhatsApp endpoints exist, but WhatsApp is not part of the active hackathon demonstration.

Lead details and qualification fields are stored in Kipps.AI. Follow-up task state, preferences, lead scheduling state, and generated action records are stored locally in SQLite.

## Lead Qualification and Follow-Up Mapping

The rule-based qualifier maps evidence to:

- **HOT / Qualified:** strong application intent combined with a near-term timeline. This creates one `counsellor_escalation_call` task due immediately, with a five-minute deadline.
- **WARM / Follow Up Warm:** genuine interest, not-ready-but-interested responses, strong interest without near-term readiness, or conflicting readiness statements. This creates `brochure_follow_up` immediately, `fee_reminder` after 24 hours, and `counsellor_follow_up` after 48 hours. The counsellor task requires the contact to remain `Follow Up Warm`.
- **COLD / Low Intent:** explicit low intent or not-ready responses with no positive-interest signal. This creates one `gentle_admission_information_reminder` scheduled seven days later.

The qualifier raises insufficient-information evidence instead of classifying leads when no positive or low-intent signal is present. Annual budget is recorded for context and does not determine temperature.

## Technology Stack

- Python 3
- FastAPI
- Pydantic
- HTTPX
- SQLite
- python-dotenv
- Uvicorn
- Python `unittest` test framework
- Streamlit
- Plotly
- Pandas
- Kipps.AI Contacts and WhatsApp APIs

## Database Design

Default database path: `followups.sqlite3` in the project root. It is configurable with `FOLLOWUPS_DB_PATH`.

Existing lead records are not persisted by this database. The application creates or updates leads in Kipps.AI and uses exact normalized-phone matching. SQLite persists only follow-up and preference state.

### `followups`

Primary key: `id`

Columns include `generation_id`, `normalized_phone`, `contact_phone`, `followup_type`, `scheduled_at`, `deadline_at`, `status`, `completed_at`, `cancelled_at`, `condition_required_status`, `created_at`, `attempt_count`, `retry_at`, `claimed_at`, `worker_id`, `last_error`, and `cancel_reason`.

The status constraint allows `pending`, `processing`, `completed`, `cancelled`, and `failed`. A unique partial index prevents two pending records of the same follow-up type for the same normalized phone.

### `followup_preferences`

Primary key: `normalized_phone`

Stores `contact_phone`, `opted_out`, and `updated_at`. It controls future scheduling and cancellation of pending tasks.

### `followup_actions`

Primary key: `id`; unique relationship to `source_followup_id`

Stores generated internal action records: `source_followup_id`, `action_type`, `contact_phone`, and `created_at`.

### `followup_lead_state`

Primary key: `normalized_phone`

Stores `lead_temperature`, `lead_status`, `generation_id`, and `updated_at`. It supports idempotent scheduling and invalidates or replaces prior task generations as lead state changes.

## API Documentation

When the server is running, interactive API documentation is available at:

- Swagger UI: `http://127.0.0.1:8000/docs`
- OpenAPI JSON: `http://127.0.0.1:8000/openapi.json`

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/` | Basic application status |
| GET | `/health` | Health check |
| GET | `/kipps/test-connection` | Test Kipps.AI API configuration |
| GET | `/whatsapp/agents/` | List Kipps WhatsApp agents |
| GET | `/whatsapp/templates/` | List templates, optionally by agent UUID |
| GET | `/whatsapp/template-fields/` | Inspect template fields |
| POST | `/whatsapp/send-template/` | Send a guarded approved template |
| GET | `/whatsapp/conversations/` | Search conversations by E.164 phone |
| POST | `/leads/` | Create a lead in Kipps.AI |
| PATCH | `/leads/admission-data/` | Update admission custom fields and tags |
| POST | `/leads/qualify/` | Rule-based qualify, sync, and schedule follow-ups |
| GET | `/analytics/contacts` | List dashboard-safe, masked admission contacts |
| GET | `/analytics/summary` | Get read-only dashboard and follow-up summary |
| POST | `/follow-ups/generate/` | Generate persistent follow-up tasks |
| GET | `/follow-ups/pending/` | List pending tasks, optionally by phone |
| GET | `/follow-ups/failed/` | List failed tasks and retry details |
| GET | `/follow-ups/completed/` | List completed internal task records |
| GET | `/follow-ups/cancelled/` | List cancelled internal task records |
| POST | `/follow-ups/{followup_id}/complete/` | Mark a pending task completed |
| POST | `/follow-ups/cancel/` | Cancel pending tasks for a contact |
| POST | `/follow-ups/opt-out/` | Opt a contact in or out |

## Project Directory Structure

```text
Admission-Lead-Nurturer/
|-- backend/
|   |-- __init__.py
|   |-- config.py
|   |-- contact_manager.py
|   |-- followups.py
|   |-- followup_worker.py
|   |-- kipps_api.py
|   |-- lead_qualifier.py
|   |-- main.py
|   |-- whatsapp_integration.py
|   |-- test_*.py
|-- frontend/
|   |-- app.py
|   |-- requirements.txt
|   `-- .env.example
|-- .gitignore
|-- README.md
`-- requirements.txt
```

`followups.sqlite3` is not listed because it is generated at runtime from `FOLLOWUPS_DB_PATH` or, by default, in the project root. It is excluded from Git. Virtual environments, cache directories, `.env`, and `.db` files are also excluded.

## Installation and Setup

### Prerequisites

- A Python installation with `venv` support
- A Kipps.AI API base URL and API key
- Optional: an approved WhatsApp agent/template setup

### Create a Virtual Environment

Windows PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

### Environment Variables

Create a `.env` file in the project root. Never commit real credentials.

```dotenv
KIPPS_API_KEY=<your_kipps_api_key>
KIPPS_BASE_URL=<your_kipps_api_base_url>
FOLLOWUPS_DB_PATH=<absolute_or_relative_sqlite_path>
KIPPS_WHATSAPP_SEND_ENABLED=false
KIPPS_WHATSAPP_APPROVED_TEMPLATE_NAMES=<comma_separated_approved_template_names>
```

- `KIPPS_API_KEY`: Kipps.AI API key.
- `KIPPS_BASE_URL`: Kipps.AI base URL without a trailing slash.
- `FOLLOWUPS_DB_PATH`: Optional SQLite path; defaults to `followups.sqlite3`.
- `KIPPS_WHATSAPP_SEND_ENABLED`: Must be `true` to permit sending.
- `KIPPS_WHATSAPP_APPROVED_TEMPLATE_NAMES`: Case-insensitive allowlist of template names.

Sending remains disabled unless both the send flag is enabled and the requested template is allowlisted.

## How to Run

From the project root:

```powershell
uvicorn backend.main:app --reload
```

Open `http://127.0.0.1:8000/docs`.

The follow-up worker starts and stops with the FastAPI application lifespan. It does not contact or message leads externally.

## Run the Streamlit Frontend

Install the frontend dependencies in a separate terminal:

```powershell
python -m venv .frontend-venv
.frontend-venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r frontend/requirements.txt
```

Set the optional frontend backend URL:

```powershell
$env:BACKEND_URL="http://127.0.0.1:8000"
```

The frontend also reads `BACKEND_URL` from `frontend/.env` or the project-root `.env`. It defaults to `http://127.0.0.1:8000`.

Start the backend in one terminal:

```powershell
uvicorn backend.main:app --reload
```

Start the frontend in a second terminal:

```powershell
.frontend-venv\Scripts\Activate.ps1
streamlit run frontend/app.py
```

Open the Streamlit URL printed by Streamlit, normally `http://localhost:8501`.

The frontend submits to `POST /leads/` only. It does not create direct Kipps.AI requests, duplicate lead records, or claim voice-campaign execution.

The Streamlit sidebar provides:

- Dashboard
- Admission Enquiry Form
- Admission Enquiries
- Lead Qualification
- Follow-up Management
- About Project

The dashboard displays pending and failed follow-ups from existing FastAPI endpoints.
Admission enquiry totals, lead-temperature totals, course/city distributions,
and completed follow-ups remain marked unavailable because no read-only endpoint
provides that data. It does not fabricate records or values.

## Testing

Run all existing automated tests from the project root:

```powershell
python -m unittest discover -s backend -p "test_*.py" -v
```

The suite uses temporary SQLite databases and mocked HTTP responses. It does not require live contact creation or WhatsApp sends.

## Kipps.AI Integration

The application uses `KIPPS_API_KEY` with the `Api-Key` authorization scheme and sends requests to paths under `KIPPS_BASE_URL`.

It can:

- Create contacts.
- Search contacts by normalized exact phone number.
- Update admission custom fields and preserve existing fields/tags.
- Verify values after updates.
- Discover WhatsApp agents and templates.
- Inspect template fields.
- Look up conversations.
- Send only explicitly enabled and allowlisted templates.

The existing Kipps.AI campaign is not changed or reconfigured by this repository.

## Current Limitations

- No authentication or role-based authorization for API routes.
- SQLite is local and not suitable as a shared production queue without operational infrastructure.
- Lead records and qualification state depend on Kipps.AI availability.
- The worker creates internal action records only; external calls and messages require separate execution integrations.
- The WhatsApp API response may require recipient/template data not included in local follow-up plans.
- Qualification is deterministic and keyword/timeline-based, not an AI model.
- There is no frontend, deployment configuration, or database migration framework.

## Future Improvements

- Add API authentication and role-based access control.
- Add a production-ready shared queue or managed database.
- Add approved external call/message execution with delivery confirmation.
- Expand qualification evidence and add operator review workflows.
- Add metrics, tracing, and structured audit logs.
- Add CI workflows and coverage reporting.
- Expand the frontend with additional read-only lead and completed-follow-up data once backend endpoints exist.
- Add versioned migration tooling and deployment configuration.
