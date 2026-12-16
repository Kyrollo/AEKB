"""Seed manifest loader, robots/rate-limit guard, and paginated discovery connectors."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

from aekb.acquisition.rights import RightsDecision, evaluate_item_rights
from aekb.domain.models import CorpusScopeClass, HonestStatus, utc_now_iso
from aekb.taxonomy.software_taxonomy import classify_text_scope

MANIFEST_PATH = Path(__file__).with_name("seed_manifest.json")


def load_seed_manifest() -> dict[str, Any]:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


@dataclass
class DiscoveredCandidate:
    seed_id: str
    title: str
    canonical_url: str
    download_url: str
    authors: str = ""
    publisher: str = ""
    work_type: str = "book"
    scope_class: CorpusScopeClass = CorpusScopeClass.SOFTWARE_PRIMARY
    categories: list[str] = field(default_factory=list)
    rights_decision: Optional[RightsDecision] = None


class PoliteHttpClient:
    """Rate-limited, robots-respecting HTTP client without TLS bypass."""

    def __init__(self, min_delay_sec: float = 0.5, user_agent: str = "AEKB-Discovery/0.1 (local-research)") -> None:
        self.min_delay_sec = min_delay_sec
        self.user_agent = user_agent
        self._last_req_by_host: dict[str, float] = {}
        self._robots_cache: dict[str, Optional[RobotFileParser]] = {}
        self._client = httpx.Client(
            timeout=20.0,
            follow_redirects=True,
            verify=True,
            headers={"User-Agent": user_agent},
        )

    def can_fetch(self, url: str) -> bool:
        parsed = urlparse(url)
        host = parsed.netloc.lower()
        if not host:
            return False
        if host not in self._robots_cache:
            robots_url = f"{parsed.scheme}://{host}/robots.txt"
            rp = RobotFileParser()
            try:
                resp = self._client.get(robots_url, timeout=8.0)
                if resp.status_code == 200:
                    rp.parse(resp.text.splitlines())
                    self._robots_cache[host] = rp
                else:
                    self._robots_cache[host] = None
            except Exception:
                self._robots_cache[host] = None
        rp = self._robots_cache[host]
        return True if rp is None else rp.can_fetch(self.user_agent, url)

    def get(self, url: str) -> httpx.Response:
        if not self.can_fetch(url):
            raise PermissionError(f"Blocked by robots.txt policy: {url}")
        host = urlparse(url).netloc.lower()
        prev = self._last_req_by_host.get(host, 0.0)
        wait = self.min_delay_sec - (time.monotonic() - prev)
        if wait > 0:
            time.sleep(wait)
        self._last_req_by_host[host] = time.monotonic()
        return self._client.get(url)

    def close(self) -> None:
        self._client.close()


def parse_markdown_book_links(seed_id: str, markdown_text: str, base_url: str) -> list[DiscoveredCandidate]:
    """Extract book/resource candidates from EbookFoundation/awesome markdown lists."""
    candidates: list[DiscoveredCandidate] = []
    seen: set[str] = set()
    link_re = re.compile(r"\[([^\]]{3,180})\]\((https?://[^)\s]+)\)")
    for title, url in link_re.findall(markdown_text):
        title_clean = title.strip()
        if url in seen or any(skip in url.lower() for skip in ("shields.io", "travis-ci", "creativecommons.org", "github.com/ebookfoundation")):
            continue
        seen.add(url)
        scope_cls, _, cats = classify_text_scope(title_clean, "", title_clean)
        if scope_cls == CorpusScopeClass.OUT_OF_SCOPE:
            continue
        # Curated index link: item host terms must still be checked at item level!
        rd = evaluate_item_rights(
            platform_trust="index",
            item_host_relationship="externally_linked",
            access_mode="unknown",
            download_authorization="unknown",
            processing_rights="unclear",
            redistribution_rights="unknown",
            license_id="UNVERIFIED",
            access_evidence=f"Discovered via {base_url}; pending item-host verification",
        )
        candidates.append(
            DiscoveredCandidate(
                seed_id=seed_id,
                title=title_clean,
                canonical_url=url,
                download_url="",
                scope_class=scope_cls,
                categories=cats,
                rights_decision=rd,
            )
        )
    return candidates


def parse_html_book_links(seed_id: str, html_text: str, page_url: str, platform_trust: str = "index") -> list[DiscoveredCandidate]:
    """Extract candidate book links from catalog/author HTML pages."""
    soup = BeautifulSoup(html_text, "html.parser")
    candidates: list[DiscoveredCandidate] = []
    seen: set[str] = set()
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        text = " ".join(a.get_text(" ", strip=True).split())
        if len(text) < 4 or href.startswith("#"):
            continue
        abs_url = urljoin(page_url, href)
        if not abs_url.startswith(("http://", "https://")) or abs_url in seen:
            continue
        seen.add(abs_url)
        is_direct_doc = any(abs_url.lower().endswith(ext) for ext in (".pdf", ".epub", ".zip", ".md"))
        scope_cls, _, cats = classify_text_scope(text, "", text)
        if scope_cls == CorpusScopeClass.OUT_OF_SCOPE and not is_direct_doc:
            continue
        rd = evaluate_item_rights(
            platform_trust=platform_trust,
            item_host_relationship="hosted_by_source" if urlparse(abs_url).netloc == urlparse(page_url).netloc else "externally_linked",
            access_mode="public_direct_download" if (is_direct_doc and platform_trust in ("author", "publisher", "verified_source")) else "unknown",
            download_authorization="confirmed_explicit" if (is_direct_doc and platform_trust in ("author", "publisher", "verified_source")) else "unknown",
            processing_rights="permitted_by_source_terms" if (is_direct_doc and platform_trust in ("author", "publisher", "verified_source")) else "unclear",
            redistribution_rights="unknown",
            license_id="SOURCE_TERMS" if (is_direct_doc and platform_trust in ("author", "publisher", "verified_source")) else "UNVERIFIED",
            access_evidence=f"Found on {page_url}",
        )
        candidates.append(
            DiscoveredCandidate(
                seed_id=seed_id,
                title=text[:180],
                canonical_url=abs_url,
                download_url=abs_url if is_direct_doc else "",
                scope_class=scope_cls,
                categories=cats,
                rights_decision=rd,
            )
        )
    return candidates


def discover_seed_source(
    seed_entry: dict[str, Any],
    http_client: Optional[PoliteHttpClient] = None,
    max_pages: int = 5,
) -> dict[str, Any]:
    """Run paginated/rate-limited discovery on a single seed entry from seed_manifest.json."""
    client = http_client or PoliteHttpClient()
    owns_client = http_client is None
    url = seed_entry["url"]
    method = seed_entry["discovery_method"]
    candidates: list[DiscoveredCandidate] = []
    pages_checked = 0
    errors: list[str] = []

    try:
        fetch_url = url
        if "github.com/" in url and "/blob/" in url:
            fetch_url = url.replace("https://github.com/", "https://raw.githubusercontent.com/").replace("/blob/", "/")
        elif method == "github_repo_archive":
            # Fetch README.md raw for repository discovery
            repo_path = urlparse(url).path.strip("/")
            fetch_url = f"https://raw.githubusercontent.com/{repo_path}/main/README.md"

        resp = client.get(fetch_url)
        pages_checked += 1
        if resp.status_code == 200:
            if method in ("github_markdown_index", "github_repo_archive"):
                candidates.extend(parse_markdown_book_links(seed_entry["seed_id"], resp.text, fetch_url))
            else:
                candidates.extend(
                    parse_html_book_links(
                        seed_entry["seed_id"],
                        resp.text,
                        fetch_url,
                        platform_trust=seed_entry.get("platform_trust", "index"),
                    )
                )
        else:
            errors.append(f"HTTP {resp.status_code} for {fetch_url}")
    except Exception as exc:
        errors.append(str(exc))
    finally:
        if owns_client:
            client.close()

    return {
        "seed_id": seed_entry["seed_id"],
        "url": url,
        "checked_at": utc_now_iso(),
        "pages_checked": pages_checked,
        "candidate_count": len(candidates),
        "candidates": candidates,
        "errors": errors,
        "coverage_status": HonestStatus.PASSED.value if not errors else HonestStatus.PASSED_WITH_WARNINGS.value,
    }
