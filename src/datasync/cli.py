"""Click CLI for datasync-pro.

Entry point: ``datasync`` (defined in pyproject.toml ``[project.scripts]``).

Commands:
    sync      — sync source to destination
    validate  — validate a config file
    status    — show summary of the most recent sync run from the audit log
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Optional

import click

from datasync.config import ConfigError, load_config, SyncConfig
from datasync.sync import SyncClient


def _setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)-8s] %(name)s — %(message)s",
        datefmt="%H:%M:%S",
    )


@click.group()
@click.version_option(package_name="datasync-pro")
def cli() -> None:
    """datasync-pro — lightweight enterprise data synchronization."""


# ---------------------------------------------------------------------------
# sync
# ---------------------------------------------------------------------------

@cli.command()
@click.argument("source", required=False)
@click.argument("destination", required=False)
@click.option("-c", "--config", "config_path", default=None, metavar="PATH",
              help="Path to datasync.yml config file.")
@click.option("--conflict-strategy", default=None,
              type=click.Choice(["LAST_WRITE_WINS", "SKIP_ON_CONFLICT", "RENAME_ON_CONFLICT"],
                                case_sensitive=True),
              help="Conflict resolution strategy (overrides config).")
@click.option("--dry-run", is_flag=True, default=False,
              help="Preview changes without transferring any files.")
@click.option("--workers", default=None, type=int, metavar="N",
              help="Number of parallel transfer threads (overrides config).")
@click.option("--exclude", multiple=True, metavar="PATTERN",
              help="Glob patterns to exclude (repeatable). E.g. --exclude '*.tmp'")
@click.option("--checksum/--no-checksum", default=None,
              help="Enable or disable post-transfer checksum verification.")
@click.option("--fail-fast", is_flag=True, default=False,
              help="Abort on first error (overrides config).")
@click.option("-v", "--verbose", is_flag=True, default=False,
              help="Enable debug logging.")
def sync(
    source: Optional[str],
    destination: Optional[str],
    config_path: Optional[str],
    conflict_strategy: Optional[str],
    dry_run: bool,
    workers: Optional[int],
    exclude: tuple[str, ...],
    checksum: Optional[bool],
    fail_fast: bool,
    verbose: bool,
) -> None:
    """Sync SOURCE to DESTINATION.

    SOURCE and DESTINATION can be local paths or s3:// URIs.
    If omitted, they are read from the config file.

    \b
    Examples:
      datasync sync ./dist/ s3://my-bucket/dist/ --dry-run
      datasync sync /src/ /dst/ --conflict-strategy SKIP_ON_CONFLICT
      datasync sync --config datasync.yml --workers 8
    """
    _setup_logging(verbose)

    overrides: dict = {}
    if source:
        overrides["source"] = source
    if destination:
        overrides["destination"] = destination
    if conflict_strategy:
        overrides["conflict_strategy"] = conflict_strategy
    if dry_run:
        overrides["dry_run"] = True
    if workers is not None:
        overrides["max_workers"] = workers
    if exclude:
        overrides["exclude"] = list(exclude)
    if checksum is not None:
        overrides["checksum"] = checksum
    if fail_fast:
        overrides["fail_fast"] = True

    try:
        if config_path or not (source and destination):
            cfg = load_config(config_path, overrides=overrides or None)
        else:
            cfg = SyncConfig(
                source=source,
                destination=destination,
                **{k: v for k, v in overrides.items() if k not in ("source", "destination")},
            )
    except ConfigError as exc:
        click.echo(f"[error] {exc}", err=True)
        sys.exit(1)

    if cfg.dry_run:
        click.echo(click.style("Dry run — no files will be transferred.", fg="yellow"))

    click.echo(f"  Source      : {cfg.source}")
    click.echo(f"  Destination : {cfg.destination}")
    click.echo(f"  Strategy    : {cfg.conflict_strategy}")
    click.echo(f"  Workers     : {cfg.max_workers}")
    click.echo("")

    try:
        with SyncClient(cfg) as client:
            result = client.sync()
    except RuntimeError as exc:
        # fail_fast abort
        click.echo(click.style(f"[abort] {exc}", fg="red"), err=True)
        sys.exit(1)

    colour = "green" if result.ok else "red"
    click.echo(click.style(result.summary(), fg=colour))

    if result.errors:
        click.echo(f"\n{result.errors} error(s):")
        for path, exc in result.errors_detail[:10]:
            click.echo(f"  • {path}: {exc}")
        if len(result.errors_detail) > 10:
            click.echo(f"  … and {len(result.errors_detail) - 10} more")
        sys.exit(1)


# ---------------------------------------------------------------------------
# validate
# ---------------------------------------------------------------------------

@cli.command()
@click.option("-c", "--config", "config_path", default="datasync.yml", metavar="PATH",
              show_default=True, help="Path to the config file to validate.")
@click.option("-v", "--verbose", is_flag=True, default=False)
def validate(config_path: str, verbose: bool) -> None:
    """Validate a datasync config file.

    \b
    Examples:
      datasync validate
      datasync validate --config configs/prod.yml
    """
    _setup_logging(verbose)

    path = Path(config_path)
    if not path.exists():
        click.echo(click.style(f"[error] Config file not found: {path}", fg="red"), err=True)
        sys.exit(1)

    try:
        cfg = load_config(path)
    except ConfigError as exc:
        click.echo(click.style(f"[invalid] {exc}", fg="red"), err=True)
        sys.exit(1)

    click.echo(click.style(f"[ok] {path} is valid.", fg="green"))
    click.echo(f"  source      : {cfg.source}")
    click.echo(f"  destination : {cfg.destination}")
    click.echo(f"  strategy    : {cfg.conflict_strategy}")
    click.echo(f"  checksum    : {cfg.checksum}")
    click.echo(f"  max_workers : {cfg.max_workers}")
    click.echo(f"  dry_run     : {cfg.dry_run}")
    if cfg.exclude:
        click.echo(f"  exclude     : {list(cfg.exclude)}")
    if cfg.audit_path:
        click.echo(f"  audit_path  : {cfg.audit_path}")


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------

@cli.command()
@click.option("-c", "--config", "config_path", default="datasync.yml", metavar="PATH",
              show_default=True, help="Config file (used to find the audit log path).")
@click.option("--audit-log", default=None, metavar="PATH",
              help="Explicit path to the JSONL audit log (overrides config).")
@click.option("-n", "--last", default=1, type=int, metavar="N",
              show_default=True, help="Show the last N completed runs.")
@click.option("-v", "--verbose", is_flag=True, default=False)
def status(config_path: str, audit_log: Optional[str], last: int, verbose: bool) -> None:
    """Show the status of the most recent sync run(s).

    Reads the audit log and prints a summary of recent completed runs.

    \b
    Examples:
      datasync status
      datasync status --last 5
      datasync status --audit-log ./logs/datasync-audit.jsonl
    """
    _setup_logging(verbose)

    log_path: Optional[str] = audit_log
    if not log_path:
        try:
            cfg = load_config(config_path)
            log_path = cfg.audit_path
        except ConfigError:
            pass

    if not log_path:
        click.echo(
            "[error] No audit log path configured. "
            "Set audit.path in datasync.yml or use --audit-log.",
            err=True,
        )
        sys.exit(1)

    from datasync.audit import AuditLog

    log = AuditLog(log_path)
    if not log.path.exists():
        click.echo(f"[info] Audit log not found: {log_path}")
        sys.exit(0)

    entries = log.tail(500)
    runs = [e for e in entries if e.get("event") == "run_end"]

    if not runs:
        click.echo("[info] No completed sync runs found in the audit log.")
        sys.exit(0)

    for run in runs[-last:]:
        ts = run.get("timestamp", "unknown")
        transferred = run.get("transferred", 0)
        skipped = run.get("skipped", 0)
        conflicts = run.get("conflicts", 0)
        errors = run.get("errors", 0)
        mb = run.get("bytes_transferred", 0) / (1024 * 1024)
        dur = run.get("duration_seconds", 0)

        colour = "green" if errors == 0 else "red"
        click.echo(click.style(f"Run at {ts}", fg="cyan"))
        click.echo(
            click.style(
                f"  {transferred} transferred ({mb:.1f} MB), "
                f"{skipped} skipped, {conflicts} conflicts, {errors} errors "
                f"[{dur:.1f}s]",
                fg=colour,
            )
        )
