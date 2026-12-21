# SPDX-License-Identifier: AGPL-3.0-or-later
"""The REST routes of the store (design doc 0001, section 4).

``Handler`` is a stdlib ``BaseHTTPRequestHandler``. It runs the request checks
of section 4.1 (``Host``, token, ``Content-Type``, ``Content-Length``, size
caps) and then one route. The answer shapes are built by plain functions, so
tests can check them without a socket. The handler reaches the store through
``self.server.store`` (see ``noblivion.store.Store``).
"""

from __future__ import annotations

import hmac
import json
import logging
import re
import sqlite3
from collections.abc import Mapping, Sequence
from http.server import BaseHTTPRequestHandler
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, unquote, urlsplit

from noblivion import db, injection, mined_fields, ranking, redaction, trust
from noblivion.launcher import NONCE_RE
from noblivion.ranking import MODE_KEYWORD

if TYPE_CHECKING:
    from noblivion.ranking import Hit, PoolRow, RankResult
    from noblivion.store import Store

log = logging.getLogger("noblivion.store")

MAX_BODY_BYTES = 262144  # section 4.1
MAX_QUERY_BYTES = 8192
MAX_Q_CHARS = 2000
ANSWER_CAP_BYTES = 512 * 1024  # section 4.2: every answer stays below 512 KB
SOCKET_TIMEOUT_S = 10.0

NO_MEMORIES = "No memories available."
INTERNAL_REASON = "index or fetch failed; see the store log"  # section 4: fixed text
NOT_FOUND_REASON = "no memory with that id in this namespace"
BAD_ID_REASON = "id is not a number"
BAD_CHUNK_REASON = "chunk is not a number"
NO_CHUNK_REASON = "no chunk with that number in this memory"
# A memory text up to this size is fetched whole, as before the chunks (NOBLIVION-103).
# A longer text comes back as its summary chunk and the list of its sections.
FETCH_WHOLE_CHARS = 6000
MAX_SECTION_LINES = 60
# A search entry of a file longer than this shows the file header and the best
# chunk, not the whole file.
LARGE_ENTRY_CHARS = 6000
ENTRY_SEPARATOR = "\n---\n"
TITLE_CHARS = 120
SUMMARY_CHARS = 180
# A title or summary line longer than its limit and this is redacted by a
# start of it (``_clean``).
LINE_CONTEXT_CHARS = 4096
_LINE_MARKERS = (
    redaction.REDACTION_TOKEN,
    redaction.FIELD_TOKEN,
    redaction.EMAIL_TOKEN,
    injection.INJECTION_TOKEN,
)
TRUST_PRIOR_MD = trust.TRUST_PRIOR_MD

SEARCH_PATH = "/api/memories/search"
INDEX_PATH = "/api/memories/index"
FETCH_PREFIX = "/api/memories/fetch/"
FEEDBACK_PATH = "/api/memory/feedback/batch"
TRUST_REPORT_PATH = "/api/memory/trust/report"
HEALTH_PATHS = ("/health", "/api/health")
GET_ROUTES = (SEARCH_PATH, INDEX_PATH, TRUST_REPORT_PATH)

_SOURCE_RE = re.compile(r"^\[claude_code_md: ([^\]\n]+)\]$")
_MARKER_RE = re.compile(r"^\[(?:claude_code_md|transcript_mined): [^\]\n]*\]$")
_MARKER_LINE_RE = re.compile(r"^\[claude_code_md: [^\]\n]+\][ \t]*$", re.M)
_ID_RE = re.compile(r"[0-9]+")
MAX_ROW_ID = 2**63 - 1


class RequestError(Exception):
    """A request refused as a whole: ``{"detail": <text>}`` with ``status``."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


# -- small parsers ----------------------------------------------------------------


def first(params: Mapping[str, list[str]], key: str, default: str = "") -> str:
    values = params.get(key)
    return values[0] if values else default


def clamp_int(raw: str, default: int, low: int, high: int) -> int:
    """An int query value clamped to ``low..high``; a non-number reads as ``default``."""
    try:
        number = int(raw.strip())
    except (ValueError, AttributeError):
        return default
    return max(low, min(high, number))


def namespace_of(params: Mapping[str, list[str]], default: str) -> str:
    """The ``project`` the client sent, else the configured namespace (section 4.1)."""
    return first(params, "project").strip() or default


def root_of(params: Mapping[str, list[str]]) -> str | None:
    root = first(params, "root").strip()
    return root or None


def safe_text(text: str) -> str:
    """Section 15.4: the secret redactor, then the injection-pattern redactor.
    Every text field the store returns goes through this, field by field."""
    text = redaction.redact_at_rest(text)
    if text == redaction.REDACTION_FAILED_TOKEN:
        return text
    return injection.redact_injection(text)[0]


def _clean(text: str, limit: int) -> str:
    """``text`` redacted, on one line, cut to ``limit`` characters.

    A line of a large file can hold 256 KB, and its redaction cost about
    0.14 s for each row of an index answer (NOBLIVION-86). So a long line is
    redacted by two starts of it, ``LINE_CONTEXT_CHARS`` and twice that after
    the limit, and the text on which the two agree is kept
    (``redaction.agreed_start``). When the line is longer than the longer
    start, that start ends with ``redaction.CUT_CLOSERS``, so a secret that
    is still open at its end is masked from its start on and no part of it
    is kept."""
    if len(text) > limit + LINE_CONTEXT_CHARS:
        short = safe_text(text[: limit + LINE_CONTEXT_CHARS])
        wide_end = limit + 2 * LINE_CONTEXT_CHARS
        closers = redaction.CUT_CLOSERS if len(text) > wide_end else ""
        wide = safe_text(text[:wide_end] + closers)
        if redaction.REDACTION_FAILED_TOKEN in (short, wide):
            text = redaction.REDACTION_FAILED_TOKEN
        else:
            text = redaction.agreed_start(short, wide, _LINE_MARKERS)
    else:
        text = safe_text(text)
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def title_and_summary(content: str, memory_id: int) -> tuple[str, str]:
    """Section 4.3: the first and the next non-empty line that is not a source marker."""
    lines = [
        line.strip()
        for line in content.splitlines()
        if line.strip() and not _MARKER_RE.match(line.strip())
    ]
    title = lines[0] if lines else ""
    if title.startswith("# "):
        title = title[2:]
    title = _clean(title, TITLE_CHARS) if title else ""
    summary = _clean(lines[1], SUMMARY_CHARS) if len(lines) > 1 else ""
    return title or f"memory {memory_id}", summary


def source_of(content: str) -> str | None:
    """The memory file path from the ``[claude_code_md: <path>]`` marker, else None."""
    for line in content.splitlines():
        match = _SOURCE_RE.match(line.strip())
        if match:
            return match.group(1).strip()
    return None


def entry_text(row: PoolRow) -> str:
    """The text of one search entry. A file longer than ``LARGE_ENTRY_CHARS`` whose best
    chunk is a body chunk gives its header (title, description, marker line) and
    that chunk, so a later section of a long file reaches the reader. Any other
    row gives its whole content."""
    content = row.content
    if len(content) <= LARGE_ENTRY_CHARS or not row.chunk_text or row.chunk_index < 1:
        return content
    marker = _MARKER_LINE_RE.search(content)
    if marker is None:
        return content
    return f"{content[: marker.end()]}\n\n{row.chunk_text}"


def _json_len(text: str) -> int:
    return len(json.dumps(text, ensure_ascii=False).encode("utf-8")) - 2


def _cut_to_json_len(text: str, limit: int) -> str:
    """``text`` whole when its JSON form fits in ``limit`` bytes, else its
    longest head that fits with ``…`` at the cut."""
    if _json_len(text) <= limit:
        return text
    mark = "…"
    low, high = 0, max(0, min(len(text), limit))
    while low < high:
        mid = (low + high + 1) // 2
        if _json_len(text[:mid] + mark) <= limit:
            low = mid
        else:
            high = mid - 1
    return text[:low] + mark if low else ""


# -- answers ----------------------------------------------------------------------


def search_answer(result: RankResult | None, namespace: str, model: str | None = None) -> dict:
    """Section 4.2: one joined text, each entry redacted on its own, below 512 KB.
    An entry that does not fit is left out, and a smaller entry after it still
    goes in. A stored text that is too large by itself is left out before it
    is redacted, so it costs no redaction time.
    ``scores`` holds the score of each entry (section 4.3 rules; ``null`` in
    keyword-only mode), in entry order, so the hook can apply
    ``recall.min_score``. ``model`` is the embedding model of the scores, as
    in the index answer: the hook applies its measured default floor only to
    the model it was measured for (NOBLIVION-76). An answer ranked by keyword
    only names no model."""
    entries: list[str] = []
    scores: list[float | None] = []
    budget = ANSWER_CAP_BYTES - 4096 - 16 * 50  # room for the keys, the scores, the namespace
    used = 0
    sep_len = _json_len(ENTRY_SEPARATOR)
    for hit in result.hits if result is not None else []:
        sep = sep_len if entries else 0
        raw = entry_text(hit.row)
        if used + sep + _json_len(raw) > budget:
            continue  # too large as stored: not redacted, a smaller entry after it can fit
        text = safe_text(raw)
        if text == redaction.REDACTION_FAILED_TOKEN:
            continue
        size = _json_len(text) + sep
        if used + size > budget:
            continue
        entries.append(text)
        scores.append(hit.score)
        used += size
    joined = ENTRY_SEPARATOR.join(entries) if entries else NO_MEMORIES
    hybrid = result is not None and result.mode != MODE_KEYWORD
    return {
        "results": [joined],
        "scores": scores,
        "namespace": namespace,
        "model": model if hybrid else None,
    }


def index_row(hit: Hit, trust: Mapping[int, tuple[float, int]] | None, prior_mined: float) -> dict:
    row = hit.row
    title, summary = title_and_summary(row.content, row.id)
    item: dict[str, object] = {
        "rank": hit.rank,
        "id": row.id,
        "title": title,
        "summary": summary,
        "score": hit.score,
        "fusion_score": hit.fusion_score,
        "source": source_of(row.content),
        "source_type": row.source_type,
        # The chunk that ranked the file (NOBLIVION-103); None for a row with no chunk.
        "chunk": row.chunk_index if row.chunk_id is not None else None,
        "heading": row.heading if row.chunk_id is not None else None,
    }
    if hit.lex is not None:
        # NOBLIVION-157: the values of the hook re-rank (every query word, informative words).
        item["lex"] = [hit.lex[0], hit.lex[1]]
    if row.source_type == db.SOURCE_MINED:
        # NOBLIVION-105: a mined row has no memory file to join, so the answer carries its
        # category and its rule and apply lines. The error recall hook reads them.
        rule, apply = mined_fields.fields_of(row.category, row.index_text, row.content)
        item["category"] = row.category
        item["rule"] = _clean(rule, mined_fields.RULE_MAX_CHARS)
        item["apply"] = _clean(apply, mined_fields.APPLY_MAX_CHARS)
    if trust is not None:
        rollup = trust.get(row.id)
        item["trust"] = round(rollup[0], 4) if rollup else None
        item["trials"] = rollup[1] if rollup else None
        item["trust_prior"] = prior_mined if row.source_type == db.SOURCE_MINED else TRUST_PRIOR_MD
    return item


def read_trust(conn: sqlite3.Connection, ids: Sequence[int]) -> dict[int, tuple[float, int]]:
    """The rollup rows of ``ids``. Read only; ``noblivion.trust`` writes them."""
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    rows = conn.execute(
        f"SELECT memory_id, trust_score, trials FROM feedback WHERE memory_id IN ({marks})",
        tuple(ids),
    ).fetchall()
    return {int(r[0]): (float(r[1]), int(r[2])) for r in rows}


def index_answer(
    result: RankResult | None,
    namespace: str,
    *,
    query: str,
    mode: str,
    model: str | None = None,
    trust: Mapping[int, tuple[float, int]] | None = None,
    prior_mined: float = 0.3,
    trust_ranking: str = "off",
) -> dict:
    """Section 4.3. ``model`` is the embedding model of the row scores, or
    None while the store ranks by keyword only: the hook applies its measured
    floor only to the model it was measured for (NOBLIVION-48). An answer
    whose mode is ``keyword`` names no model, also when only this query was
    ranked by keyword (its embedding ran out of time). With
    ``trust.ranking`` ``shadow`` or ``on`` the answer
    names the mode in ``trust_ranking``: in ``shadow`` the hook computes and
    logs the trust factor but never applies it (section 8.6)."""
    if result is not None:
        mode = result.mode
    answer: dict[str, object] = {
        "namespace": namespace,
        "reason": None,
        "mode": mode,
        "model": None if mode == MODE_KEYWORD else model,
    }
    if trust_ranking in ("shadow", "on"):
        answer["trust_ranking"] = trust_ranking
    if result is None:
        answer.update(reason=INTERNAL_REASON, results=[])
        return answer
    if not query.strip() or result.pool_size == 0:
        answer.update(reason=NO_MEMORIES, results=[])
        return answer
    answer["results"] = [index_row(hit, trust, prior_mined) for hit in result.hits]
    return answer


def fetch_answer(
    conn: sqlite3.Connection | None,
    raw_id: str,
    namespace: str,
    root: str | None = None,
    session_id: str = "",
    shared_roots: Sequence[str] = (),
    chunk: str = "",
    query: str = "",
    query_vector: Sequence[float] | None = None,
    model_id: str | None = None,
) -> dict:
    """Section 4.4. Archived, deleted and other-namespace rows are not found.
    The answer stays below 512 KB: a longer text is cut, with ``…`` at the cut.

    ``chunk`` (a chunk number) or ``query`` (words) picks one section of the
    memory (NOBLIVION-103): the answer text is that chunk, ``chunk`` is its
    number and ``heading`` its heading path. With neither, a text of up to
    ``FETCH_WHOLE_CHARS`` characters comes back whole, and a longer text comes
    back as its summary chunk and the list of its sections. ``chunks`` lists
    every section (number, heading, characters) when the answer is not the whole text."""
    if not _ID_RE.fullmatch(raw_id):
        return {
            "namespace": namespace,
            "id": raw_id,
            "title": "",
            "source": None,
            "text": "",
            "reason": BAD_ID_REASON,
        }
    memory_id = int(raw_id)
    missing = {
        "namespace": namespace,
        "id": memory_id,
        "title": "",
        "source": None,
        "text": "",
        "reason": NOT_FOUND_REASON,
    }
    if conn is None:
        return dict(missing, reason=INTERNAL_REASON)
    if memory_id > MAX_ROW_ID:
        return missing
    row = conn.execute(
        "SELECT id, content, root, path, hash FROM memories WHERE id = ? AND project = ? "
        "AND archived_at IS NULL AND deleted_at IS NULL",
        (memory_id, namespace),
    ).fetchone()
    if row is None:
        return missing
    from noblivion.learning_runtime import use_allowed

    if root is not None and row["root"] not in {root, *shared_roots, db.IMPORT_ROOT}:
        general = conn.execute(
            "SELECT 1 FROM learning_notes WHERE project=? AND root=? AND path=? "
            "AND file_hash=? AND status='active' AND scope='general' "
            "AND category IN ('preference','workflow')",
            (namespace, row["root"], row["path"], row["hash"]),
        ).fetchone()
        if not general:
            return missing
    if not use_allowed(conn, namespace, root or row["root"], session_id):
        return missing
    if not use_allowed(conn, namespace, row["root"], session_id):
        return missing
    content = str(row["content"])
    title, _ = title_and_summary(content, memory_id)
    answer = {
        "namespace": namespace,
        "id": memory_id,
        "title": title,
        "source": source_of(content),
        "text": "",
        "reason": None,
    }
    sections = conn.execute(
        "SELECT chunk_index, heading, text, search_text, id FROM memory_chunks "
        "WHERE parent_id = ? ORDER BY chunk_index",
        (memory_id,),
    ).fetchall()
    picked = None
    chunk = chunk.strip()
    if chunk:
        if not _ID_RE.fullmatch(chunk):
            return dict(answer, reason=BAD_CHUNK_REASON)
        picked = next((c for c in sections if int(c[0]) == int(chunk)), None)
        if picked is None:
            return dict(answer, reason=NO_CHUNK_REASON)
    elif query.strip():
        picked = best_chunk(conn, sections, query, query_vector, model_id)
    whole = False
    if picked is not None:
        answer["chunk"] = int(picked[0])
        answer["heading"] = safe_text(picked[1])
        text = safe_text(picked[2])
    elif sections and len(content) > FETCH_WHOLE_CHARS:
        text = safe_text(summary_view(sections))
    else:
        text = safe_text(content)
        whole = True
    if sections and not whole:
        # The answer is not the whole text: list the sections that can be asked for.
        answer["chunks"] = [
            {"chunk": int(c[0]), "heading": safe_text(c[1]), "chars": len(c[2])} for c in sections
        ]
    room = ANSWER_CAP_BYTES - 1 - len(json.dumps(answer, ensure_ascii=False).encode("utf-8"))
    answer["text"] = _cut_to_json_len(text, room)
    return answer


def best_chunk(
    conn: sqlite3.Connection,
    sections: Sequence[Sequence[object]],
    query: str,
    query_vector: Sequence[float] | None = None,
    model_id: str | None = None,
) -> Sequence[object] | None:
    """The section that best answers ``query``: the ranking of the search on the
    sections of one memory (keyword, and the cosine when the query vector and the
    chunk vectors of ``model_id`` exist). None when nothing matches. ``sections``
    rows are ``(index, heading, text, search_text, chunk id)``."""
    vectors: dict[int, bytes] = {}
    if query_vector and model_id and sections:
        marks = ",".join("?" * len(sections))
        found = conn.execute(
            f"SELECT chunk_id, blob FROM chunk_vectors WHERE model = ? AND chunk_id IN ({marks})",
            (model_id, *(int(c[4]) for c in sections)),
        )
        vectors = {int(r[0]): bytes(r[1]) for r in found}
    position = ranking.pick_chunk(
        [(int(c[4]), str(c[3])) for c in sections], query, vectors, query_vector
    )
    return None if position is None else sections[position]


def summary_view(sections: Sequence[Sequence[object]]) -> str:
    """The summary chunk and the list of the sections, for a text too long to return whole."""
    lines = [str(sections[0][2]), "", "Sections of this memory. Ask for one with chunk=<number>:"]
    for number, heading, text, *_ in sections[:MAX_SECTION_LINES]:
        lines.append(f"{number}: {heading or 'intro'} ({len(str(text))} characters)")
    if len(sections) > MAX_SECTION_LINES:
        lines.append(f"... and {len(sections) - MAX_SECTION_LINES} more")
    return "\n".join(lines)


# -- the handler ------------------------------------------------------------------


class Handler(BaseHTTPRequestHandler):
    """One request. ``self.server.store`` is the running ``Store``."""

    server_version = "noblivion"
    sys_version = ""
    protocol_version = "HTTP/1.0"
    timeout = SOCKET_TIMEOUT_S  # a client that stalls cannot hold a thread forever

    @property
    def store(self) -> Store:
        return self.server.store  # type: ignore[attr-defined]

    # The stdlib logs the request line with its query text to stderr. Logs hold
    # no query text (section 15.3), so log the method, the path and the status.
    def log_request(self, code: object = "-", size: object = "-") -> None:
        path = urlsplit(getattr(self, "path", "") or "").path
        log.debug("%s %s %s", getattr(self, "command", "-"), path[:120], code)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        log.debug("http: %s", "message suppressed")

    def handle_one_request(self) -> None:
        try:
            super().handle_one_request()
        except ConnectionError as exc:
            # A client may have closed its socket while the store built the answer.
            self.close_connection = True
            try:
                path = urlsplit(getattr(self, "path", "") or "").path
            except ValueError:
                path = "-"
            log.warning(
                "request error: %s %s %s",
                type(exc).__name__,
                getattr(self, "command", "-"),
                path[:120],
            )

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        self._send(code, {"detail": "bad request" if code < 500 else "not implemented"})

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def do_HEAD(self) -> None:  # noqa: N802
        self._dispatch("HEAD")

    def do_PUT(self) -> None:  # noqa: N802
        self._dispatch("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        self._dispatch("DELETE")

    def do_PATCH(self) -> None:  # noqa: N802
        self._dispatch("PATCH")

    def do_OPTIONS(self) -> None:  # noqa: N802
        # A CORS preflight gets no allow headers (section 4.1).
        self._dispatch("OPTIONS")

    # -- plumbing

    def _send(self, status: int, body: dict) -> None:
        data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if getattr(self, "command", None) != "HEAD":
            self.wfile.write(data)

    def _dispatch(self, method: str) -> None:
        store = self.store
        store.request_started()
        try:
            status, body = self._route(method)
        except RequestError as exc:
            status, body = exc.status, {"detail": exc.detail}
        except Exception as exc:  # noqa: BLE001 - never leak the message to the client
            log.error("request failed: %s", type(exc).__name__)
            status, body = 503, {"detail": "store error"}
        finally:
            store.request_finished()
        self._send(status, body)

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        port = self.store.port
        return host in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _token_ok(self) -> bool:
        header = self.headers.get("Authorization") or ""
        scheme, _, given = header.partition(" ")
        if scheme.lower() != "bearer" or not given.strip():
            return False
        return hmac.compare_digest(given.strip().encode("utf-8"), self.store.token.encode())

    def _json_body(self) -> dict:
        """The section 4.1 checks of a POST, then the JSON object."""
        media = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if media != "application/json":
            raise RequestError(415, "content type must be application/json")
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            raise RequestError(411, "Content-Length is required")
        try:
            length = int(raw_length.strip())
        except ValueError:
            raise RequestError(400, "bad Content-Length") from None
        if length < 0:
            raise RequestError(400, "bad Content-Length")
        if length > MAX_BODY_BYTES:
            raise RequestError(413, "body too large")
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise RequestError(400, "body is not valid JSON") from None
        if not isinstance(body, dict):
            raise RequestError(400, "body must be a JSON object")
        return body

    def _route(self, method: str) -> tuple[int, dict]:
        if not self._host_ok():
            return 421, {"detail": "bad host"}
        split = urlsplit(self.path)
        if len(split.query.encode("utf-8")) > MAX_QUERY_BYTES:
            return 414, {"detail": "query string too long"}
        params = parse_qs(split.query, keep_blank_values=True)
        path = split.path

        if path in HEALTH_PATHS:
            if method != "GET":
                return 405, {"detail": "method not allowed"}
            nonce = first(params, "nonce")
            return 200, self.store.health(
                nonce=nonce if NONCE_RE.fullmatch(nonce) else None, full=self._token_ok()
            )

        if not self._token_ok():
            return 401, {"detail": "missing or wrong token"}

        if path in ("/api/recall-capability/issue", "/api/recall-capability/resolve"):
            if method != "POST":
                return 405, {"detail": "method not allowed"}
            from noblivion.learning_runtime import use_allowed
            from noblivion.read_capability import ISSUE_PATH, scope

            try:
                body = self._json_body()
                namespace, root, _, _ = scope(body)
                issuing = path == ISSUE_PATH
                session = (
                    body.get("session_id")
                    if issuing
                    else self.store.read_capabilities.resolve(body)
                )
                # Unknown identity never qualifies for an issued native route.
                if not isinstance(session, str) or not re.fullmatch(
                    r"[A-Za-z0-9_.:-]{1,256}", session
                ):
                    raise ValueError("invalid native session")
                with self.store.connection() as conn:
                    allowed = use_allowed(conn, namespace, root, session)
                if issuing:
                    value = self.store.read_capabilities.issue(body) if allowed else ""
                    return 200, {"read_capability": value}
                return 200, {"session_id": session if allowed else ""}
            except (ValueError, TypeError, KeyError):
                return 400, {"detail": "invalid recall routing request"}

        if path.startswith("/learning/"):
            from noblivion import learning_runtime

            try:
                if path == "/learning/capture" and method == "POST":
                    return 200, learning_runtime.capture(self.store, self._json_body())
                if path == "/learning/control" and method == "POST":
                    return 200, learning_runtime.controls(self.store, self._json_body())
                if path == "/learning/context" and method in {"POST", "GET"}:
                    body = (
                        self._json_body()
                        if method == "POST"
                        else {
                            "project": namespace_of(params, self.store.namespace),
                            "root": root_of(params) or "",
                            "session_id": first(params, "session_id"),
                            "query": first(params, "query", first(params, "q")),
                            "limit_chars": clamp_int(first(params, "limit_chars"), 6000, 0, 12000),
                            "include_conflicts": first(params, "include_conflicts") == "1",
                        }
                    )
                    return 200, learning_runtime.context(self.store, body)
                if path == "/learning/claims" and method == "GET":
                    from noblivion.learning import LearningLedger
                    from noblivion.learning_consolidation import ConsolidationLedger

                    with self.store.connection() as conn:
                        ledger = LearningLedger(conn)
                        project = namespace_of(params, self.store.namespace)
                        root, session = root_of(params) or "", first(params, "session_id")
                        if not ledger.read_allowed(project, root, session):
                            return 200, {
                                "claims": [],
                                "drafts": [],
                                "reason": "memory use disabled",
                            }
                        claim_id = first(params, "claim_id")
                        consolidation = ConsolidationLedger(ledger)
                        if claim_id:
                            claim = consolidation.inspect(claim_id)
                            if claim["project"] != project or claim["root"] != root:
                                raise ValueError("invalid claim scope")
                            return 200, claim
                        return 200, {"drafts": consolidation.drafts(project, root)}
                if path == "/learning/summary" and method == "GET":
                    return 200, learning_runtime.summary(
                        self.store,
                        namespace_of(params, self.store.namespace),
                        root_of(params) or "",
                        first(params, "session_id"),
                    )
                if path == "/learning/status" and method == "GET":
                    from noblivion.learning import LearningLedger

                    with self.store.connection() as conn:
                        return 200, LearningLedger(conn).status()
                return 405, {"detail": "method not allowed"}
            except (ValueError, TypeError, KeyError):
                return 400, {"detail": "invalid learning request"}

        if path == FEEDBACK_PATH:
            if method != "POST":
                return 405, {"detail": "method not allowed"}
            return self._feedback(self._json_body())
        if path in GET_ROUTES or path.startswith(FETCH_PREFIX):
            if method != "GET":
                return 405, {"detail": "method not allowed"}
            if path == SEARCH_PATH:
                return 200, self._search(params)
            if path == INDEX_PATH:
                return 200, self._index(params)
            if path == TRUST_REPORT_PATH:
                return self._trust_report(params)
            raw_id = unquote(path[len(FETCH_PREFIX) :])
            if "/" not in raw_id:
                return 200, self._fetch(raw_id, params)
        return 404, {"detail": "not found"}

    # -- routes

    def _search(self, params: Mapping[str, list[str]]) -> dict:
        store = self.store
        namespace = namespace_of(params, store.namespace)
        query = first(params, "q")[:MAX_Q_CHARS]
        top_k = clamp_int(first(params, "top_k"), 5, 1, 50)
        result = store.rank(
            query,
            namespace,
            top_k=top_k,
            root=root_of(params),
            session_id=first(params, "session_id"),
            target=first(params, "target")[:MAX_Q_CHARS],
        )
        answer = search_answer(result, namespace, store.model())
        if result is None:
            answer["reason"] = INTERNAL_REASON
        return answer

    def _index(self, params: Mapping[str, list[str]]) -> dict:
        store = self.store
        namespace = namespace_of(params, store.namespace)
        query = first(params, "q")[:MAX_Q_CHARS]
        top_k = clamp_int(first(params, "top_k"), 35, 1, 200)
        include_mined = first(params, "include_mined").strip() == "1"
        result = store.rank(
            query,
            namespace,
            top_k=top_k,
            root=root_of(params),
            include_mined=include_mined,
            session_id=first(params, "session_id"),
            target=first(params, "target")[:MAX_Q_CHARS],
            gate=True,
            lex=first(params, "lex").strip() == "1",
        )
        trust = None
        if result is not None and store.store_settings.trust_ranking in ("shadow", "on"):
            trust = store.read_trust([hit.row.id for hit in result.hits])
        return index_answer(
            result,
            namespace,
            query=query,
            mode=store.mode(),
            model=store.model(),
            trust=trust,
            prior_mined=store.store_settings.prior_mined,
            trust_ranking=store.store_settings.trust_ranking,
        )

    def _fetch(self, raw_id: str, params: Mapping[str, list[str]]) -> dict:
        store = self.store
        namespace = namespace_of(params, store.namespace)
        if first(params, "history").strip() == "1":
            return self._history(raw_id, params)
        try:
            with store.connection() as conn:
                query = first(params, "query")[:MAX_Q_CHARS]
                vector = None
                if query.strip() and not first(params, "chunk").strip():
                    vector = store.ranker.query_vector(conn, query)
                return fetch_answer(
                    conn,
                    raw_id,
                    namespace,
                    root_of(params),
                    first(params, "session_id"),
                    store.store_settings.shared_roots,
                    first(params, "chunk"),
                    query,
                    vector,
                    store.ranker.embedding.model_id if store.ranker.embedding else None,
                )
        except (sqlite3.Error, OSError) as exc:
            log.error("fetch failed: %s", type(exc).__name__)
            return fetch_answer(None, raw_id, namespace)

    def _history(self, raw_id: str, params: Mapping[str, list[str]]) -> dict:
        """NOBLIVION-189: the older notes one current note replaces (``noblivion.history``)."""
        from noblivion import history

        store = self.store
        namespace = namespace_of(params, store.namespace)
        try:
            with store.connection() as conn:
                return history.history_answer(
                    conn,
                    raw_id,
                    namespace,
                    root_of(params),
                    first(params, "session_id"),
                    store.memory_folders(),
                )
        except (sqlite3.Error, OSError) as exc:
            log.error("history fetch failed: %s", type(exc).__name__)
            return history.history_answer(None, raw_id, namespace, None, "", ())

    def _feedback(self, body: dict) -> tuple[int, dict]:
        """Section 4.5. ``persona`` and ``project`` in the body or query are ignored."""
        try:
            batch = trust.parse_batch(body)
        except trust.BatchRefused as exc:
            return exc.status, {"detail": exc.detail}
        counts = self.store.ingest_feedback(batch)
        if counts is None:
            return 503, {"detail": "memory feedback store failed"}
        return 200, counts

    def _trust_report(self, params: Mapping[str, list[str]]) -> tuple[int, dict]:
        """Section 4.6."""
        persona = first(params, "persona", "claude_code").strip() or "claude_code"
        if persona != trust.PERSONA:
            return 400, {"detail": "the trust report serves persona claude_code only"}
        answer = self.store.trust_report()
        if answer is None:
            return 503, {"detail": "trust report unavailable"}
        return 200, answer
