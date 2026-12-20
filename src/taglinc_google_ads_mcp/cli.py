"""Command-line entry point: ``taglinc-google-ads-mcp``.

With no subcommand it runs the MCP server over STDIO, which is what MCP
clients launch. In that mode nothing but MCP protocol messages may be written
to stdout. The ``auth`` and ``doctor`` subcommands are run by people in a
terminal, never inside an MCP session, so they write human-readable text to
stdout. No subcommand ever prints a secret.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import platform
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from taglinc_google_ads_mcp import __version__, install_config
from taglinc_google_ads_mcp._logging import configure_logging
from taglinc_google_ads_mcp.api.client import API_VERSION, AdsClient
from taglinc_google_ads_mcp.auth import (
    AuthManager,
    AuthStatus,
    CredentialError,
    LoginError,
    NotAuthenticatedError,
    RevokeError,
    StoreError,
)
from taglinc_google_ads_mcp.config import ConfigError, Settings, load_settings, validate_profile
from taglinc_google_ads_mcp.demo import DEMO_DEFAULT_CUSTOMER, DEMO_MANAGER_ID, demo_transport
from taglinc_google_ads_mcp.server import build_server, setup_notes
from taglinc_google_ads_mcp.services.setup_check import run_online_check
from taglinc_google_ads_mcp.transport.http import (
    DEFAULT_PORT,
    HttpConfigError,
    HttpOptions,
    create_token,
    delete_token,
    run_http,
)

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_CONFIG = 2

# Indirection so tests can answer prompts.
ask: Callable[[str], str] = input


def _build_parser() -> argparse.ArgumentParser:  # noqa: PLR0915 - flat argparse setup
    parser = argparse.ArgumentParser(
        prog="taglinc-google-ads-mcp",
        description=(
            "TagLinc Google Ads MCP server (https://taglinc.com). Runs over STDIO by default."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--profile",
        help="Credential profile to use (overrides TAGLINC_GOOGLE_ADS_PROFILE).",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help=(
            "Serve synthetic demo data; no Google account needed "
            "(same as TAGLINC_GOOGLE_ADS_DEMO=1)."
        ),
    )
    sub = parser.add_subparsers(dest="command")

    serve = sub.add_parser("serve", help="Run the MCP server (default).")
    serve.add_argument(
        "--transport",
        choices=["stdio", "http"],
        default="stdio",
        help="stdio (default, what MCP clients launch) or http (Streamable HTTP, self-hosted).",
    )
    http = serve.add_argument_group("HTTP transport (with --transport http)")
    http.add_argument("--host", default="127.0.0.1", help="Bind address (default 127.0.0.1).")
    http.add_argument("--port", type=int, default=DEFAULT_PORT, help="Port (default 8765).")
    http.add_argument("--path", default="/mcp", help="MCP endpoint path (default /mcp).")
    http.add_argument(
        "--auth",
        choices=["bearer", "oauth", "none"],
        default="bearer",
        help="bearer (default; see `http-token create`), oauth (your own IdP; needed for "
        "ChatGPT), or none (localhost + demo/no-credentials only).",
    )
    http.add_argument(
        "--allow-remote",
        action="store_true",
        help="Allow binding to a non-loopback address (put TLS in front of it).",
    )
    http.add_argument(
        "--allowed-host",
        action="append",
        default=[],
        metavar="HOST[:PORT]",
        help="Extra accepted Host header (e.g. your proxy's public hostname). Repeatable.",
    )
    http.add_argument(
        "--allowed-origin",
        action="append",
        default=[],
        metavar="URL",
        help="Extra accepted browser Origin, e.g. https://app.example.com. Repeatable.",
    )
    http.add_argument("--public-url", help="Public https URL of this MCP endpoint (OAuth mode).")
    http.add_argument("--oauth-issuer", help="Issuer URL of your identity provider.")
    http.add_argument("--oauth-audience", help="Expected token audience (default: --public-url).")
    http.add_argument("--oauth-jwks-url", help="JWKS URL (default: discovered from the issuer).")
    http.add_argument(
        "--oauth-required-scope",
        action="append",
        default=[],
        metavar="SCOPE",
        help="Scope every access token must contain. Repeatable.",
    )
    http.add_argument(
        "--stateless", action="store_true", help="Don't keep per-client HTTP sessions."
    )

    inst = sub.add_parser(
        "install-config",
        help="Add this server to an MCP client's config (backs up, asks before replacing).",
    )
    inst.add_argument("--client", required=True, choices=list(install_config.CLIENTS))
    inst.add_argument(
        "--scope",
        choices=["user", "project"],
        default="user",
        help="user (your account) or project (current directory), where the client supports it.",
    )
    inst.add_argument(
        "--name", default=install_config.DEFAULT_NAME, help="Server name in the client."
    )
    inst.add_argument(
        "--launcher",
        choices=["auto", "uvx", "local"],
        default="auto",
        help="uvx (pinned release from PyPI) or local (this installed command). auto picks local "
        "for development builds.",
    )
    inst.add_argument(
        "--env",
        action="append",
        default=[],
        metavar="TAGLINC_KEY=VALUE",
        help=(
            "Non-secret setting for the client, "
            "e.g. TAGLINC_GOOGLE_ADS_DEFAULT_CUSTOMER_ID=1234567890."
        ),
    )
    inst.add_argument("--config-path", type=Path, help="Use this config file instead.")
    inst.add_argument("--dry-run", action="store_true", help="Show the change without writing.")
    inst.add_argument(
        "--yes", action="store_true", help="Replace an existing entry without asking."
    )
    inst.add_argument(
        "--print", action="store_true", help="Only print the snippet for this client."
    )

    token = sub.add_parser("http-token", help="Manage the bearer token for the HTTP transport.")
    token_sub = token.add_subparsers(dest="token_command", required=True)
    token_sub.add_parser("create", help="Create (or replace) the token and print it once.")
    token_sub.add_parser("delete", help="Delete the stored token.")

    doctor = sub.add_parser("doctor", help="Check the local setup and print a report.")
    doctor.add_argument(
        "--online", action="store_true", help="Also refresh the credential against Google."
    )

    auth = sub.add_parser("auth", help="Connect, inspect or remove Google credentials.")
    auth_sub = auth.add_subparsers(dest="auth_command", required=True)

    login = auth_sub.add_parser("login", help="Connect a Google account to this profile.")
    method = login.add_mutually_exclusive_group(required=True)
    method.add_argument(
        "--client-secrets",
        type=Path,
        metavar="FILE",
        help="OAuth client JSON of type 'Desktop app' from Google Cloud Console.",
    )
    method.add_argument(
        "--adc",
        action="store_true",
        help="Use Application Default Credentials (gcloud auth application-default login).",
    )
    method.add_argument(
        "--service-account",
        type=Path,
        metavar="FILE",
        help="Service account key JSON (add the service account email as a user in Google Ads).",
    )
    login.add_argument(
        "--no-browser",
        action="store_true",
        help="Print the sign-in URL instead of opening a browser (same machine only).",
    )
    login.add_argument(
        "--force", action="store_true", help="Replace an existing credential without asking."
    )

    status = auth_sub.add_parser("status", help="Show the credential status of this profile.")
    status.add_argument("--online", action="store_true", help="Refresh against Google.")
    status.add_argument("--json", action="store_true", help="Print JSON.")

    auth_sub.add_parser("list", help="List stored profiles (no secrets).")
    auth_sub.add_parser("logout", help="Delete this profile's credential from this machine.")
    revoke = auth_sub.add_parser(
        "revoke", help="Revoke this profile's access at Google, then delete it locally."
    )
    revoke.add_argument("--yes", action="store_true", help="Do not ask for confirmation.")
    return parser


def _out(text: str) -> None:
    sys.stdout.write(text + "\n")


def _err(message: str) -> None:
    sys.stderr.write(f"taglinc-google-ads-mcp: {message}\n")


def _confirm(question: str) -> bool:
    if not sys.stdin.isatty():
        return False
    try:
        return ask(f"{question} [y/N] ").strip().lower() in {"y", "yes"}
    except EOFError:
        return False


# ---- serve / doctor ---------------------------------------------------------------
def _serve(settings: Settings, args: argparse.Namespace) -> int:
    logger = configure_logging(settings.log_level)
    if getattr(args, "transport", "stdio") == "http":
        opts = HttpOptions(
            host=args.host,
            port=args.port,
            path=args.path,
            auth=args.auth,
            allow_remote=args.allow_remote,
            allowed_hosts=tuple(args.allowed_host),
            allowed_origins=tuple(args.allowed_origin),
            public_url=args.public_url,
            oauth_issuer=args.oauth_issuer,
            oauth_audience=args.oauth_audience,
            oauth_jwks_url=args.oauth_jwks_url,
            oauth_scopes=tuple(args.oauth_required_scope),
            stateless=args.stateless,
        )
        status = AuthManager(settings).status()
        try:
            run_http(
                settings,
                opts,
                credentials_configured=status.state in {"configured", "needs_reauth"},
            )
        except HttpConfigError as exc:
            _err(str(exc))
            return EXIT_CONFIG
        return EXIT_OK
    logger.info("starting %s over stdio (profile=%s)", __version__, settings.profile)
    build_server(settings).run("stdio")
    return EXIT_OK


def _install_config(args: argparse.Namespace) -> int:  # noqa: PLR0911 - one exit per outcome
    try:
        env: dict[str, str] = {}
        for item in args.env:
            key, sep, value = item.partition("=")
            if not sep:
                raise install_config.InstallError(f"--env expects KEY=VALUE, got '{item}'.")
            env[key.strip()] = value
        spec = install_config.default_spec(name=args.name, launcher=args.launcher, env=env)
        if args.print:
            _out(install_config.snippet(args.client, spec).rstrip())
            return EXIT_OK
        result = install_config.install(
            args.client,
            spec,
            scope=args.scope,
            path_override=args.config_path,
            dry_run=args.dry_run,
            assume_yes=args.yes,
            confirm=_confirm,
        )
    except install_config.InstallError as exc:
        _err(str(exc))
        return EXIT_ERROR

    if result.action == "printed":
        _out(result.message)
        return EXIT_OK
    if result.diff and result.action in {"dry-run", "declined"}:
        _out(result.diff.rstrip())
    if result.action == "dry-run":
        _out(f"(dry run, {result.path} was not changed)")
        return EXIT_OK
    if result.action == "declined":
        _err(result.message)
        return EXIT_ERROR
    if result.action == "unchanged":
        _out(f"{result.path}: already configured, nothing changed.")
        return EXIT_OK
    _out(f"{result.action.capitalize()} {result.path}")
    if result.backup:
        _out(f"Backup of the previous file: {result.backup}")
    _out(
        "Next: restart the client, then connect Google with `taglinc-google-ads-mcp auth login` "
        "(or try `--demo` first)."
    )
    return EXIT_OK


def _http_token(settings: Settings, command: str) -> int:
    try:
        if command == "create":
            value = create_token(settings)
            _out("Your HTTP access token (shown only once, store it in your MCP client config):")
            _out(value)
            _out("Clients must send:  Authorization: Bearer <token>")
            return EXIT_OK
        removed = delete_token(settings)
        _out("Token deleted." if removed else "No token was stored.")
        return EXIT_OK
    except StoreError as exc:
        _err(str(exc))
        return EXIT_ERROR


def _doctor(settings: Settings, *, online: bool) -> int:
    major, minor = sys.version_info[:2]
    python_ok = (major, minor) >= (3, 11)
    python_status = "OK" if python_ok else "TOO OLD (need 3.11+)"
    status = AuthManager(settings).status()
    lines = [
        f"taglinc-google-ads-mcp {__version__}",
        f"python        {platform.python_version()} {python_status}",
        f"platform      {platform.system()} {platform.machine()}",
        f"profile       {settings.profile}",
        f"capabilities  {','.join(sorted(c.value for c in settings.capabilities))}",
        f"demo mode     {'on' if settings.demo else 'off'}",
        f"api version   {API_VERSION}",
        f"login cust.   {_login_text(settings)}",
        f"cred. store   {settings.credential_store}",
        f"credentials   {_describe(status)}",
    ]
    ok = python_ok and status.state in {"configured", "not_configured"}
    if online and settings.demo:
        ok = _online_ads_check(settings, lines, demo=True) and ok
    elif online and status.state == "configured":
        try:
            AuthManager(settings).verify_online()
            lines.append("google        refresh OK")
            ok = _online_ads_check(settings, lines, demo=False) and ok
        except (CredentialError, NotAuthenticatedError, StoreError) as exc:
            lines.append(f"google        FAILED: {exc}")
            ok = False
    if status.message:
        lines.append(f"note          {status.message}")
    lines.extend(f"note          {note}" for note in setup_notes(settings))
    _out("\n".join(lines))
    return EXIT_OK if ok else EXIT_ERROR


def _login_text(settings: Settings) -> str:
    if settings.login_customer_id:
        return settings.login_customer_id
    return f"{DEMO_MANAGER_ID} (demo Manager)" if settings.demo else "(none: direct access)"


def _online_ads_check(settings: Settings, lines: list[str], *, demo: bool) -> bool:
    """Call Google Ads (or the demo fake) and append the results. False on any error."""
    default: str | None
    if demo:
        client = AdsClient(
            None,
            login_customer_id=settings.login_customer_id or DEMO_MANAGER_ID,
            transport=demo_transport(),
        )
        default = settings.default_customer_id or DEMO_DEFAULT_CUSTOMER
    else:
        client = AdsClient(
            AuthManager(settings).credentials, login_customer_id=settings.login_customer_id
        )
        default = settings.default_customer_id
    checks = run_online_check(
        client, default_customer_id=default, login_customer_id=client.login_customer_id
    )
    for check in checks:
        lines.append(f"{check.label:<13} {check.text}")
        if check.hint:
            lines.append(f"{'':<13} hint: {check.hint}")
    return all(check.level != "error" for check in checks)


def _describe(status: AuthStatus) -> str:
    if status.state == "configured":
        who = f" ({status.service_account_email})" if status.service_account_email else ""
        return f"{status.kind}{who} in {status.backend}"
    return status.state.replace("_", " ")


# ---- auth -------------------------------------------------------------------------
def _auth(settings: Settings, args: argparse.Namespace) -> int:
    manager = AuthManager(settings)
    command: str = args.auth_command
    try:
        if command == "login":
            return _auth_login(manager, args)
        if command == "status":
            return _auth_status(manager, online=args.online, as_json=args.json)
        if command == "list":
            return _auth_list(manager)
        if command == "logout":
            removed = manager.logout()
            _out(
                f"Removed local credentials for profile '{manager.profile}'."
                if removed
                else f"No credentials stored for profile '{manager.profile}'."
            )
            return EXIT_OK
        return _auth_revoke(manager, assume_yes=args.yes)
    except (LoginError, CredentialError, StoreError, RevokeError, NotAuthenticatedError) as exc:
        _err(str(exc))
        return EXIT_ERROR


def _auth_login(manager: AuthManager, args: argparse.Namespace) -> int:
    existing = manager.status()
    if existing.state in {"configured", "needs_reauth"} and not args.force:
        question = (
            f"Profile '{manager.profile}' already has a {existing.kind} credential. Replace it?"
        )
        if not _confirm(question):
            _err("kept the existing credential (use --force to replace it).")
            return EXIT_ERROR

    if args.client_secrets is not None:
        _out(f"Requesting scopes: {', '.join(manager.scopes)}")
        status = manager.login_oauth(args.client_secrets, open_browser=not args.no_browser)
    elif args.service_account is not None:
        status, warnings = manager.login_service_account(args.service_account)
        for warning in warnings:
            _err(f"warning: {warning}")
    else:
        status = manager.login_adc()
    _out(f"Connected profile '{status.profile}': {_describe(status)}.")
    _out(
        "Your MCP client can now use this profile. "
        "Check with: taglinc-google-ads-mcp doctor --online"
    )
    return EXIT_OK


def _auth_status(manager: AuthManager, *, online: bool, as_json: bool) -> int:
    status = manager.status()
    online_error: str | None = None
    if online and status.state == "configured":
        try:
            manager.verify_online()
        except (CredentialError, NotAuthenticatedError) as exc:
            online_error = str(exc)
    if as_json:
        payload = status.model_dump()
        if online:
            payload["online_check"] = "failed" if online_error else "ok"
            payload["online_error"] = online_error
        _out(json.dumps(payload, indent=2))
    else:
        _out(f"profile   {status.profile}")
        _out(f"state     {status.state}")
        if status.kind:
            _out(f"kind      {status.kind} ({status.backend})")
            _out(f"scopes    {', '.join(status.granted_scopes) or '-'}")
        if status.missing_scopes:
            _out(f"missing   {', '.join(status.missing_scopes)}")
        if online and status.state == "configured":
            _out(f"google    {'FAILED: ' + online_error if online_error else 'refresh OK'}")
        if status.message:
            _out(f"note      {status.message}")
    healthy = status.state in {"configured", "not_configured"} and online_error is None
    return EXIT_OK if healthy else EXIT_ERROR


def _auth_list(manager: AuthManager) -> int:
    profiles = manager.store.list_profiles()
    if not profiles:
        _out("No stored profiles.")
        return EXIT_OK
    for info in profiles:
        who = f" {info.service_account_email}" if info.service_account_email else ""
        _out(f"{info.profile:<20} {info.kind:<16} {info.backend:<8} {info.created_at}{who}")
    return EXIT_OK


def _auth_revoke(manager: AuthManager, *, assume_yes: bool) -> int:
    status = manager.status()
    if status.state in {"not_configured", "store_unavailable"}:
        _err(status.message or "nothing to revoke.")
        return EXIT_ERROR
    question = (
        f"Revoke Google access for profile '{manager.profile}' and delete it from this machine? "
        "Your MCP clients will lose access until you log in again."
    )
    if not assume_yes and not _confirm(question):
        _err("cancelled.")
        return EXIT_ERROR
    result = manager.revoke()
    if result == "revoked":
        _out("Access revoked at Google and local credentials deleted.")
    elif result == "already_invalid":
        _out("Google reported the token was already invalid; local credentials deleted.")
    else:
        _out(
            "Local credentials deleted. Service accounts and ADC are not revoked by this "
            "command: remove the service account user in Google Ads "
            "(Admin → Access and security) or run "
            "`gcloud auth application-default revoke`."
        )
    return EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        settings = load_settings()
        if args.profile:
            settings = dataclasses.replace(settings, profile=validate_profile(args.profile))
        if args.demo:
            settings = dataclasses.replace(settings, demo=True)
    except ConfigError as exc:
        _err(f"configuration error: {exc}")
        return EXIT_CONFIG

    if args.command == "doctor":
        return _doctor(settings, online=args.online)
    if args.command == "auth":
        return _auth(settings, args)
    if args.command == "http-token":
        return _http_token(settings, args.token_command)
    if args.command == "install-config":
        return _install_config(args)
    return _serve(settings, args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
