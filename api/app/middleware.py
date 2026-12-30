import logging

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)

INTERNAL_SERVER_ERROR = "internal_server_error"


def route_template(scope: Scope) -> str:
    """The matched route's template, to log instead of the path: some paths
    carry a token (/edl/{token}, /export/{token}, /webhooks/alerts/{token})."""
    return getattr(scope.get("route"), "path", "<no route>")


class JSONServerErrorMiddleware:
    """Answers unhandled exceptions with a JSON 500 instead of plain text.

    A middleware rather than an `Exception` handler: Starlette runs that
    handler outside every other middleware, so its response has no CORS
    headers and browsers refuse to read it. Add this one before
    CORSMiddleware, which then wraps it.

    The body never carries the exception: its text can hold internals such as
    queries, hosts or credentials. The traceback goes to the log.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        response_started = False

        async def track_start(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, track_start)
        except Exception:
            if response_started:
                # Part of the answer is already out (a streamed export, say):
                # let the server cut the connection so it can't pass for whole.
                raise
            logger.exception(
                "Unhandled error on %s %s", scope["method"], route_template(scope)
            )
            response = JSONResponse(
                status_code=500,
                content={
                    "detail": "Internal server error",
                    "code": INTERNAL_SERVER_ERROR,
                },
            )
            await response(scope, receive, send)
