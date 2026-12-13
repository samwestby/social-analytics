import argparse
import json
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from zoneinfo import ZoneInfo

import uvicorn
from dotenv import load_dotenv, set_key
from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .collector import Collector
from .providers import PLATFORMS, configured
from .storage import Store
from .tiktok_oauth import TikTokError, authorize as authorize_tiktok

ROOT = Path(__file__).resolve().parent.parent
ENV = ROOT / ".env"


def application(demo=False, directory=None):
    load_dotenv(ENV)
    zone = ZoneInfo("America/New_York")
    store = Store(directory or ROOT / "data" / ("demo" if demo else "live"))
    collector = Collector(store, zone, demo)
    request_guard = threading.Lock()

    @asynccontextmanager
    async def lifespan(_app):
        thread = threading.Thread(target=collector.run, daemon=True, name="collector")
        thread.start()
        try:
            yield
        finally:
            collector.stop.set()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.get("/")
    def index():
        return FileResponse(Path(__file__).with_name("index.html"),
                            headers={"Cache-Control": "no-store"})

    @app.get("/api/status")
    def status():
        return {
            "demo": demo, "busy": collector.lock.locked() or request_guard.locked(),
            "backup_error": collector.backup_error,
            "platforms": [{"platform": name, "configured": demo or configured(name, collector.tiktok_token_file),
                           **store.run_info(name)} for name in PLATFORMS],
        }

    @app.get("/api/overview")
    def overview(days: int = Query(7, ge=1, le=365)):
        return store.overview(days, zone)

    @app.get("/api/content")
    def content(platform: str | None = None, q: str = Query("", max_length=200)):
        return store.content(platform, q)

    @app.get("/api/older-activity")
    def older_activity():
        return store.older_activity()

    @app.get("/api/youtube/older-activity")
    def youtube_older_activity():
        return store.youtube_older_activity()

    @app.post("/api/sync", status_code=202)
    def sync(tasks: BackgroundTasks, platform: str | None = None,
             x_analytics_local: str = Header("")):
        if x_analytics_local != "1":
            raise HTTPException(403, "Use the local dashboard to start a sync.")
        if platform and platform not in PLATFORMS:
            raise HTTPException(404, "Unknown platform.")
        if not request_guard.acquire(blocking=False):
            raise HTTPException(409, "A manual sync is already running.")

        def run():
            try:
                collector.sync(platform, force=True)
                collector.backup()
            finally:
                request_guard.release()

        tasks.add_task(run)
        return {"queued": True}

    return app


def authorize_google(client_file):
    from google_auth_oauthlib.flow import InstalledAppFlow

    config = json.loads(Path(client_file).read_text(encoding="utf-8"))["installed"]
    flow = InstalledAppFlow.from_client_config({"installed": config}, scopes=[
        "https://www.googleapis.com/auth/youtube.readonly",
        "https://www.googleapis.com/auth/yt-analytics.readonly",
    ], autogenerate_code_verifier=True)
    credentials = flow.run_local_server(host="127.0.0.1", port=0, prompt="consent",
                                        authorization_prompt_message="Complete consent in your browser.")
    if not credentials.refresh_token:
        raise SystemExit("Google did not issue a refresh token.")
    ENV.touch(exist_ok=True)
    for key, value in zip(PLATFORMS["youtube"], [
        credentials.client_id, credentials.client_secret, credentials.refresh_token,
    ]):
        set_key(ENV, key, value)
    print("Saved YouTube credentials to the local .env file.")


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve")
    serve.add_argument("--demo", action="store_true")
    serve.add_argument("--container", action="store_true")
    serve.add_argument("--port", type=int, default=8765)
    auth = commands.add_parser("authorize-youtube")
    auth.add_argument("client_file")
    commands.add_parser("authorize-tiktok")
    args = parser.parse_args()
    if args.command == "authorize-youtube":
        authorize_google(args.client_file)
    elif args.command == "authorize-tiktok":
        load_dotenv(ENV)
        try:
            authorize_tiktok()
        except TikTokError as exc:
            raise SystemExit(str(exc)) from None
        print("TikTok authorization saved. Start the dashboard and check Connections.")
    else:
        host = "0.0.0.0" if args.container else "127.0.0.1"
        uvicorn.run(application(args.demo), host=host, port=args.port, access_log=False)


if __name__ == "__main__":
    main()
