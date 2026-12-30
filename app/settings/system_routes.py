"""Settings → System endpoints: self-update, backup, webhook.

Updates and restore-from-backup both restart the process via os.execv
(the in-process Playwright renderer + admin UI come back ~1 s later).
Refused in ``--dev``: the werkzeug reloader owns restarts there.
All gated by the push manager's lock so a frame push can't race with a
tree-mutating operation.
"""

from __future__ import annotations

import io
import re
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

from flask import (
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from werkzeug.wrappers import Response

from app import backup as _backup_mod
from app import install_id as install_id_module
from app import updater as _updater_mod
from app.online import can_offer_online_features, online_enabled
from app.redirects import local_return_path

from ._shared import (
    bp,
    data_root,
    push_manager,
    refuse_in_container,
    refuse_in_dev,
    settings_store,
    system_redirect,
    updater,
)

if TYPE_CHECKING:
    from app.mcp_tokens import Token

# -- updates ------------------------------------------------------------


@bp.get("/settings/system/release-check")
def system_release_check() -> Response:
    """The Docker / bare-install Updates card polls this for the GitHub
    release check the page started in the background. Answers with the
    card's result block already rendered, plus whether a check is still
    running so the client knows to ask again. With Online features off
    it starts no check and answers with the opted-out block."""
    if not online_enabled(settings_store()):
        html = render_template(
            "_release_check.html",
            system_release_check=None,
            system_release_pending=False,
            system_release_offline=True,
        )
        return jsonify(pending=False, html=html)
    upd = updater()
    check = upd.release_check_status(str(current_app.config.get("APP_VERSION") or "0.0.0"))
    pending = upd.release_check_pending()
    html = render_template(
        "_release_check.html",
        system_release_check=check,
        system_release_pending=pending,
    )
    return jsonify(pending=pending, html=html)


@bp.post("/settings/system/update/check")
def system_update_check() -> Response:
    channel = (request.form.get("channel") or "edge").strip()
    try:
        check = updater().check_remote(channel)
    except _updater_mod.UpdaterError as err:
        flash(f"Check failed: {err}", "error")
        return system_redirect()
    if check.available:
        flash(
            f"Update available: {check.commits_behind} commit"
            f"{'s' if check.commits_behind != 1 else ''} behind "
            f"{check.target_ref}.",
            "ok",
        )
    else:
        flash(f"Up to date with {check.target_ref}.", "ok")
    return system_redirect()


@bp.post("/settings/system/update/apply")
def system_update_apply() -> Response:
    refused = refuse_in_dev() or refuse_in_container()
    if refused is not None:
        return refused
    channel = (request.form.get("channel") or "edge").strip()
    force = request.form.get("force") == "1"
    push_mgr = push_manager()
    try:
        result = updater().apply_update(channel, force=force, push_lock=push_mgr._lock)
    except _updater_mod.UpdaterError as err:
        flash(str(err), "error")
        return system_redirect()
    if not result.ok:
        flash(f"Update failed: {result.error or 'unknown error'}", "error")
        return system_redirect()
    if result.from_sha == result.to_sha:
        flash(f"Already up to date ({result.to_sha[:7]}).", "ok")
        return system_redirect()
    note = f"Updated {result.from_sha[:7]} → {result.to_sha[:7]}"
    if result.pip_changed:
        note += " (deps reinstalled)"
    flash(note + ". Restarting…", "ok")
    updater().restart(delay_s=1.5)
    return system_redirect()


@bp.post("/settings/system/update/rollback")
def system_update_rollback() -> Response:
    refused = refuse_in_dev() or refuse_in_container()
    if refused is not None:
        return refused
    push_mgr = push_manager()
    try:
        result = updater().rollback_last(push_lock=push_mgr._lock)
    except _updater_mod.UpdaterError as err:
        flash(str(err), "error")
        return system_redirect()
    if not result.ok:
        flash(f"Rollback failed: {result.error or 'unknown error'}", "error")
        return system_redirect()
    flash(f"Rolled back to {result.to_sha[:7]}. Restarting…", "ok")
    updater().restart(delay_s=1.5)
    return system_redirect()


# -- backups ------------------------------------------------------------


@bp.post("/settings/system/backup/create")
def system_backup_create() -> Response:
    note = (request.form.get("note") or "").strip()[:200]
    try:
        backup = _backup_mod.create(data_root(), label=_backup_mod.LABEL_MANUAL, note=note)
    except OSError as err:
        flash(f"Backup failed: {err}", "error")
        return system_redirect()
    flash(f"Backup created: {backup.id} ({backup.bytes // 1024} KB).", "ok")
    return system_redirect()


@bp.get("/settings/system/backup/<backup_id>/download")
def system_backup_download(backup_id: str) -> Response:
    backup = _backup_mod.get(data_root(), backup_id)
    if backup is None:
        return Response("backup not found", status=404)
    # Serve from a BytesIO so the underlying file is fully read + closed
    # before the response is built, avoids a lingering file handle that
    # finalizers complain about under the test client.
    data = backup.path.read_bytes()
    return send_file(
        io.BytesIO(data),
        as_attachment=True,
        download_name=f"tesserae-backup-{backup_id}.zip",
        mimetype="application/zip",
    )


@bp.post("/settings/system/backup/<backup_id>/restore")
def system_backup_restore(backup_id: str) -> Response:
    refused = refuse_in_dev()
    if refused is not None:
        return refused
    push_mgr = push_manager()
    if not push_mgr._lock.acquire(blocking=True, timeout=10):
        flash("Another push is in flight, try again in a moment.", "error")
        return system_redirect()
    try:
        try:
            _backup_mod.restore(data_root(), backup_id)
        except (FileNotFoundError, ValueError, OSError) as err:
            flash(f"Restore failed: {err}", "error")
            return system_redirect()
    finally:
        push_mgr._lock.release()
    flash(f"Restored from {backup_id}. Restarting…", "ok")
    updater().restart(delay_s=1.5)
    return system_redirect()


@bp.post("/settings/system/backup/<backup_id>/delete")
def system_backup_delete(backup_id: str) -> Response:
    if _backup_mod.delete(data_root(), backup_id):
        flash(f"Deleted backup {backup_id}.", "ok")
    else:
        flash(f"No backup named {backup_id}.", "error")
    return system_redirect()


# -- one-shot export / import (migrate to a fresh Tesserae) -------------


@bp.get("/settings/system/data/export")
def system_data_export() -> Response:
    """Generate a fresh data ``.zip`` and stream it to the user. Reuses
    the backup machinery (same exclusions: gallery photos + the render
    cache stay out) but deletes the staged file afterwards so this
    doesn't pollute the Backups list. For moving data between Tesserae
    installs, restore-from-existing-backup is the in-place flow."""
    try:
        backup = _backup_mod.create(data_root(), label=_backup_mod.LABEL_MANUAL, note="export")
    except OSError as err:
        flash(f"Export failed: {err}", "error")
        return system_redirect()
    try:
        data = backup.path.read_bytes()
    finally:
        backup.path.unlink(missing_ok=True)
    import time as _time

    fname = f"tesserae-data-{_time.strftime('%Y%m%d-%H%M%S')}.zip"
    return send_file(
        io.BytesIO(data),
        as_attachment=True,
        download_name=fname,
        mimetype="application/zip",
    )


@bp.post("/settings/system/data/import")
def system_data_import() -> Response:
    """Accept a zip uploaded from another Tesserae install and apply it
    in place of the current ``data/``. Same exclusions as restore
    (the current gallery photos + cached renders stay put), and a
    ``pre-import`` backup of the current data is taken first. Unless the
    form opts in with ``take_identity=1``, this server keeps its own
    password, login settings and identity (#349, see
    :data:`app.backup.IDENTITY_SECTIONS`). Restarts
    the server afterwards on production; in --dev mode the os.execv
    restart fights the werkzeug reloader, so we extract the zip and
    leave it to the user to stop + start the dev server manually."""
    upload = request.files.get("archive")
    if upload is None or not upload.filename:
        flash("Pick a Tesserae export zip to import.", "error")
        return system_redirect()
    return _apply_import(
        upload.read(), upload.filename or "", request.form.get("take_identity") == "1"
    )


# A zip over this size is sent in pieces (system_data_import_chunk). Home
# Assistant's ingress proxy refuses any request body over 16 MiB, and an
# export from a server with plugin caches in it (GTFS feeds, say) passes that
# easily, so through the HA sidebar a one-request upload of a big export never
# reaches us. The pieces stay well under the cap; the import itself is the same.
IMPORT_CHUNK_BYTES = 8 * 1024 * 1024
_IMPORT_CHUNK_MAX = 12 * 1024 * 1024
_IMPORT_TOTAL_MAX = 4 * 1024 * 1024 * 1024
_IMPORT_PARTS_MAX = _IMPORT_TOTAL_MAX // IMPORT_CHUNK_BYTES
_IMPORT_STALE_S = 3600
_UPLOAD_ID_RE = re.compile(r"^[0-9a-f]{32}$")


def _import_parts_dir() -> Path:
    """Pieces wait outside data/, which the import replaces and every backup
    snapshots, in the system temp dir."""
    d = Path(tempfile.gettempdir()) / "tesserae-import"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _drop_stale_parts(d: Path) -> None:
    cutoff = time.time() - _IMPORT_STALE_S
    for f in d.iterdir():
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            pass


def _chunk_refused(status: int, error: str) -> Response:
    resp = jsonify(ok=False, error=error)
    resp.status_code = status
    return resp


@bp.post("/settings/system/data/import/chunk")
def system_data_import_chunk() -> Response:
    """One piece of a large import zip, as the raw request body. The page
    names the upload with a random id and numbers the pieces from 0;
    system_data_import_finish joins them once all have arrived."""
    upload_id = (request.args.get("upload") or "").strip()
    try:
        index = int(request.args.get("index", ""))
    except ValueError:
        index = -1
    if not _UPLOAD_ID_RE.match(upload_id) or not 0 <= index < _IMPORT_PARTS_MAX:
        return _chunk_refused(400, "bad upload id or piece number")
    body = request.get_data(cache=False)
    if not body or len(body) > _IMPORT_CHUNK_MAX:
        return _chunk_refused(400, "piece is empty or too large")
    d = _import_parts_dir()
    _drop_stale_parts(d)
    held = sum(f.stat().st_size for f in d.glob(f"{upload_id}.*"))
    if held + len(body) > _IMPORT_TOTAL_MAX:
        return _chunk_refused(413, "upload is too large")
    (d / f"{upload_id}.{index:06d}").write_bytes(body)
    return jsonify(ok=True, index=index)


@bp.post("/settings/system/data/import/finish")
def system_data_import_finish() -> Response:
    """Join the pieces of a large import zip and import it exactly as
    system_data_import would a single upload."""
    upload_id = (request.form.get("upload") or "").strip()
    try:
        count = int(request.form.get("parts", ""))
    except ValueError:
        count = 0
    if not _UPLOAD_ID_RE.match(upload_id) or not 0 < count <= _IMPORT_PARTS_MAX:
        flash("Import failed: the upload didn't arrive whole. Try again.", "error")
        return system_redirect()
    d = _import_parts_dir()
    parts = [d / f"{upload_id}.{i:06d}" for i in range(count)]
    try:
        if not all(p.is_file() for p in parts):
            flash("Import failed: part of the upload is missing. Try again.", "error")
            return system_redirect()
        raw = b"".join(p.read_bytes() for p in parts)
    finally:
        for f in d.glob(f"{upload_id}.*"):
            f.unlink(missing_ok=True)
    filename = (request.form.get("filename") or "")[:200]
    return _apply_import(raw, filename, request.form.get("take_identity") == "1")


def _apply_import(raw: bytes, filename: str, take_identity: bool) -> Response:
    """Validate an export zip and import it over data/; shared by the
    one-request upload and the joined pieces of a large one."""
    if not raw:
        flash("Uploaded file was empty.", "error")
        return system_redirect()

    # Validate it's a real Tesserae export before we let it touch
    # data/. Also guard against zip-slip, backup.restore writes each
    # member to ``td_path / member`` without sanitisation, so a member
    # like ``../../etc/x`` would land outside the temp stage.
    import zipfile as _zipfile
    from pathlib import PurePosixPath

    try:
        with _zipfile.ZipFile(io.BytesIO(raw)) as zf:
            names = zf.namelist()
    except _zipfile.BadZipFile:
        flash("That file isn't a valid zip.", "error")
        return system_redirect()
    if _backup_mod.META_NAME not in names:
        flash(
            f"That zip doesn't look like a Tesserae export (missing {_backup_mod.META_NAME}).",
            "error",
        )
        return system_redirect()
    for n in names:
        parts = PurePosixPath(n).parts
        if not parts or any(p in ("..", "") for p in parts) or parts[0].startswith("/"):
            flash(f"Refusing import: zip member path looks unsafe ({n!r}).", "error")
            return system_redirect()

    # Stage the upload into the backups dir under a synthetic id so the
    # existing restore() pipeline can pick it up, keeps the restore
    # path consistent with the in-place restore flow.
    push_mgr = push_manager()
    if not push_mgr._lock.acquire(blocking=True, timeout=10):
        flash("Another push is in flight, try again in a moment.", "error")
        return system_redirect()
    ts = time.strftime("%Y%m%d-%H%M%S")
    backups_dir = data_root() / _backup_mod.BACKUPS_SUBDIR
    backups_dir.mkdir(parents=True, exist_ok=True)
    # By default this server keeps its own password, login settings and
    # identity (#349); the opt-in is for moving an install to a new host.
    try:
        # A snapshot of what's about to be replaced, in the Backups list
        # so a wrong import is one Restore away. Taken before the upload
        # is staged so it doesn't end up inside it.
        try:
            pre = _backup_mod.create(
                data_root(), label=_backup_mod.LABEL_PRE_IMPORT, note=filename[:200]
            )
        except OSError as err:
            flash(f"Import failed: couldn't take a pre-import backup ({err}).", "error")
            return system_redirect()
        staged = backups_dir / f"{ts}-import.zip"
        staged.write_bytes(raw)
        try:
            result = _backup_mod.restore(data_root(), staged.stem, keep_identity=not take_identity)
        except (FileNotFoundError, ValueError, OSError) as err:
            flash(f"Import failed: {err}", "error")
            staged.unlink(missing_ok=True)
            return system_redirect()
    finally:
        push_mgr._lock.release()
    # restore() leaves the staged file in place (it's preserved as part
    # of the backups dir during the rebuild). Drop it now so it doesn't
    # show up in the Backups list as a confusing one-time entry.
    staged.unlink(missing_ok=True)
    flash(f"Took a backup of the previous data first: {pre.id}.", "ok")
    if result.unreadable_secrets:
        count = len(result.unreadable_secrets)
        flash(
            f"{count} imported secret{'s' if count != 1 else ''} couldn't be re-encrypted "
            "for this server and will need re-entering "
            f"({', '.join(result.unreadable_secrets[:5])}"
            f"{', …' if count > 5 else ''}). The export most likely came from a server "
            "with a different TESSERAE_SECRET_KEY.",
            "error",
        )
    if current_app.debug:
        flash(
            "Data imported. Stop and restart the --dev server (Ctrl-C, then "
            "``.venv/bin/python -m app.main --dev``) to load the new state.",
            "ok",
        )
    else:
        flash("Data imported. Restarting…", "ok")
        updater().restart(delay_s=1.5)
    return system_redirect()


# -- webhook ------------------------------------------------------------


@bp.post("/settings/system/webhook/regenerate")
def system_webhook_regenerate() -> Response:
    """Mint a fresh random webhook token and persist it. Stashed in the
    session as ``_webhook_token_reveal`` so the Settings GET that follows
    the redirect can pop it into a one-shot modal with a copy button.
    After that render it's gone, the disk value is masked like any
    other ``_secret`` field."""
    from app.webhook_routes import generate_token

    token = generate_token()
    settings_store().patch_section("app", {"webhook_token_secret": token})
    session["_webhook_token_reveal"] = token
    return system_redirect()


@bp.post("/settings/system/webhook/set")
def system_webhook_set() -> Response:
    """Set or clear the webhook bearer token by hand. ``clear=1`` wipes
    the on-disk value (webhooks return 503 until re-set). Otherwise the
    pasted ``webhook_token`` value replaces whatever was there. Used
    when an automation tool already has a specific secret and the user
    wants Tesserae to match it instead of issuing a fresh one."""
    if request.form.get("clear"):
        settings_store().patch_section("app", {"webhook_token_secret": ""})
        flash("Webhook token cleared. POST /api/v1/push will return 503.", "ok")
        return system_redirect()
    token = (request.form.get("webhook_token") or "").strip()
    if not token:
        flash("Paste a token first, or use Clear to disable webhooks.", "error")
        return system_redirect()
    settings_store().patch_section("app", {"webhook_token_secret": token})
    flash("Webhook token saved.", "ok")
    return system_redirect()


# -- features -----------------------------------------------------------


@bp.post("/settings/system/experiments/toggle")
def system_experiments_toggle() -> Response:
    """Flip one feature switch from the Settings → System → Features card.
    Only names in the catalog are accepted; an env-var-forced switch is
    refused (the UI disables those rows, this is the backstop). The URL and
    the ``experiments`` settings section keep their original names so saved
    choices carry over."""
    from app import experiments as _experiments

    name = (request.form.get("name") or "").strip()
    if not any(entry["name"] == name for entry in _experiments.CATALOG):
        flash(f"Unknown feature: {name}", "error")
        return system_redirect()
    if _experiments.env_override(name) is not None:
        flash(
            f"'{name}' is forced by TESSERAE_EXPERIMENT_{name.upper()}; "
            "unset the env var to control it here.",
            "error",
        )
        return system_redirect()
    enable = request.form.get("enable") == "1"
    settings_store().patch_section("experiments", {name: enable})
    label = next(e["label"] for e in _experiments.CATALOG if e["name"] == name)
    flash(f"{label} {'switched on' if enable else 'switched off'}.", "ok")
    return system_redirect()


# -- MCP ----------------------------------------------------------------


def _agent_redirect() -> Response:
    """Back to where the form was: the Agent page, or the setup wizard's last
    step, which shows the same connect steps. The switch and the token moved
    out of this Settings page; their routes kept their addresses. Relative
    paths only, as the other ``next`` fields here."""
    nxt = str(request.form.get("next") or "")
    if local_return_path(nxt):
        return redirect(request.script_root + nxt)
    return redirect(url_for("agent_page.index"))


@bp.post("/settings/system/mcp/toggle")
def system_mcp_toggle() -> Response:
    """Enable or disable the ``mcp`` feature (the agent-facing canvas API).
    On by default; while off, ``/api/mcp/*`` 404s entirely."""
    # ``== "1"`` not ``bool(...)``: the disable button posts enable="0", and
    # bool("0") is True, which used to re-enable instead of disabling.
    enable = request.form.get("enable") == "1"
    settings_store().patch_section("experiments", {"mcp": enable})
    flash("Agent access is on." if enable else "Agent access is off.", "ok")
    return _agent_redirect()


def _reveal(token_id: str, *, again: bool) -> None:
    """Leave a token for the Agent page that follows the redirect to write
    into its snippets, once. The session holds the token's id and never its
    value: the session is a cookie, signed but readable."""
    session["_mcp_token_reveal"] = token_id
    if again:
        session["_mcp_token_again"] = True
    else:
        session.pop("_mcp_token_again", None)


def _asked_token() -> tuple[Token | None, bool]:
    """The token a form means: the one it names, or the only one there is.

    Returns the token (None when there is none to act on) and whether the
    form had to name one and did not, which the caller says so about. A form
    from before tokens had names carries no ``token`` field, and still means
    the only token."""
    from app import mcp_tokens

    store = settings_store()
    asked = str(request.form.get("token") or "").strip()
    if asked:
        return mcp_tokens.get_token(store, asked), False
    tokens = mcp_tokens.list_tokens(store)
    if len(tokens) == 1:
        return tokens[0], False
    return None, len(tokens) > 1


@bp.post("/settings/system/mcp/add")
def system_mcp_add() -> Response:
    """Make one more token, named for the computer it is for, and stash its
    id in the session so the Agent page that follows writes it into its
    snippets, once. The tokens that exist are not touched."""
    from app import mcp_tokens

    try:
        made = mcp_tokens.add_token(settings_store(), request.form.get("name"))
    except mcp_tokens.TooManyTokensError:
        flash(f"There are {mcp_tokens.TOKENS_MAX} tokens already. Revoke one first.", "error")
        return _agent_redirect()
    _reveal(made.id, again=False)
    return _agent_redirect()


@bp.post("/settings/system/mcp/regenerate")
def system_mcp_regenerate() -> Response:
    """Make the first token, or give one that exists a new value: the one
    named in the form, or the only one. With several and none named, nothing
    changes. The new value is shown once on the Agent page that follows."""
    from app import mcp_tokens

    store = settings_store()
    if not mcp_tokens.list_tokens(store):
        made = mcp_tokens.add_token(store, request.form.get("name"))
        _reveal(made.id, again=False)
        return _agent_redirect()
    token, unnamed = _asked_token()
    replaced = mcp_tokens.replace_token(store, token.id) if token else None
    if replaced is not None:
        _reveal(replaced.id, again=False)
    elif unnamed:
        flash("There are several tokens. Choose which one to replace under Access.", "error")
    return _agent_redirect()


@bp.post("/settings/system/mcp/show")
def system_mcp_show() -> Response:
    """Leave a token that exists (the one named in the form, or the only one)
    for the Agent page that follows the redirect to write into its snippets
    for that one load. Setting up a second computer no longer means making a
    new token and breaking the first. Whoever can post here can already make
    a new token and read that one."""
    token, unnamed = _asked_token()
    if token is not None:
        _reveal(token.id, again=True)
    elif unnamed:
        flash("There are several tokens. Choose which one to show.", "error")
    return _agent_redirect()


@bp.post("/settings/system/mcp/rename")
def system_mcp_rename() -> Response:
    """Give a token another name. Its value does not change."""
    from app import mcp_tokens

    token_id = str(request.form.get("token") or "").strip()
    renamed = mcp_tokens.rename_token(settings_store(), token_id, request.form.get("name"))
    if renamed is None:
        flash("That token was not renamed: it needs a name.", "error")
    else:
        flash(f"Token renamed to {renamed.name}.", "ok")
    return _agent_redirect()


@bp.post("/settings/system/mcp/revoke")
def system_mcp_revoke() -> Response:
    """Remove one token. The agent that used it can no longer connect; the
    other tokens keep working."""
    from app import mcp_tokens

    token_id = str(request.form.get("token") or "").strip()
    gone = mcp_tokens.revoke_token(settings_store(), token_id)
    if gone is not None:
        flash(
            f"The token {gone.name} is revoked. The agent that used it can no longer connect.", "ok"
        )
    return _agent_redirect()


@bp.post("/settings/system/mcp/clear")
def system_mcp_clear() -> Response:
    """Revoke every MCP token. Remote agents can no longer authenticate;
    loopback callers still work while the feature is on."""
    from app import mcp_tokens

    count = mcp_tokens.revoke_all(settings_store())
    if count > 1:
        flash("Every token is revoked. Agents on other computers can no longer connect.", "ok")
    else:
        flash("Token cleared. Agents on other computers can no longer connect.", "ok")
    return _agent_redirect()


# -- install identifier ------------------------------------------------


@bp.post("/settings/system/install-id/regenerate", endpoint="settings_install_id_regenerate")
def system_install_id_regenerate() -> Response:
    """Rotate the install identifier (v0.70.0).

    The install id is a random UUID stored at ``data/core/install_id.json``,
    passed to widgets that declare ``needs_install_id`` (shared-world
    features) or ``needs_scoped_id`` (privacy-scoped derivation). Rotating
    it makes any per-install state on the widget side (a pet's history,
    a traveler's home waypoint) effectively reset from the outside
    world's point of view. The value on disk is replaced with a fresh
    UUID and the running app picks it up on the next widget render.
    """
    from flask import current_app as _current_app

    new_id = install_id_module.regenerate(data_root())
    _current_app.config["INSTALL_ID"] = new_id
    flash("Install identifier regenerated. Widgets that used it will see a new install.", "ok")
    return system_redirect()


@bp.post("/settings/system/online-features/toggle", endpoint="settings_online_features_toggle")
def system_online_features_toggle() -> Response:
    """Flip the master ``settings.app.online_features`` switch.

    Off by default. It governs every outbound api.tesserae.ink call: the app +
    device-firmware update checks and the anonymous marketplace install count.
    Turning it off means the app never contacts api.tesserae.ink, and the
    update indicators + install counts are hidden. The Devices card, the
    tesserae_status widget, and the widget Browse page pick up the new value on
    the next render. Checkbox absent from the form body means unchecked.
    """
    enabled = request.form.get("online_features") in ("1", "true", "on")
    store = settings_store()
    prompt = request.form.get("from_prompt") == "1"
    if prompt and not can_offer_online_features(store.get_section("app")):
        # An old browser tab must not undo an answer saved in another one.
        return system_redirect()
    store.patch_section(
        "app",
        {
            "online_features": enabled,
            "online_features_prompt_dismissed": prompt and not enabled,
        },
    )
    if enabled:
        from app import heartbeat as _heartbeat

        _heartbeat.kick(current_app)
    else:
        from app import heartbeat as _heartbeat

        _heartbeat.clear_activity(current_app)
    flash(
        (
            "Online features enabled. Update checks and anonymous install counts are active."
            if enabled
            else "Online features disabled. Tesserae will not contact api.tesserae.ink."
        ),
        "ok",
    )
    # The header prompt posts here from any page; go back there rather than
    # dropping the operator into Settings. Relative paths only.
    nxt = str(request.form.get("next") or "")
    if local_return_path(nxt):
        return redirect(nxt)
    return system_redirect()


@bp.post("/settings/widgets/update-badge/toggle", endpoint="settings_widget_update_badge_toggle")
def widget_update_badge_toggle() -> Response:
    """Flip ``settings.app.widget_update_badge``: whether the sidebar's
    Widgets entry carries a count of installed catalog widgets with a newer
    release. On by default. Off hides the count only; the Browse page still
    marks each row and offers Update all. Checkbox absent means unchecked."""
    enabled = request.form.get("widget_update_badge") in ("1", "true", "on")
    settings_store().patch_section("app", {"widget_update_badge": enabled})
    flash(
        (
            "The sidebar shows how many widgets have updates."
            if enabled
            else "The sidebar no longer counts widget updates. Browse catalog still lists them."
        ),
        "ok",
    )
    return redirect(url_for("auth.settings_area", area="plugins"))


@bp.post("/settings/ui-design", endpoint="settings_ui_design")
def system_ui_design() -> Response:
    """Switch the admin between Paper, the default design, and the classic
    one (``settings.app.ui_design``). Posted from the switch in the
    header / sidebar on every page, so it returns to that page. The value is
    install-wide; with online features on, the daily heartbeat reports which
    design the install runs (``ui``) so adoption can be counted."""
    choice = request.form.get("ui_design")
    choice = choice if choice in ("classic", "paper") else "classic"
    settings_store().patch_section("app", {"ui_design": choice})
    flash(
        "Switched to Paper. Use the Paper design switch to go back."
        if choice == "paper"
        else "Back to the classic design.",
        "ok",
    )
    nxt = str(request.form.get("next") or "")
    if choice == "classic" and nxt.partition("?")[0] == "/pages/library/":
        return redirect(url_for("pages.index"))
    if choice == "paper" and nxt == "/pages":
        return redirect(url_for("pages.library"))
    if local_return_path(nxt):
        return redirect(request.script_root + nxt)
    return system_redirect()
