# /src/main.py

import uvicorn

from api.app import create_app
from config import get_settings

app = create_app()


def main() -> None:
    settings = get_settings()
    # Import string rather than the app object: uvicorn's reloader needs to be able
    # to re-import the module in the child process.
    uvicorn.run(
        "main:app",
        host=settings.api_host,
        port=settings.api_port,
        reload=settings.debug,
        log_config=None,
    )


if __name__ == "__main__":
    main()
