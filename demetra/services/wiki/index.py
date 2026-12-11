import asyncio
import fcntl
import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import aiofiles

import demetra.services.wiki as service


# Serializes index read-modify-write sequences within the process. Cross-process
# writers (RQ workers) are additionally serialized by an flock on a stable
# ``INDEX.md.lock`` file held for the whole read-modify-write.
_INDEX_LOCK = asyncio.Lock()


def _acquire_flock(lock_path: Path) -> int:
    """Open a lock file and take an exclusive flock on it.

    Args:
        lock_path: The stable lock file path (never replaced).

    Returns:
        int: The file descriptor to release with :func:`_release_flock`.
    """
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def _release_flock(fd: int) -> None:
    """Release an exclusive flock and close the lock file descriptor.

    Args:
        fd: The file descriptor from :func:`_acquire_flock`.
    """
    fcntl.flock(fd, fcntl.LOCK_UN)
    os.close(fd)


@asynccontextmanager
async def _index_lock(target: Path) -> AsyncGenerator[None]:
    """Serialize a full index read-modify-write across processes and tasks.

    ``_INDEX_LOCK`` only guards coroutines in this process; RQ workers run in
    separate processes, so an exclusive flock on a stable ``INDEX.md.lock``
    file is acquired too. Holding the flock for the whole read-modify-write
    (rather than just the final write) prevents a lost update where two
    workers read the same INDEX, each append an entry, and the second write
    clobbers the first.

    Args:
        target: The index file being read and written; its lock file is derived
            as ``target`` + ``.lock``.

    Yields:
        None: Once the caller holds both the in-process lock and the flock.
    """
    lock_path = target.with_suffix(f"{target.suffix}.lock")
    async with _INDEX_LOCK:
        fd = await asyncio.to_thread(_acquire_flock, lock_path)
        try:
            yield
        finally:
            await asyncio.to_thread(_release_flock, fd)


async def _write_index_unlocked(contents: str, target: Path) -> None:
    """Write the wiki INDEX file while the caller already holds ``_index_lock``.

    The tmp+replace write keeps readers seeing either the old or the new
    complete index, never a partial file.

    Args:
        contents: The new INDEX contents.
        target: The index file to write.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(f"{target.suffix}.tmp")
    async with aiofiles.open(tmp, "w", encoding="utf-8") as handle:
        await handle.write(contents)
    os.replace(tmp, target)


def index_entry(meta: dict, filename: str) -> str:
    """Build the INDEX ``## Pages`` line for a page.

    Args:
        meta: The page frontmatter mapping.
        filename: The page file name.

    Returns:
        str: A bullet line like ``- [Title](pages/file.md) — summary (date)``.
    """
    summary = meta.get("description") or f"Implementation of {meta['title']}"
    return f"- [{meta['title']}](pages/{filename}) — {summary} ({service.okf_page_date(meta=meta)})"


async def read_index(index_path: Path | None = None) -> str:
    """Read the wiki INDEX file.

    Args:
        index_path: Optional index file to read; defaults to the service
            ``INDEX_PATH``.

    Returns:
        str: The current ``wiki/INDEX.md`` contents, or an empty string.
    """
    target = index_path if index_path is not None else service.INDEX_PATH
    if not target.is_file():
        return ""
    async with aiofiles.open(target, encoding="utf-8") as handle:
        return await handle.read()


async def write_index(contents: str, index_path: Path | None = None) -> None:
    """Atomically write the wiki INDEX file, serialized against concurrent writers.

    Args:
        contents: The new ``wiki/INDEX.md`` contents.
        index_path: Optional index file to write; defaults to the service
            ``INDEX_PATH``.
    """
    target = index_path if index_path is not None else service.INDEX_PATH
    async with _index_lock(target):
        await _write_index_unlocked(contents=contents, target=target)


def insert_pages_entry(contents: str, entry: str) -> str:
    """Insert a new entry at the top of the ``## Pages`` section.

    The ``## Pages`` section is newest-first; the new page is inserted
    immediately after the section header. Idempotent by page link target: a line
    already linking ``pages/{filename}`` is replaced with the new entry.

    Args:
        contents: The current INDEX contents.
        entry: The new bullet line.

    Returns:
        str: The updated INDEX contents.
    """
    page_match = service.PAGE_LINK_RE.search(entry)
    page_link = f"](pages/{page_match.group(1)})" if page_match else entry
    lines = contents.splitlines()
    in_pages = False
    insert_at = None
    modified = False
    for index, line in enumerate(lines):
        if line.strip() == "## Pages":
            in_pages = True
            insert_at = index + 1
            continue
        if not in_pages:
            continue
        if line.strip().startswith("## "):
            if insert_at is not None:
                lines.insert(insert_at, entry)
                modified = True
            break
        if page_link in line:
            if line != entry:
                lines[index] = entry
                modified = True
            break
        if line.lstrip().startswith("- ["):
            lines.insert(index, entry)
            modified = True
            break
        if insert_at is not None:
            insert_at = index + 1
    else:
        if in_pages and insert_at is not None:
            lines.insert(insert_at, entry)
            modified = True
        else:
            lines.extend(["", "## Pages", "", entry])
            modified = True
    return "\n".join(lines) if modified else contents


async def prune_index_pages(deleted_names: list[str]) -> None:
    """Remove ``## Pages`` bullets that link to the given page files.

    Args:
        deleted_names: The page file names that were removed.
    """
    async with _index_lock(service.INDEX_PATH):
        contents = await service.read_index()
        if not contents:
            return
        lines = contents.splitlines()
        in_pages = False
        pruned = False
        kept: list[str] = []
        for line in lines:
            if line.strip() == "## Pages":
                in_pages = True
                kept.append(line)
                continue
            if in_pages and line.strip().startswith("## "):
                in_pages = False
                kept.append(line)
                continue
            if in_pages and any(f"](pages/{name})" in line for name in deleted_names):
                pruned = True
                continue
            kept.append(line)
        if pruned:
            await _write_index_unlocked(contents="\n".join(kept), target=service.INDEX_PATH)


def find_topic_cluster(contents: str, meta: dict) -> str:
    """Return the header of the most relevant ``## By topic`` cluster.

    Scores each cluster header against the page's services and tags first, so a
    page lands under the topic whose name it matches instead of being pulled
    into a cluster whose accumulated bullet text repeats a generic housekeeping
    tag such as ``wiki``. When no header matches, falls back to scoring the
    accumulated bullet text, then to the first cluster.

    Args:
        contents: The current INDEX contents.
        meta: The page frontmatter mapping.

    Returns:
        str: The cluster header (without its page count suffix if present).
    """
    terms = [str(term).casefold() for term in (meta.get("services") or []) + (meta.get("tags") or [])]
    headers = [line.strip() for line in contents.splitlines() if line.strip().startswith("### ")]
    best_header = None
    best_score = -1
    for header in headers:
        score = sum(header.casefold().count(term) for term in terms)
        if score > best_score:
            best_score = score
            best_header = header
    if best_header is not None and best_score > 0:
        return best_header
    scores: dict[str, int] = {}
    current_header = None
    for line in contents.splitlines():
        stripped = line.strip()
        if stripped.startswith("### "):
            current_header = stripped
        elif stripped.startswith("- [") and current_header:
            score = sum(stripped.casefold().count(term) for term in terms)
            scores[current_header] = scores.get(current_header, 0) + score
    best_score = -1
    for header, score in scores.items():
        if score > best_score:
            best_score = score
            best_header = header
    if best_score > 0 and best_header:
        return best_header
    if headers:
        return headers[0]
    return "### Workflow orchestration & agents"


def insert_cluster_entry(contents: str, cluster_header: str, entry: str) -> str:
    """Append a page bullet under a ``## By topic`` cluster.

    Idempotent by page link target: a line already linking the same page file
    is left untouched. Headers are matched on their stripped form, the blank
    separator before the next cluster is preserved, and appending at the end
    keeps a trailing blank line.

    Args:
        contents: The current INDEX contents.
        cluster_header: The target cluster header line.
        entry: The bullet line to append.

    Returns:
        str: The updated INDEX contents.
    """
    page_match = service.PAGE_LINK_RE.search(entry)
    page_link = f"](pages/{page_match.group(1)})" if page_match else entry
    target = cluster_header.strip().split(" (", 1)[0]
    lines = contents.splitlines()
    in_cluster = False
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("### ") and stripped.split(" (", 1)[0] == target:
            in_cluster = True
            continue
        if not in_cluster:
            continue
        if page_link in line:
            break
        if stripped.startswith("### "):
            if lines[index - 1].strip() == "":
                lines.insert(index - 1, entry)
            else:
                lines.insert(index, entry)
            break
        if index == len(lines) - 1:
            lines.append(entry)
            lines.append("")
            break
    else:
        if in_cluster:
            lines.append(entry)
            lines.append("")
            return "\n".join(lines)
        return contents
    return "\n".join(lines)


async def patch_index(meta: dict, filename: str, index_path: Path | None = None) -> None:
    """Update ``INDEX.md`` with a new page entry.

    Inserts the entry into ``## Pages`` (newest-first) and appends a bullet
    under the best-matching ``## By topic`` cluster. When the index has no
    ``## By topic`` section yet, it is regenerated from the page catalog first
    so the cluster insert has a target. The whole read-modify-write runs under
    ``_index_lock`` so concurrent workers cannot clobber each other's entries.

    Args:
        meta: The page frontmatter mapping.
        filename: The page file name.
        index_path: Optional index file to patch; defaults to the service
            ``INDEX_PATH``.
    """
    target = index_path if index_path is not None else service.INDEX_PATH
    async with _index_lock(target):
        contents = await service.read_index(index_path=target)
        pages_entry = service.index_entry(meta=meta, filename=filename)
        updated = service.insert_pages_entry(contents=contents, entry=pages_entry)
        if "## By topic" not in updated:
            await _write_index_unlocked(contents=updated, target=target)
            await _regenerate_by_topic_unlocked(index_path=target, pages_root=target.parent / "pages")
            updated = await service.read_index(index_path=target)
        cluster = service.find_topic_cluster(contents=updated, meta=meta)
        cluster_entry = f"- [{meta['title']}](pages/{filename}) — {service.okf_page_date(meta=meta)}"
        updated = service.insert_cluster_entry(contents=updated, cluster_header=cluster, entry=cluster_entry)
        await _write_index_unlocked(contents=updated, target=target)


def cluster_for(meta: dict) -> str:
    """Assign a page to a ``## By topic`` cluster by keyword scoring.

    Args:
        meta: The page frontmatter mapping.

    Returns:
        str: The best-matching cluster title, or ``"Other"`` when none matches.
    """
    haystack = (
        f"{meta.get('title') or ''} "
        f"{' '.join(str(item) for item in (meta.get('services') or []))} "
        f"{' '.join(str(item) for item in (meta.get('tags') or []))}"
    ).casefold()
    best = ("Other", 0)
    for cluster, keywords in service.TOPIC_KEYWORDS.items():
        score = sum(haystack.count(keyword) for keyword in keywords)
        if score > best[1]:
            best = (cluster, score)
    return best[0]


async def regenerate_by_topic(index_path: Path | None = None, pages_root: Path | None = None) -> int:
    """Rebuild the ``## By topic`` section of INDEX.md from page frontmatter.

    The read-modify-write runs under ``_index_lock`` so concurrent workers
    cannot clobber each other's rebuild.

    Args:
        index_path: Optional index file to update; defaults to the service
            ``INDEX_PATH``.
        pages_root: Optional pages directory to scan; defaults to the service
            ``PAGES_ROOT``. Pass the directory matching ``index_path`` when
            rebuilding a custom wiki index so it scans its own page catalog.

    Returns:
        int: The number of topic clusters written.
    """
    target = index_path if index_path is not None else service.INDEX_PATH
    async with _index_lock(target):
        return await _regenerate_by_topic_unlocked(index_path=index_path, pages_root=pages_root)


async def _regenerate_by_topic_unlocked(index_path: Path | None, pages_root: Path | None) -> int:
    """Rebuild the ``## By topic`` section while the caller holds ``_index_lock``.

    Args:
        index_path: The index file to update.
        pages_root: The pages directory to scan.

    Returns:
        int: The number of topic clusters written.
    """
    pages_target = pages_root if pages_root is not None else service.PAGES_ROOT
    if not pages_target.is_dir():
        return 0
    clusters: dict[str, list[dict]] = {}
    for path in sorted(pages_target.glob("*.md")):
        page = service.parse_page_file(path=path)
        if page is None:
            continue
        cluster = service.cluster_for(meta=page["meta"])
        clusters.setdefault(cluster, []).append(page)

    lines = [
        "## By topic",
        "",
        "_Topic clusters maintained by the Consistency Agent; topics with the most pages first._",
        "",
    ]
    for cluster, pages in sorted(clusters.items(), key=lambda item: -len(item[1])):
        lines.append(f"### {cluster} ({len(pages)} page{'s' if len(pages) != 1 else ''})")
        lines.append("")
        for page in sorted(pages, key=lambda item: item["name"], reverse=True):
            title = str(page["meta"].get("title") or page["name"])
            lines.append(
                f"- [{title}](pages/{page['name']}) — "
                f"{service.okf_page_date(meta=page['meta'], path=pages_target / page['name'])}"
            )
        lines.append("")

    contents = await service.read_index(index_path=index_path)
    marker = "## By topic"
    if marker in contents:
        head, _, tail = contents.partition(marker)
        tail_lines = tail.splitlines()
        next_index = next(
            (index for index, line in enumerate(tail_lines[1:], start=1) if line.startswith("## ")),
            None,
        )
        if next_index is None:
            updated = f"{head.rstrip()}\n\n" + "\n".join(lines).rstrip() + "\n"
        else:
            trailing = "\n".join(tail_lines[next_index:])
            updated = f"{head.rstrip()}\n\n" + "\n".join(lines).rstrip() + "\n\n" + trailing.rstrip() + "\n"
    else:
        updated = f"{contents.rstrip()}\n\n" + "\n".join(lines).rstrip() + "\n"
    target = index_path if index_path is not None else service.INDEX_PATH
    await _write_index_unlocked(contents=updated, target=target)
    return len(clusters)
