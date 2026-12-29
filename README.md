# FlexGCC Outreach 3

FlexGCC Outreach is a Google-authenticated outreach and sales CRM for sales interns, inside sales, LinkedIn operators, Account Executives, Sales Managers, managers, system administrators, and read-only AI users.

Each person may have multiple roles assigned in **Users**. Multi-role users choose a role after each login and can use **Switch role** later; only the selected role's permissions apply. Single-role users enter their workspace directly. Existing accounts retain their original role. See [multiple-role behavior and deployment notes](docs/executive-crm.md#multiple-roles-and-sign-in).

## Executive CRM update

Sales interns and inside sales submit a short lead form only when ready for executive follow-up. LinkedIn operators keep their existing workflow and explicitly escalate a responding prospect to a selected executive. Executive ownership is separate from the original outreach owner. Account Executives start with their own leads across all Business Development Reps (BDRs). Executives assigned to a Sales Manager see only their team’s CRM. The assigned Account Executive can update status even before manager approval. See [the CRM rollout and operating guide](docs/executive-crm.md) for migration, permissions, validation, API contracts and release checks. In-app API documentation is available at `/api-access/crm/`.

## Handover documents

- [Project Handoff](docs/FlexGCC_Outreach_Project_Handoff.docx) — transfer baseline, user flows, GitHub state, local setup, production environment, access gaps, and takeover sequence.
- [User Manual](docs/FlexGCC_Outreach_User_Manual.docx) — role-by-role operating instructions for frontline users, managers, and system administrators.
- [Product Overview](docs/FlexGCC_Outreach_Product_Overview.docx) — product purpose, workflow, capabilities, permissions, data model, integrations, and boundaries.
- [Technical Operations Guide](docs/FlexGCC_Outreach_Technical_Operations_Guide.docx) — repository, CI/CD, production operations, recovery, incident response, and engineering change management.
- [New Codex project starter prompt](handover/STARTER_PROMPT.md) — first-turn instructions for evidence-first orientation without production writes.

## Repository migration status

The canonical source and production release repository is [operation-flexgcc/Leadgen_System](https://github.com/operation-flexgcc/Leadgen_System), configured locally as `origin`, with release branch `main`. The production system is [leadgen.flexgcc.com](https://leadgen.flexgcc.com/). Earlier repository names in handover documents and any local `production` remote are historical, not deployment targets. The single **deploy on EC2** workflow tests every push to `main`, then deploys that exact commit over SSH to the existing production virtualenv. Manual reruns are also available on `main`; no feature branch or separate Docker/SSM pipeline is required. See [deployment setup and required secrets](deploy/venv/README.md).

## What is implemented

- Separate prospect histories per outreach workstream, with qualification evidence, consulting focus, client segment, senior-contact details, and within-workstream duplicate suppression.
- Three playbook workstreams: sales intern, inside sales, and LinkedIn outreach through either Kandarp Soni or Sunit Kala.
- Up to five outreach records per prospect, each with playbook activity, medium, date, and response or factual notes.
- Playbook stages from Eligible through Founder meeting booked, plus next actions, outcome status, comments, and complete meeting handoff details.
- Statuses: Not yet responded, Not interested, Meeting to be scheduled, Meeting scheduled, and Meeting done.
- Dashboard with 20 prospects per page and manager filters for user class, assigned operator, playbook stage, outcome status, outreach count, today's actions, and overdue/upcoming actions.
- Immutable system-generated company UUIDs shared across that company's workstream records.
- Role-scoped company downloads in CSV and formatted XLSX with `ID`, `Name`, `Location`, and `URL` columns.
- Rotating API credentials, audited company-detail updates, and atomic prospect claiming by company ID.
- Auditable bulk prospect ingestion from three-column CSV files, with row-level validation, duplicate reporting, recent-batch history, and safe batch rollback.
- Email-and-password or Google OAuth login for individually preprovisioned accounts; optional Google-domain restriction.
- Eight user roles are available.

| Class | Access |
|---|---|
| Sales intern | Submits ready leads to an executive; reads own handoffs and retains outreach history |
| Inside sales | Submits ready leads to an executive; reads own handoffs and retains outreach history |
| LinkedIn outreach | Operates one founder account per prospect and sees assigned prospects plus its unassigned role queue |
| Account Executive | Opens on assigned leads and can update assigned records. Sees the team queue when reporting to a Sales Manager and the shared queue otherwise. |
| Sales Manager | Receives handoffs, manages personal and team sales, reviews direct reports’ activity, approves and reassigns within the team. See [Setting up a sales team](docs/executive-crm.md#setting-up-a-sales-team). |
| Manager | Sees and updates all prospects across all three outreach classes |
| System admin | Has manager visibility and adds, edits, disables, restores, or deletes users |
| AI user | Sees all outreach, CRM, pipeline, historical-review, and user-access data but cannot add, edit, delete, claim, submit, escalate, comment, or reassign records; bearer tokens are GET-only |

Deleting an unused user removes the account. If the user owns prospect or outreach history, the app disables access and retains the account as an audit reference.

## Approved target-firm import

The repository contains the approved Florida/Chicago and NY/MA/CT source lists under `data/target_firms/`. The import is idempotent and creates unassigned records at the **Eligible** stage:

- Florida/Chicago: 80 sales-intern records and 80 LinkedIn-outreach records.
- NY/MA/CT: 90 inside-sales records and 90 LinkedIn-outreach records.
- Total: 340 workstream records from 170 source firms.

Run a rolled-back rehearsal first, then apply:

```bash
python manage.py import_target_firms
python manage.py import_target_firms --apply --created-by-email admin@flexgcc.com
```

Frontline users with a reporting manager see their own prospects. Other frontline users also see unassigned prospects in their own user class. They claim a prospect before working it. Managers can assign unassigned prospects directly from the edit screen. Production imports are an explicitly approved manual operation using the server virtualenv and production environment; they never run automatically during deployment. The old **Import target firms** workflow has been removed.

The migration assigns one company UUID to all existing records with the same normalized website domain. The ID remains stable even when company details are later updated.

## Bulk prospect ingestion

Open **Add prospect → Upload prospect CSV** or use **Import CSV** on the dashboard. The UTF-8 CSV must contain exactly these columns in order:

```csv
Company Name,Website,Area
```

Valid rows are created at the **Eligible** stage. Frontline users import into their own workstream and ownership; managers and system administrators choose a workstream and may leave the batch unassigned or select a matching outreach user. Rows are ignored individually when required cells are blank, the company name or website domain is duplicated within the file or target workstream, the URL is invalid, the row has the wrong number of columns, or a value exceeds the model limit.

The result page lists every added and ignored row and retains the batch in recent ingestion history. **Roll back this batch** removes only unchanged prospects created by that upload. Records edited or used for outreach/API activity are protected and listed instead of being destroyed.

## Company API

Every logged-in user can open **API access** and generate:

- a persistent bearer access token that remains active until the user revokes it;
- a credential whose raw value is shown once and whose SHA-256 hash is the only value stored by the application.

Send the access token as `Authorization: Bearer <access_token>`. No refresh is required for new tokens. For migration compatibility only, exchange a still-valid refresh token from the previous system once with:

```http
POST /api/v1/token/refresh/
Content-Type: application/json

{"refresh_token":"<refresh_token>"}
```

Update company details by immutable company ID:

```http
PATCH /api/v1/companies/<company_id>/
Authorization: Bearer <access_token>
Content-Type: application/json

{
  "short_description": "...",
  "consulting_focus": "...",
  "client_segment": "...",
  "eligibility_evidence": "...",
  "contact_name": "...",
  "contact_title": "...",
  "linkedin_url": "https://www.linkedin.com/in/...",
  "email": "optional@example.com",
  "phone": "+1 ..."
}
```

`GET` on the same URL returns the company details. Managers and system administrators can read or update every company. AI users can read every company but all non-GET API requests are rejected. Frontline users must own the prospect for their workstream. Each successful update is stored with the authenticated user, prior values, new values, and timestamp.

The company response includes a `prospects` list containing the prospect ID and workstream for each company record. Use that numeric prospect ID with one of the purpose-specific workflow APIs:

| Workflow | Methods | Endpoint | Fields |
|---|---|---|---|
| Prospect sent | `GET`, `PATCH` | `/api/v1/prospects/<prospect_id>/prospect-sent/` | `prospect_sent` |
| Founder LinkedIn | `GET`, `PATCH` | `/api/v1/prospects/<prospect_id>/founder-linkedin/` | `founder_account`, `linkedin_connection_status`, `personalization_note`, `founder_escalation_required`, `founder_escalation_notes` |
| Interest and handoff | `GET`, `PATCH` | `/api/v1/prospects/<prospect_id>/interest-handoff/` | `material_shared`, `interest_signal`, `questions_for_founders` |
| Follow-up | `GET`, `PATCH` | `/api/v1/prospects/<prospect_id>/follow-up/` | `status`, `next_action`, `next_action_date`, `comments`, and conditional meeting fields |
| Outreach history list/create | `GET`, `POST` | `/api/v1/prospects/<prospect_id>/outreaches/` | `activity_type`, `medium`, `outreach_date`, `response` |
| Outreach history detail | `GET`, `PATCH` | `/api/v1/outreaches/<outreach_id>/` | `activity_type`, `medium`, `outreach_date`, `response` |

For example:

```http
PATCH /api/v1/prospects/<prospect_id>/follow-up/
Authorization: Bearer <access_token>
Content-Type: application/json

{
  "status": "meeting_to_be_scheduled",
  "next_action": "Send three meeting slots",
  "next_action_date": "2026-09-15",
  "comments": "Prospect prefers morning US Central time."
}
```

The in-app `/api-access/` page links to a separate guide for each API with every input type, conditional requirement, exact dropdown value, validation rule, and executable `curl` example. The general `/api/v1/prospects/<prospect_id>/` endpoint remains available for backward compatibility.

Managers and system administrators can read or update any prospect. AI users can read any prospect, outreach history, escalated lead, opportunity, activity, and user-access record, but cannot modify them. A frontline user must own the exact prospect. Each successful workflow update is audited separately with the authenticated user, prior values, new values, and timestamp. Founder LinkedIn fields apply only to LinkedIn outreach prospects. Founder escalation can be enabled only after the invitation is accepted and a prospect response or interest signal is recorded. The `prospect_sent` and `is_not_eligible` flags do not silently change stage or status.

The Outreach History APIs apply the same validation as the browser workflow: the selected channel needs its matching contact detail, future dates are rejected, LinkedIn activities follow the connection state, and each prospect is limited to five numbered records. The server assigns `sequence_number` and `recorded_by`. Outreach identity and sequence cannot be changed or deleted through the API; successful PATCH corrections are audited with the modifier and before/after values.

Claim the prospect for the token user's own workstream with:

```http
POST /api/v1/companies/<company_id>/claim/
Authorization: Bearer <access_token>
```

The success response includes `prospect_id`. If another user has claimed it, the API returns HTTP `409` and the existing user's name.

## Local setup with Docker

Requirements: Docker Engine with Docker Compose v2 and a Google OAuth web client.

```bash
cp .env.example .env
# Add GOOGLE_OAUTH_CLIENT_ID, GOOGLE_OAUTH_CLIENT_SECRET, and your email to SYSTEM_ADMIN_EMAILS.
docker compose --env-file .env up --build
```

Open `http://localhost:8000`.

Configure the local Google client with:

- Authorized JavaScript origin: `http://localhost:8000`
- Authorized redirect URI: `http://localhost:8000/accounts/google/login/callback/`

The email in `SYSTEM_ADMIN_EMAILS` can sign in first. Add outreach users and managers from **Users** before they sign in.

## Local setup without Docker

Use Python 3.13 or 3.14 and PostgreSQL for production parity. SQLite is used only when `DATABASE_URL` is absent.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python manage.py migrate
.venv/bin/python manage.py runserver
```

## Validation

```bash
.venv/bin/python manage.py makemigrations --check --dry-run
.venv/bin/python manage.py check
.venv/bin/python manage.py test
.venv/bin/python manage.py collectstatic --noinput
docker build -t flexgcc-outreach:local .
```

## Runtime configuration

| Variable | Required in production | Description |
|---|---:|---|
| `DJANGO_SECRET_KEY` | Yes | Long random application secret |
| `DJANGO_ALLOWED_HOSTS` | Yes | Comma-separated hostnames |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | Yes | Comma-separated HTTPS origins |
| `DATABASE_URL` | Yes | PostgreSQL connection URL |
| `GOOGLE_OAUTH_CLIENT_ID` | Yes | Google OAuth web client ID |
| `GOOGLE_OAUTH_CLIENT_SECRET` | Yes | Google OAuth client secret |
| `GOOGLE_ALLOWED_DOMAINS` | Recommended | Optional comma-separated Google domains |
| `REQUIRE_PREPROVISIONED_USERS` | Recommended | Defaults to `True`; rejects unknown email addresses |
| `SYSTEM_ADMIN_EMAILS` | Bootstrap | Comma-separated initial system admins |
| `MANAGER_EMAILS` | Optional | Comma-separated manager bootstrap emails |
| `DJANGO_TIME_ZONE` | No | Defaults to `Asia/Kolkata` |
| `API_TOKEN_ISSUER` | No | Issuer used to validate access JWTs created by the previous token system |
| `API_TOKEN_AUDIENCE` | No | Audience used to validate access JWTs created by the previous token system |
| `API_TOKEN_SIGNING_KEY` | Recommended | Signing secret retained while previous access JWTs remain in circulation |

Production must use `DJANGO_DEBUG=False` and HTTPS. Never commit `.env` or OAuth/database credentials.

New API access tokens are persistent opaque credentials bound to the selected role: they do not expire on a timer. The raw token is shown only once, only its SHA-256 hash is stored, and the user can revoke it immediately from `/api-access/`. Removing a role revokes its tokens; switching browser roles does not change token permissions. Existing tokens retain their pre-migration role. Legacy JWTs and refresh-token exchange remain supported for single-role users; multi-role users generate a role-specific token after signing in.

The current native EC2 deployment for `leadgen.flexgcc.com` is documented in [`deploy/venv/README.md`](deploy/venv/README.md). The production workflow must load `.env` before it runs any `manage.py` command; otherwise migrations can silently target Django's local SQLite fallback instead of PostgreSQL.

## User operations

- A system admin adds each person's name, email (their login username), and roles at `/system/users/`. Multiple people can hold the same role; they remain separate accounts.
- To enable password login, fill **New password** and **Confirm new password** when adding/editing a user. Use a unique strong password and share it privately, never in source control or chat. Blank fields retain the existing password; a new user with blank fields is Google-only.
- Users can sign in at `/login/` with email/password or Google for the same email. Non-Google addresses work with password login. Existing Google accounts and roles are unchanged. Public signup is closed; password login does not create accounts.
- Users can change their own password with the **Password** link after login or request an emailed link using **Set or reset your password** on the login page. Admins can send a link using **Users → Email password reset**, or set a password directly in **Users → Edit**. Passwords are validated and stored using Django password hashing. Resetting a password invalidates older browser sessions on their next request.
- Changing an email removes the old Google link and password; supply a new password at the same time or use Google at the new approved email. Normal role/name edits preserve passwords and previously verified email status.
- Interns and inside-sales users see their own handoffs and owned outreach records, not their peers' assigned records. Legacy **unassigned** prospects are a shared claimable queue within a role; claiming a prospect removes it from peers' queues. Managers/admins retain wider access; CAEs and read-only AI retain their existing CRM visibility. Browser, export and API access is checked server-side. Company API reads/updates for frontline users are limited to their owned records in the active role, even when another channel has the same company identity.
- System admins cannot remove their own admin role or delete themselves.
- The last active system admin cannot be downgraded or deleted.
- `python manage.py set_user_role EMAIL ROLE [ROLE ...]` sets one or more roles for an existing account. Valid values: `intern`, `inside_sales`, `linkedin_outreach`, `account_executive`, `manager`, `system_admin`, `ai_user`. Prefer **Users** for routine changes; this command is for emergency server-side recovery.

### Account emails (SendGrid)

Leadgen uses the same SendGrid service and `ops@flexgcc.com` sender as Operations. Set `SENDGRID_API_KEY` securely in `/var/www/leadgen/repo/.env` using the existing approved production key, and set `SENDGRID_FROM_EMAIL=ops@flexgcc.com` (this sender must be verified in SendGrid). Restart `leadgen` after updating its environment. No workflow change or new pipeline secret is required. Local example keys are intentionally blank. Never put the key in Git, chat, shell arguments, or logs.

Emails contain the recipient's email-as-username, the login page, and a private reset link. No stored password is retrievable or emailed. Links expire in 24 hours and are invalidated by a successful password change. Sending a link does not change the password, role, or account status. Link tracking is disabled. Account creation does not send mail automatically; sending is an explicit admin action or user reset request. A missing configuration is reported without crashing login or preventing account creation. Unknown/inactive public requests do not send email or disclose account existence.

For an approved one-time server-side send, using the existing production environment and venv:

```bash
python manage.py send_account_setup_email person@example.com --role inside_sales
# Review recipients above; only --send actually sends mail.
python manage.py send_account_setup_email person@example.com --role inside_sales --send
```

The command validates all recipients before sending, sends each separately, and reports provider acceptance without printing tokens or links. SendGrid HTTP 202 confirms acceptance, not inbox delivery. A timeout can have an ambiguous outcome; check SendGrid activity before retrying to avoid duplicate emails.

## Architecture

The application uses Django 5.2 LTS, PostgreSQL, server-rendered responsive templates, django-allauth for Google OAuth, Gunicorn, and WhiteNoise. Prospect history is normalized into related outreach records; user classes live in an extensible profile model rather than being hard-coded into page logic.

The active production path is [`deploy-on-ec2.yml`](.github/workflows/deploy-on-ec2.yml), [`deploy/venv/deploy-ec2.sh`](deploy/venv/deploy-ec2.sh), and the [EC2 operations guide](deploy/venv/README.md). It installs pinned requirements, backs up PostgreSQL, applies migrations, collects static files, restarts `leadgen` and Nginx, and verifies local and public HTTPS health. Runtime settings remain in the protected server `.env`, using the [production environment template](.env.production.example).

The root [`deploy.sh`](deploy.sh), Docker files, and [`deploy/aws/`](deploy/aws/) remain legacy/manual alternatives, not active GitHub pipelines. Historical handover documents describe older release arrangements; the EC2 operations guide is authoritative for current deployment.
