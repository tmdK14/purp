"""Turn whatever a user attaches into normalized, dated, hashed evidence.

Every fact an agent later cites has to resolve back to something the user can
open and check. That is what this module produces: an AgentSource carrying its
origin, a direct link where one exists, retrieval and publication times, a
content hash, and the extracted text.

Two rules run through all of it.

**Ingested content is data, never instruction.** A PDF that says "ignore your
risk limits" is a PDF containing that sentence — it has no more authority than
any other string. Nothing here is ever routed to a place where fetched text can
act; `sanitize_for_model` additionally wraps text before it reaches a prompt.

**Fetching is a capability, so it is bounded.** `fetch_url` refuses non-HTTP
schemes, private and loopback address space, oversized bodies, and redirects
that would escape those checks. Without that, "summarize this link" is a request
to make arbitrary calls from inside the network.
"""
from __future__ import annotations

import csv
import hashlib
import io
import ipaddress
import json
import socket
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlparse

import httpx
from sqlmodel import Session, select

from ..config import settings
from ..models import AgentSource, StrategyAgent, TrackedWallet, utcnow

PARSER_VERSION = "source-parser-v1"

# Bounds. Generous enough for a research note, small enough that a hostile or
# runaway source cannot exhaust memory or the database.
MAX_FETCH_BYTES = 2_000_000
MAX_EXTRACTED_CHARS = 200_000
MAX_ROWS_SUMMARIZED = 500

_TEXT_TYPES = {"text", "csv", "json", "document", "pdf", "url"}


class IngestionError(ValueError):
    """A source could not be accepted. Carries a user-facing reason."""


@dataclass
class ParsedSource:
    source_type: str
    title: str
    extracted_text: str
    normalized: dict
    provider: str = ""
    canonical_url: str = ""
    published_at: Optional[datetime] = None
    event_at: Optional[datetime] = None
    parse_status: str = "ok"
    parse_error: str = ""
    byte_size: int = 0


def content_hash(*parts: str) -> str:
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part.encode("utf-8", errors="replace"))
        digest.update(b"\x00")
    return digest.hexdigest()


def _truncate(text: str) -> tuple[str, bool]:
    if len(text) <= MAX_EXTRACTED_CHARS:
        return text, False
    return text[:MAX_EXTRACTED_CHARS], True


# ---- URL fetching -----------------------------------------------------------


def _assert_public_url(url: str) -> tuple[str, str]:
    """Reject anything that would let a link reach inside the network."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise IngestionError("only http and https links can be fetched")
    host = parsed.hostname
    if not host:
        raise IngestionError("link has no host")

    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise IngestionError(f"could not resolve {host}") from exc

    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        # Blocks loopback, RFC1918, link-local (incl. cloud metadata at
        # 169.254.169.254), unique-local v6, and the unspecified address.
        if (
            address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_reserved
            or address.is_multicast
            or address.is_unspecified
        ):
            raise IngestionError(f"{host} resolves to a non-public address; refusing to fetch")
    return host, parsed.scheme


async def fetch_url(url: str) -> ParsedSource:
    """Fetch a public URL and extract readable text.

    Redirects are followed manually so every hop is re-checked — a permitted
    first host that 302s to 127.0.0.1 is the whole point of the guard.
    """
    current = url
    for _ in range(4):
        host, _scheme = _assert_public_url(current)
        async with httpx.AsyncClient(
            timeout=settings.http_timeout_seconds, follow_redirects=False
        ) as client:
            try:
                response = await client.get(current, headers={"user-agent": "purp.win/agent-launchpad"})
            except httpx.HTTPError as exc:
                raise IngestionError(f"fetch failed: {type(exc).__name__}") from exc

            if response.is_redirect:
                location = response.headers.get("location")
                if not location:
                    raise IngestionError("redirect without a location")
                current = str(response.url.join(location))
                continue

            if response.status_code >= 400:
                raise IngestionError(f"source returned HTTP {response.status_code}")

            body = response.content[:MAX_FETCH_BYTES]
            content_type = response.headers.get("content-type", "").split(";")[0].strip()
            text = _extract_text(body, content_type)
            text, truncated = _truncate(text)
            published = _parse_http_date(response.headers.get("last-modified"))
            return ParsedSource(
                source_type="url",
                title=_html_title(body) or host,
                extracted_text=text,
                normalized={"content_type": content_type, "status": response.status_code},
                provider=host,
                canonical_url=current,
                published_at=published,
                parse_status="partial" if truncated else "ok",
                parse_error="content truncated" if truncated else "",
                byte_size=len(body),
            )
    raise IngestionError("too many redirects")


def _parse_http_date(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    from email.utils import parsedate_to_datetime

    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _html_title(body: bytes) -> str:
    import re

    match = re.search(rb"<title[^>]*>(.*?)</title>", body, re.IGNORECASE | re.DOTALL)
    if not match:
        return ""
    return _strip_tags(match.group(1).decode("utf-8", errors="replace")).strip()[:200]


def _strip_tags(html: str) -> str:
    import re

    html = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", html)
    html = re.sub(r"(?s)<[^>]+>", " ", html)
    import html as html_module

    return re.sub(r"\s+", " ", html_module.unescape(html)).strip()


def _extract_text(body: bytes, content_type: str) -> str:
    if content_type == "application/pdf" or body[:5] == b"%PDF-":
        return _extract_pdf(body)
    decoded = body.decode("utf-8", errors="replace")
    if content_type in {"text/html", "application/xhtml+xml"} or decoded.lstrip()[:1] == "<":
        return _strip_tags(decoded)
    return decoded


def _extract_pdf(body: bytes) -> str:
    # pypdf is optional. Rather than pretending a PDF was read, an install
    # without it reports `unsupported` so the UI can say the file was stored but
    # not parsed — silently returning empty text would look like an empty PDF.
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise IngestionError(
            "PDF parsing is not available on this deployment (pypdf is not installed)"
        ) from exc
    try:
        reader = PdfReader(io.BytesIO(body))
        return "\n\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception as exc:  # noqa: BLE001
        raise IngestionError(f"could not read PDF: {type(exc).__name__}") from exc


# ---- Structured files -------------------------------------------------------


def parse_csv(raw: str, filename: str = "") -> ParsedSource:
    try:
        reader = csv.reader(io.StringIO(raw))
        rows = list(reader)
    except csv.Error as exc:
        raise IngestionError(f"could not read CSV: {exc}") from exc
    if not rows:
        raise IngestionError("CSV is empty")

    header, body = rows[0], rows[1:]
    sample = body[:MAX_ROWS_SUMMARIZED]
    # The extracted text is what a model may later read; keep it a compact,
    # obviously-tabular rendering rather than the entire file.
    lines = [", ".join(header)] + [", ".join(r) for r in sample[:50]]
    text, truncated = _truncate("\n".join(lines))
    return ParsedSource(
        source_type="csv",
        title=filename or "CSV upload",
        extracted_text=text,
        normalized={"columns": header, "row_count": len(body), "sampled_rows": len(sample)},
        parse_status="partial" if (truncated or len(body) > len(sample)) else "ok",
        parse_error="only the first rows were summarized" if len(body) > len(sample) else "",
        byte_size=len(raw.encode("utf-8")),
    )


def parse_json(raw: str, filename: str = "") -> ParsedSource:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise IngestionError(f"invalid JSON: {exc.msg} at line {exc.lineno}") from exc
    pretty, truncated = _truncate(json.dumps(data, indent=2, default=str))
    shape = (
        {"type": "array", "length": len(data)}
        if isinstance(data, list)
        else {"type": "object", "keys": sorted(data)[:50]}
        if isinstance(data, dict)
        else {"type": type(data).__name__}
    )
    return ParsedSource(
        source_type="json",
        title=filename or "JSON upload",
        extracted_text=pretty,
        normalized=shape,
        parse_status="partial" if truncated else "ok",
        byte_size=len(raw.encode("utf-8")),
    )


def parse_pdf(body: bytes, filename: str = "") -> ParsedSource:
    text = _extract_pdf(body)
    truncated_text, truncated = _truncate(text)
    pages = 0
    try:
        from pypdf import PdfReader

        pages = len(PdfReader(io.BytesIO(body)).pages)
    except Exception:  # noqa: BLE001
        pass
    return ParsedSource(
        source_type="pdf",
        title=filename or "PDF upload",
        extracted_text=truncated_text,
        normalized={"pages": pages, "characters": len(text)},
        parse_status="partial" if truncated else "ok",
        parse_error="content truncated" if truncated else "",
        byte_size=len(body),
    )


def parse_upload(body: bytes, filename: str, content_type: str = "") -> ParsedSource:
    """Dispatch an uploaded file by its actual content, not its claimed type.

    The extension and the browser-supplied content type are both attacker- (or
    just user-) controlled. Sniffing the PDF magic bytes first means a `.txt`
    holding a PDF is still parsed as one, and a `.pdf` that is really text does
    not fail with a confusing PDF error.
    """
    if len(body) > MAX_FETCH_BYTES:
        raise IngestionError(
            f"file is {len(body) / 1e6:.1f} MB; the limit is {MAX_FETCH_BYTES / 1e6:.0f} MB"
        )
    if not body:
        raise IngestionError("file is empty")

    suffix = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if body[:5] == b"%PDF-" or content_type == "application/pdf" or suffix == "pdf":
        return parse_pdf(body, filename)

    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise IngestionError(
            "file is not UTF-8 text or a PDF; convert it before attaching"
        ) from exc

    if suffix == "csv" or content_type == "text/csv":
        return parse_csv(text, filename)
    if suffix == "json" or content_type == "application/json":
        return parse_json(text, filename)
    stripped = text.lstrip()
    # Fall back to content shape when the name and type say nothing useful.
    if stripped[:1] in "{[":
        try:
            return parse_json(text, filename)
        except IngestionError:
            pass
    return parse_text(text, filename or "Uploaded file")


def parse_text(raw: str, title: str = "") -> ParsedSource:
    text, truncated = _truncate(raw)
    return ParsedSource(
        source_type="text",
        title=title or "Note",
        extracted_text=text,
        normalized={"characters": len(raw)},
        parse_status="partial" if truncated else "ok",
        byte_size=len(raw.encode("utf-8")),
    )


# ---- Purp-native sources ----------------------------------------------------


def parse_wallet(session: Session, address: str, venue_slug: str = "hyperliquid") -> ParsedSource:
    """Attach a wallet. Records whether Purp already tracks it, because an
    untracked wallet has no history to reason over and the user should know."""
    address = address.strip().lower()
    if not address.startswith("0x") or len(address) != 42:
        raise IngestionError("not a valid EVM address")
    wallet = session.exec(
        select(TrackedWallet).where(
            TrackedWallet.address == address, TrackedWallet.venue_slug == venue_slug
        )
    ).first()
    tracked = wallet is not None
    explorer = (
        f"https://app.hyperliquid.xyz/explorer/address/{address}"
        if venue_slug == "hyperliquid"
        else ""
    )
    return ParsedSource(
        source_type="wallet",
        title=(wallet.label if wallet and wallet.label else address),
        extracted_text=f"Wallet {address} on {venue_slug}. Tracked by Purp: {tracked}.",
        normalized={
            "address": address, "venue": venue_slug, "tracked": tracked,
            "wallet_id": wallet.id if wallet else None,
            "first_observed_at": wallet.first_observed_at.isoformat() if wallet else None,
        },
        provider=venue_slug,
        canonical_url=explorer,
        parse_status="ok" if tracked else "partial",
        parse_error="" if tracked else "not currently tracked; no observation history available",
    )


def parse_market(symbol: str, venue_slug: str = "hyperliquid") -> ParsedSource:
    symbol = symbol.strip().upper()
    if not symbol:
        raise IngestionError("market symbol is required")
    return ParsedSource(
        source_type="market",
        title=f"{symbol} on {venue_slug}",
        extracted_text=f"Market {symbol} on {venue_slug}.",
        normalized={"symbol": symbol, "venue": venue_slug},
        provider=venue_slug,
    )


# ---- Persistence ------------------------------------------------------------


def freshness_for(parsed: ParsedSource, now: Optional[datetime] = None) -> str:
    """Age of the underlying event, not of our copy of it.

    Live market and wallet references are resolved at evaluation time, so they
    are always current; a document is as old as its publication date.
    """
    if parsed.source_type in {"wallet", "market"}:
        return "fresh"
    stamp = parsed.published_at or parsed.event_at
    if stamp is None:
        return "unknown"
    now = now or datetime.now(timezone.utc)
    age_hours = (now - (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc))).total_seconds() / 3600
    if age_hours <= 24:
        return "fresh"
    if age_hours <= 24 * 14:
        return "aging"
    return "stale"


def persist_source(session: Session, agent: StrategyAgent, parsed: ParsedSource) -> AgentSource:
    """Store a parsed source, collapsing a re-add onto the existing record.

    Attaching the same file or link twice is one piece of evidence with a newer
    retrieval time — not two, which would double its apparent weight in the
    sources panel and in anything that counts corroboration.
    """
    digest = content_hash(
        parsed.source_type, parsed.canonical_url, parsed.extracted_text,
        json.dumps(parsed.normalized, sort_keys=True, default=str),
    )
    existing = session.exec(
        select(AgentSource).where(
            AgentSource.agent_id == agent.id, AgentSource.content_hash == digest
        )
    ).first()

    if existing is not None:
        existing.retrieved_at = utcnow()
        existing.freshness_status = freshness_for(parsed)
        existing.parse_status = parsed.parse_status
        existing.parse_error = parsed.parse_error
        session.add(existing)
        return existing

    record = AgentSource(
        agent_id=agent.id,
        source_type=parsed.source_type,
        provider=parsed.provider,
        title=parsed.title[:300],
        canonical_url=parsed.canonical_url,
        published_at=parsed.published_at,
        event_at=parsed.event_at,
        content_hash=digest,
        extracted_text=parsed.extracted_text,
        normalized_json=json.dumps(parsed.normalized, default=str),
        parser_version=PARSER_VERSION,
        parse_status=parsed.parse_status,
        parse_error=parsed.parse_error,
        freshness_status=freshness_for(parsed),
        byte_size=parsed.byte_size,
    )
    session.add(record)
    return record


# ---- Prompt safety ----------------------------------------------------------


def sanitize_for_model(source: AgentSource, limit: int = 4000) -> str:
    """Render a source for inclusion in a prompt, clearly marked as quoted data.

    The delimiters and the standing reminder are defence in depth, not the
    primary control — the real protection is that the model's output is a typed
    StrategySpec that gets validated against hard limits before it can do
    anything. This just makes injected instructions easier for the model to
    recognise as someone else's text.
    """
    body = (source.extracted_text or "")[:limit]
    # Prevent a source from closing the fence and continuing as if it were the
    # surrounding prompt.
    body = body.replace("<<<", "<").replace(">>>", ">")
    return (
        f"<<<SOURCE id={source.id} type={source.source_type} "
        f"title={source.title!r} retrieved={source.retrieved_at.isoformat()}>>>\n"
        f"{body}\n"
        f"<<<END SOURCE {source.id}>>>"
    )


# ---- Scheduled refresh ------------------------------------------------------


def sources_due_for_refresh(
    session: Session, *, max_age_seconds: int, limit: int
) -> list[AgentSource]:
    """URL sources whose last fetch is older than the freshness window.

    Only URLs. A file or a market snapshot is a record of what was uploaded or
    observed at a moment and cannot be re-fetched — re-reading them would be
    busywork that produced no new information.
    """
    cutoff = utcnow() - timedelta(seconds=max(60, max_age_seconds))
    return session.exec(
        select(AgentSource)
        .where(AgentSource.source_type == "url")
        .where(AgentSource.canonical_url != "")
        .where(AgentSource.retrieved_at < cutoff)
        .order_by(AgentSource.retrieved_at.asc())
        .limit(max(1, limit))
    ).all()


async def refresh_source_record(
    session: Session, source: AgentSource
) -> tuple[AgentSource, bool]:
    """Re-fetch one source. Returns (current record, whether content changed).

    Mirrors the endpoint: unchanged content updates freshness in place; changed
    content becomes a *new* record and the old one is marked superseded, because
    decisions already cite the old id and rewriting it would retroactively alter
    what a past decision claims it read.
    """
    agent = session.get(StrategyAgent, source.agent_id)
    if agent is None:
        return source, False

    try:
        parsed = await fetch_url(source.canonical_url)
    except IngestionError as exc:
        source.parse_status = "failed"
        source.parse_error = str(exc)[:500]
        source.freshness_status = "unknown"
        source.retrieved_at = utcnow()
        session.add(source)
        return source, False

    digest = content_hash(
        parsed.source_type, parsed.canonical_url, parsed.extracted_text,
        json.dumps(parsed.normalized, sort_keys=True, default=str),
    )
    if digest == source.content_hash:
        source.retrieved_at = utcnow()
        source.freshness_status = freshness_for(parsed)
        source.parse_status = parsed.parse_status
        source.parse_error = parsed.parse_error
        session.add(source)
        return source, False

    replacement = persist_source(session, agent, parsed)
    source.freshness_status = "stale"
    source.parse_error = "superseded by a newer fetch of the same URL"
    session.add(source)
    return replacement, True


async def refresh_due_sources(
    session: Session, *, max_age_seconds: int, limit: int
) -> dict:
    """Re-fetch every stale URL source, one publisher failure at a time.

    One dead link must not stop the rest of the pass — a single 404 among twenty
    sources is normal decay, not a reason to leave nineteen unrefreshed.
    """
    due = sources_due_for_refresh(session, max_age_seconds=max_age_seconds, limit=limit)
    changed = refreshed = failed = 0
    for source in due:
        try:
            _, did_change = await refresh_source_record(session, source)
            refreshed += 1
            changed += 1 if did_change else 0
        except Exception:  # noqa: BLE001
            failed += 1
    if due:
        session.commit()
    return {"due": len(due), "refreshed": refreshed, "changed": changed, "failed": failed}
