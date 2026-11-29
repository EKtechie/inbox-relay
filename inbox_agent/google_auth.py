"""One-time Google OAuth. Run on a machine with a browser, then copy the token to the server.

1. Google Cloud console -> new project -> enable "Google Calendar API"
2. OAuth consent screen: set publishing status to "In production" for personal use
   (apps left in "Testing" have had refresh tokens that expire after ~7 days)
3. Credentials -> Create OAuth client ID -> "Desktop app" -> download JSON to
   data/google_credentials.json
4. python -m inbox_agent.google_auth      -> writes data/google_token.json
"""
from google_auth_oauthlib.flow import InstalledAppFlow

from .calendars.google_backend import SCOPES
from .config import settings

if __name__ == "__main__":
    flow = InstalledAppFlow.from_client_secrets_file(str(settings.google_cal_credentials), SCOPES)
    creds = flow.run_local_server(port=0)
    settings.google_cal_token.write_text(creds.to_json())
    print(f"Saved {settings.google_cal_token}")
