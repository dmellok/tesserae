"""Native screens: change one page or one node of a saved scene.

A large scene (a free-drawn panel runs past 150 KB) is costly to send whole for
every small change, and an agent that rewrites it whole can drop a key it never
meant to touch. A patch names what to change: a page (by its index, id or
title) or a node (by its "id"), and either a replacement for it or keys to merge
into it. Everything else in the document is left exactly as it was.
"""

from __future__ import annotations

import copy
from typing import Any


class PatchError(Exception):
    """Why a patch cannot be applied; `status` is the HTTP status to answer with."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _page_label(i: int, page: Any) -> str:
    if not isinstance(page, dict):
        return f"page[{i}]"
    return f'page[{i}] "{page.get("title") or page.get("id") or ""}"'


def find_page(scene: dict[str, Any], page: Any) -> int:
    """The index of the page `page` names: its index (a number, or a string of
    figures), its "id", or its "title"."""
    pages = scene.get("pages")
    if not isinstance(pages, list) or not pages:
        raise PatchError(422, "the scene has no pages")
    listed = ", ".join(_page_label(i, p) for i, p in enumerate(pages))
    if isinstance(page, bool):
        raise PatchError(422, f'"page" is an index, an id or a title, not {page!r}')
    if isinstance(page, int) or (isinstance(page, str) and page.isdigit()):
        index = int(page)
        if not 0 <= index < len(pages):
            raise PatchError(404, f"no page {index}: the scene has {listed}")
        return index
    if not isinstance(page, str) or not page:
        raise PatchError(422, f'"page" is an index, an id or a title, not {page!r}')
    by_id = [i for i, p in enumerate(pages) if isinstance(p, dict) and p.get("id") == page]
    if by_id:
        return by_id[0]
    by_title = [i for i, p in enumerate(pages) if isinstance(p, dict) and p.get("title") == page]
    if len(by_title) == 1:
        return by_title[0]
    if by_title:
        raise PatchError(
            409, f'{len(by_title)} pages have the title "{page}": name one by its index or id'
        )
    raise PatchError(404, f'no page "{page}": the scene has {listed}')


def _walk(
    node: Any, path: str, holder: Any, slot: Any, found: list[tuple[str, Any, Any]], node_id: str
) -> None:
    if not isinstance(node, dict):
        return
    if node.get("id") == node_id:
        found.append((path, holder, slot))
    children = node.get("children")
    if isinstance(children, list):
        for i, child in enumerate(children):
            kind = child.get("type") if isinstance(child, dict) else None
            _walk(child, f"{path} > {kind or 'node'}[{i}]", children, i, found, node_id)
    for inner in ("item", "empty"):
        if isinstance(node.get(inner), dict):
            _walk(node[inner], f"{path} > {inner}", node, inner, found, node_id)


def find_nodes(
    scene: dict[str, Any], node_id: str, page_index: int | None = None
) -> list[tuple[str, Any, Any]]:
    """Every node whose "id" is `node_id`, on one page or on all of them and
    in the alerts: (its path, the list or object holding it, its index or key
    there)."""
    found: list[tuple[str, Any, Any]] = []
    listed = scene.get("pages")
    pages: list[Any] = listed if isinstance(listed, list) else []
    for i, page in enumerate(pages):
        if page_index is not None and i != page_index:
            continue
        if isinstance(page, dict) and isinstance(page.get("root"), dict):
            root = page["root"]
            _walk(
                root,
                f"{_page_label(i, page)} > {root.get('type') or 'root'}",
                page,
                "root",
                found,
                node_id,
            )
    if page_index is None:
        alerts = scene.get("alerts")
        for i, alert in enumerate(alerts if isinstance(alerts, list) else []):
            if isinstance(alert, dict) and isinstance(alert.get("node"), dict):
                _walk(alert["node"], f"alerts[{i}] > node", alert, "node", found, node_id)
    return found


def _merged(target: dict[str, Any], merge: dict[str, Any]) -> dict[str, Any]:
    """`target` with the keys of `merge` set over it; a key given as null is
    taken out. One level deep: an object given replaces the one there."""
    out = dict(target)
    for key, value in merge.items():
        if value is None:
            out.pop(key, None)
        else:
            out[key] = value
    return out


def apply(
    scene: dict[str, Any],
    *,
    page: Any = None,
    node_id: Any = None,
    replace: Any = None,
    merge: Any = None,
) -> tuple[dict[str, Any], str]:
    """A copy of `scene` with one page or one node replaced or merged into,
    and the path of what changed. Raises PatchError saying what is wrong."""
    if (replace is None) == (merge is None):
        raise PatchError(
            422, 'give exactly one of "replace" (the whole new thing) or "merge" (keys to set)'
        )
    change = replace if replace is not None else merge
    if not isinstance(change, dict):
        raise PatchError(422, f'"{"replace" if replace is not None else "merge"}" is a JSON object')
    if node_id is None and page is None:
        raise PatchError(
            422, 'name what to change: "page" (an index, id or title), "node_id", or both'
        )
    doc = copy.deepcopy(scene)
    index = find_page(doc, page) if page is not None else None
    if node_id is None:
        assert index is not None
        pages = doc["pages"]
        before = pages[index] if isinstance(pages[index], dict) else {}
        pages[index] = change if replace is not None else _merged(before, change)
        if not isinstance(pages[index].get("root"), dict):
            raise PatchError(422, f'{_page_label(index, before)} would have no "root" node')
        return doc, _page_label(index, pages[index])
    if not isinstance(node_id, str) or not node_id:
        raise PatchError(422, '"node_id" is the "id" a node carries, a string')
    found = find_nodes(doc, node_id, index)
    where = f" on {_page_label(index, doc['pages'][index])}" if index is not None else ""
    if not found:
        raise PatchError(
            404,
            f'no node has "id": "{node_id}"{where}. Give the node an "id" first '
            "(set_native_scene), or patch its whole page",
        )
    if len(found) > 1:
        paths = "; ".join(path for path, _, _ in found[:6])
        pages = {path.split(" > ", 1)[0] for path, _, _ in found}
        fix = (
            'give "page" to pick one, or make the ids unique'
            if len(pages) > 1 and index is None
            else "make the ids unique"
        )
        raise PatchError(409, f'"id": "{node_id}" is on {len(found)} nodes ({paths}): {fix}')
    path, holder, slot = found[0]
    before = holder[slot]
    after = change if replace is not None else _merged(before, change)
    if "type" not in after:
        raise PatchError(422, f'{path}: the node would have no "type"')
    holder[slot] = after
    return doc, path
