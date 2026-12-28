"""Where the `fh` command starts.

`fh serve` is the phone app's API, and Cloud Run starts it while someone waits: every module it
loads is time they spend looking at the app. The other commands bring in the pipeline, LangGraph
and the model clients, which the API never uses, so `serve` is started without them (ADR 0059).
"""

import sys


def main() -> None:
    if sys.argv[1:2] == ["serve"]:
        import typer

        from fantasy_helper.cli.serve import serve
        from fantasy_helper.config import get_settings
        from fantasy_helper.observability.logs import configure_logging

        app = typer.Typer(add_completion=False, pretty_exceptions_show_locals=False)

        @app.callback()
        def _logging() -> None:
            settings = get_settings()
            configure_logging(settings.log_level, json=settings.log_json)

        app.command("serve")(serve)
        app(prog_name="fh")
    else:
        from fantasy_helper.cli.main import app as every_command

        every_command(prog_name="fh")
