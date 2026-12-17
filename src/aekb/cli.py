"""Typer CLI for AEKB Workspace Integration, Benchmarks, Skills Validation, Backups, API & MCP."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

import typer
import uvicorn
from typer.core import TyperGroup

from aekb.adapters.sqlite_platform import SQLitePlatformStore
from aekb.api.app import create_app, validate_api_bind_security
from aekb.config import AEKBSettings, ensure_seeded_runtime_db
from aekb.evaluation.retrieval_benchmark import evaluate_retrieval_suite
from aekb.ingestion.factory import IncrementalKnowledgeFactory, SourceSpec
from aekb.mcp.server import main as mcp_main
from aekb.observability.telemetry import create_platform_backup, restore_platform_backup
from aekb.packs.manager import KnowledgePackManager
from aekb.retrieval.orchestrator import RetrievalOrchestrator
from aekb.runtime.library import UserLibraryManager
from aekb.runtime.state_machine import RuntimeInstallOrchestrator
from aekb.services.platform import AEKBPlatformService
from aekb.skills.validator import validate_skills_directory
from aekb.workspace.installer import WorkspaceIntegrationManager
from aekb.workspace.portable_installer import PortableAEKBInstaller


class _IngestGroup(TyperGroup):
    """Route `aekb ingest <dir> --category ...` to `dir` while keeping `aekb ingest run ...` intact."""

    def resolve_command(self, ctx: typer.Context, args: list[str]) -> Any:
        if args and args[0] not in self.commands and not args[0].startswith("-"):
            return super().resolve_command(ctx, ["dir", *args])
        return super().resolve_command(ctx, args)


app = typer.Typer(name="aekb", help="AEKB Engineering Intelligence Platform CLI", no_args_is_help=True)
workspace_app = typer.Typer(name="workspace", help="Install, update, doctor, and uninstall AEKB in target projects")
packs_app = typer.Typer(name="packs", help="Build, install, verify, inspect, update, and remove Knowledge Packs")
sources_app = typer.Typer(name="sources", help="List and inspect registered AEKB knowledge sources")
ingest_app = typer.Typer(
    name="ingest",
    cls=_IngestGroup,
    help="Ingest a local directory (`aekb ingest ./docs --category ...`) or run Knowledge Factory (`aekb ingest run ...`)",
)
book_app = typer.Typer(name="book", help="Add, remove, and list user library books")
category_app = typer.Typer(name="category", help="List, create, and move book categories")
app.add_typer(workspace_app, name="workspace")
app.add_typer(packs_app, name="packs")
app.add_typer(packs_app, name="pack")
app.add_typer(sources_app, name="sources")
app.add_typer(ingest_app, name="ingest")
app.add_typer(book_app, name="book")
app.add_typer(category_app, name="category")


def _print_preview(preview: dict) -> None:
    typer.echo(json.dumps({
        "target_root": preview.get("target_root"),
        "aekb_version": preview.get("aekb_version"),
        "install_mode": preview.get("install_mode"),
        "files_to_add_count": len(preview.get("files_to_add", [])),
        "files_to_modify": preview.get("files_to_modify", []),
        "configs_to_merge": preview.get("configs_to_merge", []),
        "preserved_user_files": preview.get("preserved_user_files", []),
        "conflicts": preview.get("conflicts", []),
    }, indent=2))


@workspace_app.command("install")
def workspace_install(
    project_path: Path = typer.Argument(..., help="Target workspace directory"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview changes without modifying target"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Confirm installation without interactive prompt"),
    force: bool = typer.Option(False, "--force", help="Overwrite conflicting files"),
    symlink: bool = typer.Option(False, "--symlink", help="Use symlinks instead of copy (disabled by default)"),
    project_id: Optional[str] = typer.Option(None, "--project-id", help="Explicit project ID"),
) -> None:
    mgr = WorkspaceIntegrationManager(AEKBSettings())
    preview = mgr.install_or_update(project_path, dry_run=True, force=force, symlink=symlink, project_id=project_id)
    _print_preview(preview)
    if dry_run:
        return
    if preview["conflicts"]:
        typer.echo("Conflicts detected; aborting.", err=True)
        raise typer.Exit(code=1)
    confirmed = yes or typer.confirm("Apply AEKB workspace installation?")
    if not confirmed:
        typer.echo("Cancelled by user.")
        raise typer.Exit(code=1)
    res = mgr.install_or_update(project_path, dry_run=False, confirmed=True, force=force, symlink=symlink, project_id=project_id)
    typer.echo(json.dumps({"action": res["action"], "project_id": res["project_id"], "backup_dir": res["backup_dir"]}, indent=2))


@workspace_app.command("update")
def workspace_update(
    project_path: Path = typer.Argument(..., help="Target workspace directory"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview update without modifying target"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Confirm update without interactive prompt"),
    force: bool = typer.Option(False, "--force", help="Overwrite locally modified AEKB files"),
) -> None:
    mgr = WorkspaceIntegrationManager(AEKBSettings())
    preview = mgr.install_or_update(project_path, dry_run=True, force=force)
    _print_preview(preview)
    if dry_run:
        return
    if preview["conflicts"]:
        typer.echo("Conflicts detected; aborting.", err=True)
        raise typer.Exit(code=1)
    confirmed = yes or typer.confirm("Apply AEKB workspace update?")
    if not confirmed:
        raise typer.Exit(code=1)
    res = mgr.install_or_update(project_path, dry_run=False, confirmed=True, force=force)
    typer.echo(json.dumps({"action": res["action"], "project_id": res["project_id"], "backup_dir": res["backup_dir"]}, indent=2))


@workspace_app.command("status")
def workspace_status(project_path: Path = typer.Argument(..., help="Target workspace directory")) -> None:
    mgr = WorkspaceIntegrationManager(AEKBSettings())
    typer.echo(json.dumps(mgr.status(project_path), indent=2))


@workspace_app.command("doctor")
def workspace_doctor(project_path: Path = typer.Argument(..., help="Target workspace directory")) -> None:
    mgr = WorkspaceIntegrationManager(AEKBSettings())
    res = mgr.doctor(project_path)
    typer.echo(json.dumps(res, indent=2))
    if not res.get("healthy"):
        raise typer.Exit(code=1)


@workspace_app.command("uninstall")
def workspace_uninstall(
    project_path: Path = typer.Argument(..., help="Target workspace directory"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview uninstall without removing files"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Confirm uninstall without interactive prompt"),
) -> None:
    mgr = WorkspaceIntegrationManager(AEKBSettings())
    preview = mgr.uninstall(project_path, dry_run=True)
    typer.echo(json.dumps(preview, indent=2))
    if dry_run:
        return
    confirmed = yes or typer.confirm("Uninstall AEKB-managed files (preserving all user files)?")
    if not confirmed:
        raise typer.Exit(code=1)
    res = mgr.uninstall(project_path, dry_run=False, confirmed=True)
    typer.echo(json.dumps(res, indent=2))


@app.command("validate-skills")
def cmd_validate_skills(skills_dir: Optional[Path] = typer.Option(None, "--skills-dir")) -> None:
    settings = AEKBSettings()
    target = skills_dir or (settings.root_dir / ".agents" / "skills")
    res = validate_skills_directory(target)
    typer.echo(json.dumps(res, indent=2))
    if not res.get("valid"):
        raise typer.Exit(code=1)


@app.command("benchmark")
def cmd_benchmark(mode: str = "hybrid", top_k: int = 5) -> None:
    settings = AEKBSettings()
    store = SQLitePlatformStore(ensure_seeded_runtime_db(settings))
    orch = RetrievalOrchestrator(settings, store)
    res = evaluate_retrieval_suite(orch, store, top_k=top_k, mode=mode)
    typer.echo(json.dumps(res, indent=2))
    if res.get("regression_detected") or not res.get("evaluation_valid", True):
        raise typer.Exit(code=1)


@app.command("backup")
def cmd_backup(label: str = "cli") -> None:
    res = create_platform_backup(AEKBSettings(), label=label)
    typer.echo(json.dumps(res, indent=2))


@app.command("restore")
def cmd_restore(backup_dir: Path = typer.Argument(...)) -> None:
    res = restore_platform_backup(AEKBSettings(), backup_dir)
    typer.echo(json.dumps(res, indent=2))


@app.command("search")
def cmd_search(
    query: str = typer.Argument(..., help="Engineering query text"),
    top_k: int = typer.Option(6, "--top-k", "-k"),
    mode: str = typer.Option("hybrid", "--mode", "-m"),
    domain: Optional[str] = typer.Option(None, "--domain"),
    source_type: Optional[str] = typer.Option(None, "--source-type"),
    author: Optional[str] = typer.Option(None, "--author"),
    edition: Optional[str] = typer.Option(None, "--edition"),
) -> None:
    svc = AEKBPlatformService(AEKBSettings())
    res = svc.aekb_search_evidence(
        query=query,
        top_k=top_k,
        mode=mode,
        domain=domain,
        source_type=source_type,
        author=author,
        edition=edition,
    )
    typer.echo(json.dumps(res, indent=2, default=str))


@app.command("source")
def cmd_source(source_id: str = typer.Argument(..., help="Source identifier")) -> None:
    svc = AEKBPlatformService(AEKBSettings())
    try:
        res = svc.aekb_get_source(source_id)
    except KeyError as exc:
        typer.echo(json.dumps({"error": str(exc)}, indent=2), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(json.dumps(res, indent=2, default=str))


@app.command("passage")
def cmd_passage(
    passage_id: str = typer.Argument(..., help="Passage identifier (<SOURCE_ID>::chunk_<N>)"),
    context_window: int = typer.Option(1, "--context-window"),
) -> None:
    svc = AEKBPlatformService(AEKBSettings())
    try:
        res = svc.aekb_get_passage(passage_id, context_window=context_window)
    except KeyError as exc:
        typer.echo(json.dumps({"error": str(exc)}, indent=2), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(json.dumps(res, indent=2, default=str))


@app.command("examples")
def cmd_examples(
    topic: str = typer.Argument(..., help="Implementation pattern or code topic"),
    language: Optional[str] = typer.Option(None, "--language"),
    domain: Optional[str] = typer.Option(None, "--domain"),
    top_k: int = typer.Option(5, "--top-k", "-k"),
) -> None:
    svc = AEKBPlatformService(AEKBSettings())
    typer.echo(json.dumps(svc.aekb_find_examples(topic=topic, language=language, domain=domain, top_k=top_k), indent=2, default=str))


@app.command("related")
def cmd_related(
    target: str = typer.Argument(..., help="Passage ID or concept query"),
    top_k: int = typer.Option(5, "--top-k", "-k"),
) -> None:
    svc = AEKBPlatformService(AEKBSettings())
    typer.echo(json.dumps(svc.aekb_get_related_evidence(target=target, top_k=top_k), indent=2, default=str))


@app.command("check-evidence")
def cmd_check_evidence(
    claim: str = typer.Argument(..., help="Engineering claim to verify against AEKB evidence"),
    passage_id: Optional[list[str]] = typer.Option(None, "--passage-id"),
    top_k: int = typer.Option(5, "--top-k", "-k"),
) -> None:
    svc = AEKBPlatformService(AEKBSettings())
    typer.echo(json.dumps(svc.aekb_check_evidence(claim=claim, passage_ids=passage_id, top_k=top_k), indent=2, default=str))


@app.command("health")
def cmd_health() -> None:
    svc = AEKBPlatformService(AEKBSettings())
    res = svc.aekb_health()
    typer.echo(json.dumps(res, indent=2, default=str))
    if res.get("status") == "unavailable":
        raise typer.Exit(code=1)


@packs_app.command("list")
def packs_list() -> None:
    mgr = KnowledgePackManager(AEKBSettings())
    typer.echo(json.dumps({"packs": mgr.list_packs()}, indent=2, default=str))


@packs_app.command("info")
def packs_info(pack_id: str = typer.Argument(..., help="Pack ID")) -> None:
    mgr = KnowledgePackManager(AEKBSettings())
    try:
        typer.echo(json.dumps(mgr.get_pack_info(pack_id), indent=2, default=str))
    except KeyError as exc:
        typer.echo(json.dumps({"error": str(exc)}), err=True)
        raise typer.Exit(code=1) from exc


@packs_app.command("build")
def packs_build(
    profile: str = typer.Option("core", "--profile", "-p", help="core, standard, or full"),
    pack_id: Optional[str] = typer.Option(None, "--pack-id"),
    version: str = typer.Option("1.0.0", "--version"),
) -> None:
    mgr = KnowledgePackManager(AEKBSettings())
    typer.echo(json.dumps(mgr.build_pack(profile=profile, pack_id=pack_id, pack_version=version), indent=2, default=str))


@packs_app.command("verify")
def packs_verify(pack_id: str = typer.Argument(..., help="Pack ID")) -> None:
    mgr = KnowledgePackManager(AEKBSettings())
    res = mgr.verify_pack(pack_id)
    typer.echo(json.dumps(res, indent=2, default=str))
    if not res.get("valid"):
        raise typer.Exit(code=1)


@packs_app.command("install")
def packs_install(source: str = typer.Argument(..., help="Pack name (core, python, ...), directory, or .tar.gz archive")) -> None:
    mgr = KnowledgePackManager(AEKBSettings())
    typer.echo(json.dumps(mgr.install_pack(source), indent=2, default=str))


@packs_app.command("update")
def packs_update(
    pack_id: str = typer.Argument(..., help="Pack ID or short name"),
    version: str = typer.Option("1.0.1", "--version"),
) -> None:
    mgr = KnowledgePackManager(AEKBSettings())
    typer.echo(json.dumps(mgr.update_pack(pack_id, new_version=version), indent=2, default=str))


@packs_app.command("remove")
def packs_remove(pack_id: str = typer.Argument(..., help="Pack ID")) -> None:
    mgr = KnowledgePackManager(AEKBSettings())
    typer.echo(json.dumps(mgr.remove_pack(pack_id), indent=2, default=str))


@book_app.command("add")
def book_add(
    source: str = typer.Argument(..., help="Local file path or remote HTTP(S) URL"),
    category: list[str] = typer.Option(["general"], "--category", "-c", help="Category (repeatable)"),
    title: Optional[str] = typer.Option(None, "--title"),
    license_id: str = typer.Option("LOCAL-USER-AUTHORIZED", "--license"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Grant download consent if remote URL"),
) -> None:
    mgr = UserLibraryManager(AEKBSettings())
    try:
        res = mgr.add_book(source, categories=category, title=title, license_id=license_id, consent_granted=yes)
    except Exception as exc:
        typer.echo(json.dumps({"error": str(exc)}, indent=2), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(json.dumps(res, indent=2, default=str))
    if res.get("status") == "consent_required":
        raise typer.Exit(code=2)


@book_app.command("remove")
def book_remove(book_identifier: str = typer.Argument(..., help="Book ID or exact title")) -> None:
    mgr = UserLibraryManager(AEKBSettings())
    try:
        res = mgr.remove_book(book_identifier)
    except KeyError as exc:
        typer.echo(json.dumps({"error": str(exc)}, indent=2), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(json.dumps(res, indent=2, default=str))


@book_app.command("list")
def book_list(category: Optional[str] = typer.Option(None, "--category", "-c")) -> None:
    mgr = UserLibraryManager(AEKBSettings())
    typer.echo(json.dumps({"books": mgr.list_books(category=category)}, indent=2, default=str))


@category_app.command("list")
def category_list() -> None:
    mgr = UserLibraryManager(AEKBSettings())
    typer.echo(json.dumps({"categories": mgr.list_categories()}, indent=2, default=str))


@category_app.command("add")
def category_add(name: str = typer.Argument(..., help="Category name")) -> None:
    mgr = UserLibraryManager(AEKBSettings())
    typer.echo(json.dumps(mgr.add_category(name), indent=2, default=str))


@category_app.command("move")
def category_move(
    book: str = typer.Argument(..., help="Book ID or exact title"),
    category: str = typer.Argument(..., help="Target category"),
    keep_existing: bool = typer.Option(False, "--keep-existing"),
) -> None:
    mgr = UserLibraryManager(AEKBSettings())
    try:
        res = mgr.move_book_category(book, category, keep_existing=keep_existing)
    except Exception as exc:
        typer.echo(json.dumps({"error": str(exc)}, indent=2), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(json.dumps(res, indent=2, default=str))


@sources_app.command("list")
def sources_list(
    query: Optional[str] = typer.Option(None, "--query", "-q"),
    category: Optional[str] = typer.Option(None, "--category"),
    limit: int = typer.Option(20, "--limit"),
) -> None:
    svc = AEKBPlatformService(AEKBSettings())
    typer.echo(json.dumps(svc.search_books_and_sources(query=query, category=category, limit=limit), indent=2, default=str))


@ingest_app.command("dir")
def ingest_dir(
    directory: Path = typer.Argument(..., help="Local documents directory to ingest incrementally"),
    category: str = typer.Option("project-docs", "--category", "-c"),
    license_id: str = typer.Option("LOCAL-USER-AUTHORIZED", "--license"),
    job_id: str = typer.Option("dir-ingest", "--job-id"),
) -> None:
    mgr = UserLibraryManager(AEKBSettings())
    try:
        res = mgr.ingest_directory(directory, category=category, license_id=license_id, job_id=job_id)
    except Exception as exc:
        typer.echo(json.dumps({"error": str(exc)}, indent=2), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(json.dumps(res, indent=2, default=str))


@ingest_app.command("run")
def ingest_run(
    location: str = typer.Option(..., "--source", help="Local file path or public http(s) URL"),
    source_id: str = typer.Option(..., "--source-id"),
    title: str = typer.Option(..., "--title"),
    target_dir: Path = typer.Option(..., "--target-dir", help="Target mutable pack/index directory"),
    domain: str = typer.Option("software-engineering", "--domain"),
    license_id: str = typer.Option("CC-BY-4.0", "--license"),
    job_id: str = typer.Option("cli-ingest", "--job-id"),
) -> None:
    fac = IncrementalKnowledgeFactory(AEKBSettings())
    spec = SourceSpec(
        source_id=source_id,
        title=title,
        location=location,
        domain=domain,
        license_id=license_id,
    )
    res = fac.ingest_source(spec, target_dir, job_id=job_id)
    typer.echo(json.dumps(res, indent=2, default=str))
    if res.get("status") in {"blocked", "downloaded_unverified"}:
        raise typer.Exit(code=1)


@app.command("init")
def cmd_runtime_init(
    target_dir: Path = typer.Argument(Path("."), help="Target project directory"),
    agent: Optional[str] = typer.Option(None, "--agent", "-a", help="antigravity, claude-code, codex, generic, or all"),
    profile: Optional[str] = typer.Option(None, "--profile", "-p", help="Lite, Standard, FastLocal, Offline, Remote, Enterprise"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Consent to optional downloads and prompts"),
    offline: bool = typer.Option(False, "--offline", help="Keep installation strictly offline"),
    remote_url: str = typer.Option("", "--remote-url", help="Trusted remote AEKB API URL"),
    remote_trusted: bool = typer.Option(False, "--remote-trusted", help="Mark remote API as trusted"),
    json_output: bool = typer.Option(False, "--json", help="Emit structured JSON output"),
) -> None:
    orch = RuntimeInstallOrchestrator(AEKBSettings())
    try:
        res = orch.init(
            target_dir,
            agent=agent,
            profile=profile,
            yes=yes,
            consent_optional=yes,
            offline=offline,
            remote_url=remote_url,
            remote_trusted=remote_trusted,
        )
    except Exception as exc:
        typer.echo(json.dumps({"error": str(exc)}, indent=2), err=True)
        raise typer.Exit(code=1) from exc
    if json_output:
        typer.echo(json.dumps(res, indent=2, default=str))
    else:
        typer.echo(res["summary_text"])


@app.command("resume")
def cmd_runtime_resume(
    target_dir: Path = typer.Argument(Path("."), help="Target project directory"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Confirm optional downloads"),
    json_output: bool = typer.Option(False, "--json", help="Emit structured JSON output"),
) -> None:
    orch = RuntimeInstallOrchestrator(AEKBSettings())
    try:
        res = orch.resume(target_dir, consent_optional=yes)
    except Exception as exc:
        typer.echo(json.dumps({"error": str(exc)}, indent=2), err=True)
        raise typer.Exit(code=1) from exc
    if json_output:
        typer.echo(json.dumps(res, indent=2, default=str))
    else:
        typer.echo(json.dumps({"stage": res["stage"], "resumed": res["resumed_components"], "still_pending": res["still_pending"]}, indent=2))


@app.command("repair")
def cmd_runtime_repair(
    target_dir: Path = typer.Argument(Path("."), help="Target project directory"),
    json_output: bool = typer.Option(False, "--json", help="Emit structured JSON output"),
) -> None:
    orch = RuntimeInstallOrchestrator(AEKBSettings())
    try:
        res = orch.repair(target_dir)
    except Exception as exc:
        typer.echo(json.dumps({"error": str(exc)}, indent=2), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(json.dumps(res, indent=2, default=str))


@app.command("retry")
def cmd_runtime_retry(
    component: str = typer.Argument(..., help="Component ID to retry"),
    target_dir: Path = typer.Argument(Path("."), help="Target project directory"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Confirm optional download"),
) -> None:
    orch = RuntimeInstallOrchestrator(AEKBSettings())
    try:
        res = orch.retry(target_dir, component, consent_optional=yes)
    except Exception as exc:
        typer.echo(json.dumps({"error": str(exc)}, indent=2), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(json.dumps(res, indent=2, default=str))


@app.command("install")
def cmd_portable_install(
    target_dir: Path = typer.Argument(..., help="Target project directory"),
    agent: str = typer.Option("antigravity", "--agent", "-a", help="antigravity, claude-code, codex, generic, or all"),
    pack: Optional[str] = typer.Option(None, "--pack", "-p", help="Verify/bind local pack profile: core, standard, or full"),
    with_maintainer: bool = typer.Option(False, "--with-maintainer", help="Also install aekb-knowledge-maintainer skill"),
    surface: str = typer.Option("public", "--surface", help="MCP surface: public, maintainer, legacy_v1, or all"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview installation without writing files"),
) -> None:
    inst = PortableAEKBInstaller(AEKBSettings())
    try:
        res = inst.install(
            target_dir,
            agent=agent,
            pack=pack,
            with_maintainer=with_maintainer,
            surface=surface,
            dry_run=dry_run,
        )
    except Exception as exc:
        typer.echo(json.dumps({"error": str(exc)}, indent=2), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(json.dumps(res, indent=2, default=str))


@app.command("status")
def cmd_portable_status(
    target_dir: Path = typer.Argument(Path("."), help="Target project directory"),
) -> None:
    inst = PortableAEKBInstaller(AEKBSettings())
    typer.echo(json.dumps(inst.status(target_dir), indent=2, default=str))


@app.command("doctor")
def cmd_portable_doctor(
    target_dir: Path = typer.Argument(Path("."), help="Target project directory"),
) -> None:
    inst = PortableAEKBInstaller(AEKBSettings())
    res = inst.doctor(target_dir)
    typer.echo(json.dumps(res, indent=2, default=str))
    if not res.get("healthy"):
        raise typer.Exit(code=1)


@app.command("update")
def cmd_portable_update(
    target_dir: Path = typer.Argument(Path("."), help="Target project directory"),
    with_maintainer: Optional[bool] = typer.Option(None, "--with-maintainer/--without-maintainer"),
    force: bool = typer.Option(False, "--force", help="Overwrite locally modified AEKB-managed files after backup"),
) -> None:
    inst = PortableAEKBInstaller(AEKBSettings())
    try:
        res = inst.update(target_dir, with_maintainer=with_maintainer, force=force)
    except Exception as exc:
        typer.echo(json.dumps({"error": str(exc)}, indent=2), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(json.dumps(res, indent=2, default=str))


@app.command("uninstall")
def cmd_portable_uninstall(
    target_dir: Path = typer.Argument(Path("."), help="Target project directory"),
) -> None:
    inst = PortableAEKBInstaller(AEKBSettings())
    try:
        res = inst.uninstall(target_dir)
    except Exception as exc:
        typer.echo(json.dumps({"error": str(exc)}, indent=2), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(json.dumps(res, indent=2, default=str))


storage_app = typer.Typer(name="storage", help="Migrate passages into Postgres/DuckDB backends")
services_app = typer.Typer(name="services", help="Check external service health and fallback plan")
app.add_typer(storage_app, name="storage")
app.add_typer(services_app, name="services")


@storage_app.command("migrate")
def storage_migrate(
    to: str = typer.Option(..., "--to", help="postgres or duckdb"),
    dsn: str = typer.Option("", "--dsn", help="Postgres DSN (or env AEKB_POSTGRES_DSN)"),
    path: Optional[Path] = typer.Option(None, "--path", help="DuckDB file path"),
    limit: Optional[int] = typer.Option(None, "--limit", help="Max passages to copy"),
) -> None:
    from aekb.retrieval.index_config import resolve_active_index_config
    from aekb.runtime.backends import DuckDBStorageProvider, PostgresStorageProvider, migrate_sqlite_to_backend

    settings = AEKBSettings()
    src = resolve_active_index_config(settings).search_db_path
    target_l = to.strip().lower()
    if target_l == "postgres":
        target: Any = PostgresStorageProvider(dsn or settings.postgres_dsn)
    elif target_l == "duckdb":
        target = DuckDBStorageProvider(path or settings.duckdb_path)
    else:
        typer.echo(json.dumps({"error": f"Unsupported backend {to!r}; use postgres or duckdb"}), err=True)
        raise typer.Exit(code=2)
    try:
        res = migrate_sqlite_to_backend(src, target, limit=limit)
    except Exception as exc:
        typer.echo(json.dumps({"error": str(exc).splitlines()[0]}), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(json.dumps({"source": str(src), **res}, indent=2))


@services_app.command("check")
def services_check() -> None:
    from aekb.runtime.resilience import check_services

    typer.echo(json.dumps(check_services(AEKBSettings()), indent=2, default=str))


@app.command("serve-api")
def cmd_serve_api(host: str = "127.0.0.1", port: int = 8765) -> None:
    settings = AEKBSettings()
    validate_api_bind_security(host, settings.api_token)
    uvicorn.run(
        create_app(AEKBPlatformService(settings), bind_host=host),
        host=host,
        port=port,
        server_header=False,
    )


@app.command("serve-mcp")
def cmd_serve_mcp(
    surface: str = typer.Option(
        os.environ.get("AEKB_MCP_SURFACE", "legacy_v1"),
        "--surface",
        help="MCP tool surface: public (7 tools), maintainer, legacy_v1 (42 tools), or all",
    ),
) -> None:
    os.environ["AEKB_MCP_SURFACE"] = surface
    mcp_main()


if __name__ == "__main__":
    app()
