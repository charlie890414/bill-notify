# Bill Notify - Bill Notification System

Automatically fetch bill PDFs from Gmail, use LLM to extract due dates, and create reminders in Google Calendar.

## Features

- 📧 Automatically download PDF attachments from unread emails with a specific Gmail label
- 🤖 Use a temporary Codex session with PDF text extraction to scan PDFs and extract due dates
- 📅 Automatically create all-day events in Google Calendar with reminders
- 🔍 Automatically check for duplicate events to avoid duplicates
- ✅ Automatically mark processed emails to prevent reprocessing
- 🔐 Support for encrypted PDFs with sender-based password mapping

## System Architecture

```
bill-notify/
├── bill_notify/
│   ├── config.py          # Configuration management
│   ├── gmail_fetcher.py   # Gmail API integration
│   ├── pdf_processor.py   # PDF decryption and base64 encoding
│   ├── llm_analyzer.py    # LLM analysis (temporary Codex SDK session)
│   ├── calendar_sync.py   # Google Calendar integration
│   └── main.py            # Main program
├── config.yaml            # Configuration file (user-defined)
├── .env                   # Environment variables (API keys)
├── credentials.json       # Google OAuth credentials
├── token.json             # OAuth token (auto-generated)
├── downloads/            # Temporary download directory
├── processed_emails.log  # Processed email record
└── pdf_passwords.yaml    # PDF decryption passwords (optional, user-created)
```

## Prerequisites

1. **Python 3.13+** and **uv** package manager
2. **Google Cloud Console** project with enabled APIs:
   - Gmail API
   - Calendar API
3. **Codex account** authenticated before running bill-notify

*Note: No longer requires `poppler` or image conversion dependencies.*

## Installation and Configuration

### 1. Clone or create the project

```bash
cd /path/to/bill-notify
```

### 2. Install dependencies

```bash
uv sync
```

### 3. Set up Google OAuth 2.0 credentials

1. Visit [Google Cloud Console](https://console.cloud.google.com/)
2. Create a new project or select existing project
3. Enable APIs:
   - Gmail API
   - Google Calendar API
4. Create OAuth 2.0 client credentials:
   - Application type: Desktop app
   - Download JSON credentials file
5. Rename the downloaded file to `credentials.json` and place it in the project root

### 4. Authenticate Codex

The `openai-codex` Python SDK and its matching runtime are installed by `uv sync`.
The SDK reuses existing Codex authentication. If needed, sign in with
`codex login` or use the SDK's browser login under the account that runs bill-notify:

```bash
uv run python - <<'PYCODEX'
from openai_codex import Codex

with Codex() as codex:
    login = codex.login_chatgpt()
    print(login.auth_url, flush=True)
    if not login.wait().success:
        raise SystemExit("Codex login failed")
PYCODEX
```

Each bill starts a temporary SDK thread with `ephemeral=True`. The email subject
and extracted bill text are sent to Codex for analysis.
For an existing setup, remove `OPENROUTER_API_KEY` and `OPENROUTER_MODEL` from
`.env` and remove the old OpenRouter `model` entry from `config.yaml`.

### 5. Configure application settings

1. Copy configuration example:
   ```bash
   cp config.yaml.example config.yaml
   ```
2. Edit `config.yaml`:
   ```yaml
   gmail_label: "bills"        # Gmail label for filtering bill emails
   calendar_id: "primary"      # Target calendar (default calendar)
   reminder_days: [7, 3, 1]    # Days in advance for reminders; single value like 3 also works
   ocr_cache_dir: "./.cache/paddlex"  # Reuse downloaded PaddleOCR models
   background: false            # Set true to avoid interactive password prompts
   # Optional for ARM/mobile deployments:
   # ocr_text_detection_model_name: "PP-OCRv5_mobile_det"
   # ocr_text_recognition_model_name: "PP-OCRv5_mobile_rec"
   # ocr_cpu_threads: 4
   # codex_model:               # Optional: override the Codex runtime default
   ```

### 6. (Optional) Configure PDF Passwords for Encrypted PDFs

If you receive encrypted PDF bills, create `pdf_passwords.yaml` to map sender emails to passwords:

```yaml
# Map by exact sender email
"billing@electricity.com": "electricity123"

# Map by domain wildcard
"*@telecom.com": "telecom2024"

# Default password for all senders (optional)
"*": "default_password"
```

The system will automatically:
- Extract sender email from each PDF attachment
- Look up the matching password (exact match → domain wildcard → default)
- After successful decryption, atomically replace the encrypted PDF in the download directory (default `downloads/`) with an **unencrypted** copy. The copy remains on disk even if OCR later fails.
- Prompt for missing passwords during manual runs
- Skip encrypted PDFs without known passwords in background mode

**Note**: `pdf_passwords.yaml` contains sensitive data - it's already in `.gitignore`.

### 7. Prepare Gmail label

Create a label in your Gmail (e.g., "bills") and add all bill emails that need processing to this label.

**Note**: If the configured label does not exist, the program will raise an error.

## Usage

### Manual Run

```bash
uv run python -m bill_notify.main
```

Or use uv to run:

```bash
uv run bill-notify
```

To reprocess bills that are already in `processed_emails.log` and replace that
log with this run's successful/skipped attachments:

```bash
uv run bill-notify --force-reprocess
```

For cron, Docker, or other unattended runs, use background mode so missing PDF
passwords do not block execution:

```bash
uv run bill-notify --background
```

### Docker Compose Permissions

Compose runs the app with `PUID`/`PGID` from `.env` so writable bind mounts
like `token.json`, `processed_emails.log`, `downloads/`, and `.cache/paddlex/`
match the host file owner:

```bash
PUID=$(id -u)
PGID=$(id -g)
```

If your NAS user owns the files as `1026:users`, use `PUID=1026` and
`PGID=100`.

The Docker image includes the Codex SDK and its runtime. Create its writable auth directory as the
host user who owns the bind mounts, then sign in once from inside the container:

```bash
cp -n .env.example .env
mkdir -p .cache/codex
chmod 700 .cache/codex
docker compose --profile manual build bill-notify
docker compose --profile manual run --rm -T --entrypoint python bill-notify - <<'PYCODEX'
from openai_codex import Codex

with Codex() as codex:
    login = codex.login_chatgpt_device_code()
    print(login.verification_url, login.user_code, flush=True)
    if not login.wait().success:
        raise SystemExit("Codex login failed")
PYCODEX
```

The manual and scheduled services share the credentials under `.cache/codex`.
Enable device-code sign-in in your ChatGPT security settings if prompted.

### Expected Output

```
============================================================
Bill Notification System Started
Config: Label=bills, Reminder 3 days in advance
============================================================

[1/3] Fetching PDF attachments from Gmail...
  Downloaded 2 PDF files

[2/3] Analyzing PDFs to extract due dates...

Processing file: electricity_bill.pdf
  Sender: billing@electricity.com
  Attempting decryption with password for billing@electricity.com...
  ✓  PDF decrypted successfully
  Using LLM to analyze due date...
  LLM response: 2025-03-15
  ✓  Extracted due date: 2025-03-15
  ✓  Created calendar event (ID: abc123...)

Processing file: credit_card_bill.pdf
  Attempting decryption with password for...
  ⚠️  Decryption failed, trying without password
  Using LLM to analyze due date...
  LLM response: 2025-04-10
  ✓  Extracted due date: 2025-04-10
  ✓  Created calendar event (ID: def456...)

============================================================
Processing complete: 2 succeeded, 0 skipped
============================================================
```

## Automated Execution (Optional)

### Using cron (Linux/macOS)

```bash
# Edit crontab
crontab -e

# Run once daily at 10 AM
0 10 * * * cd /path/to/bill-notify && uv run python -m bill_notify.main --background >> logs/cron.log 2>&1
```

### Using Windows Task Scheduler

1. Open "Task Scheduler"
2. Create Basic Task
3. Set trigger (e.g., daily)
4. Action: "Start a program"
   - Program: `uv`
   - Arguments: `run python -m bill_notify.main`
   - Start in: Project directory path

## First Run Authentication

On first run, the program will open a browser window to request Google access permissions:

1. Grant Gmail read-only and modify permissions
2. Grant Calendar read/write permissions
3. After successful authorization, `token.json` will be auto-generated
4. Subsequent runs will automatically use the token, no re-authorization needed

## Troubleshooting

### ImportError: No module named 'dotenv'

```bash
uv sync  # Re-sync dependencies
```

### Google authentication fails

- Confirm `credentials.json` is in project root
- Confirm Gmail API and Calendar API are enabled in Google Cloud Console
- Delete `token.json` and re-run authentication

### LLM cannot extract due date

- Verify Codex authentication in the environment running bill-notify
- Check network connection
- Confirm PDF is clear and readable
- Consider adjusting the prompt in `llm_analyzer.py`
- Try a different model (see recommendations below)

### Label not found

Confirm the configured label (default "bills") exists in Gmail, case-sensitive.

## Configuration Recommendations

### Codex model selection

The Codex runtime selects its default model. Set `codex_model` in YAML,
`CODEX_MODEL` in the environment, or pass `--model` to override it.

### Adjust Reminder Time

```yaml
reminder_days: [7, 3, 1]  # Remind one week, three days, and one day in advance
```

### PDF Password Management

For encrypted PDFs, use wildcard patterns in `pdf_passwords.yaml`:
- Exact match: `"sender@example.com": "password"`
- Domain wildcard: `"*@example.com": "password"` (matches all @example.com senders)
- Default: `"*": "password"` (matches any sender)

### Multi-language Support

The system supports both Chinese and English bills. For other languages, modify the `system_prompt` in `llm_analyzer.py`.

## Development and Testing

### Run tests (if available)

```bash
uv run pytest
```

### Adding New Features

The project structure is clear with separated modules:
- Add new email provider: extend `gmail_fetcher.py`
- Support other calendars: extend `calendar_sync.py`
- Use different LLM: modify `llm_analyzer.py`

## Security Notes

- Do not commit `credentials.json`, `token.json`, `.env`, `pdf_passwords.yaml` to version control
- These files are already in `.gitignore`
- Keep the Codex credentials in `.cache/codex` private
- The program only reads emails with the specified label, does not access entire inbox

## License

MIT

## Contributing

Issues and Pull Requests are welcome.
