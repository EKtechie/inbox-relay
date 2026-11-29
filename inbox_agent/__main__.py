import logging
import sys

import uvicorn

from .config import settings

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO
)
logging.getLogger("httpx").setLevel(logging.WARNING)

if __name__ == "__main__":
    if settings.interface == "telegram":
        if not settings.telegram_token:
            sys.exit("INBOX_INTERFACE=telegram requires TELEGRAM_BOT_TOKEN.")
        from .telegram_bot import build_app

        build_app().run_polling()
    elif settings.interface == "web":
        uvicorn.run(
            "inbox_agent.web:app",
            host=settings.web_host,
            port=settings.web_port,
            log_level="info",
        )
    else:
        sys.exit("INBOX_INTERFACE must be either 'web' or 'telegram'.")
