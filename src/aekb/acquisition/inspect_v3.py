"""Read-only deep inspector for all 75 physical assets, actual licenses, and 172 catalog book mappings."""

from __future__ import annotations

import hashlib
import json
import re
import zipfile
from pathlib import Path
from typing import Any

from pypdf import PdfReader

from aekb.config import AEKBSettings


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for ch in iter(lambda: f.read(1 << 20), b""):
            h.update(ch)
    return h.hexdigest()


LICENSE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("CC-BY-NC-ND-4.0", re.compile(r"CC[- ]BY[- ]NC[- ]ND\s*4\.0|Attribution-NonCommercial-NoDerivatives\s*4\.0", re.I)),
    ("CC-BY-NC-ND-3.0", re.compile(r"CC[- ]BY[- ]NC[- ]ND\s*3\.0|Attribution-NonCommercial-NoDerivs\s*3\.0|Attribution-NonCommercial-NoDerivatives\s*3\.0", re.I)),
    ("CC-BY-NC-ND", re.compile(r"CC[- ]BY[- ]NC[- ]ND|NonCommercial-NoDeriv", re.I)),
    ("CC-BY-NC-SA-4.0", re.compile(r"CC[- ]BY[- ]NC[- ]SA\s*4\.0|Attribution-NonCommercial-ShareAlike\s*4\.0", re.I)),
    ("CC-BY-NC-SA-3.0", re.compile(r"CC[- ]BY[- ]NC[- ]SA\s*3\.0|Attribution-NonCommercial-ShareAlike\s*3\.0", re.I)),
    ("CC-BY-NC-SA", re.compile(r"CC[- ]BY[- ]NC[- ]SA|Attribution-NonCommercial-ShareAlike", re.I)),
    ("CC-BY-NC-4.0", re.compile(r"CC[- ]BY[- ]NC\s*4\.0|Attribution-NonCommercial\s*4\.0", re.I)),
    ("CC-BY-NC-3.0", re.compile(r"CC[- ]BY[- ]NC\s*3\.0|Attribution-NonCommercial\s*3\.0", re.I)),
    ("CC-BY-NC", re.compile(r"CC[- ]BY[- ]NC\b|Attribution-NonCommercial\b", re.I)),
    ("CC-BY-SA-4.0", re.compile(r"CC[- ]BY[- ]SA\s*4\.0|Attribution-ShareAlike\s*4\.0", re.I)),
    ("CC-BY-SA-3.0", re.compile(r"CC[- ]BY[- ]SA\s*3\.0|Attribution-ShareAlike\s*3\.0", re.I)),
    ("CC-BY-SA", re.compile(r"CC[- ]BY[- ]SA\b|Attribution-ShareAlike\b", re.I)),
    ("CC-BY-4.0", re.compile(r"CC[- ]BY\s*4\.0|Attribution\s*4\.0 International", re.I)),
    ("CC-BY-3.0", re.compile(r"CC[- ]BY\s*3\.0|Attribution\s*3\.0", re.I)),
    ("CC-BY-2.5-CA", re.compile(r"CC[- ]BY\s*2\.5\s*CA|Attribution\s*2\.5\s*Canada", re.I)),
    ("CC0-1.0", re.compile(r"CC0\s*1\.0|Creative Commons Zero", re.I)),
    ("Apache-2.0", re.compile(r"Apache License,?\s*Version 2\.0", re.I)),
    ("MIT", re.compile(r"Permission is hereby granted, free of charge|MIT License", re.I)),
    ("BSD-3-Clause", re.compile(r"Redistribution and use in source and binary forms.*neither the name of", re.I | re.S)),
    ("BSD-2-Clause", re.compile(r"Redistribution and use in source and binary forms.*must retain the above copyright", re.I | re.S)),
    ("GPL-3.0", re.compile(r"GNU GENERAL PUBLIC LICENSE\s*Version 3", re.I)),
    ("GPL-2.0", re.compile(r"GNU GENERAL PUBLIC LICENSE\s*Version 2", re.I)),
    ("GFDL", re.compile(r"GNU Free Documentation License", re.I)),
    ("IETF-Trust-TLP", re.compile(r"IETF Trust|BCP 78|Trust Legal Provisions", re.I)),
    ("NIST-Public-Domain", re.compile(r"NIST Special Publication|National Institute of Standards and Technology.*not subject to copyright", re.I | re.S)),
]


def detect_license_from_text(text: str) -> str | None:
    if not text:
        return None
    for lic_id, pat in LICENSE_PATTERNS:
        if pat.search(text):
            return lic_id
    return None


def inspect_physical_asset(asset: dict[str, Any]) -> dict[str, Any]:
    fp = Path(asset["file_path"])
    exists = fp.exists()
    actual_size = fp.stat().st_size if exists else 0
    actual_sha = _sha256(fp) if exists else ""
    ldir = Path(asset.get("local_book_dir") or "")
    chapters_dir = ldir / "chapters" if ldir else None
    ch_files = sorted(chapters_dir.glob("*.md")) if chapters_dir and chapters_dir.exists() else []
    word_count = 0
    for cf in ch_files[:500]:
        try:
            word_count += len(cf.read_text(encoding="utf-8", errors="replace").split())
        except Exception:
            pass
    # Full word count if >500 chapters
    if len(ch_files) > 500:
        for cf in ch_files[500:]:
            try:
                word_count += len(cf.read_text(encoding="utf-8", errors="replace").split())
            except Exception:
                pass

    pdf_meta: dict[str, str] = {}
    first_pages_excerpt = ""
    license_files: list[str] = []
    license_text_sample = ""
    readme_files: list[str] = []
    readme_sample = ""
    detected_license: str | None = None
    license_locator = ""
    pdf_pages = 0

    if exists and fp.suffix.lower() == ".pdf":
        try:
            reader = PdfReader(str(fp))
            pdf_pages = len(reader.pages)
            info = reader.metadata or {}
            pdf_meta = {str(k).lstrip("/"): str(v) for k, v in info.items() if v}
            chunks: list[str] = []
            for idx in range(min(5, pdf_pages)):
                txt = reader.pages[idx].extract_text() or ""
                chunks.append(f"[p.{idx+1}] " + " ".join(txt.split())[:600])
                if not detected_license:
                    dlic = detect_license_from_text(txt)
                    if dlic:
                        detected_license = dlic
                        license_locator = f"{fp.name}#page={idx+1}"
            first_pages_excerpt = " | ".join(chunks)[:1500]
            if not detected_license and pdf_pages > 5:
                # Check last 2 pages too for colophon/license
                for idx in range(max(5, pdf_pages - 2), pdf_pages):
                    txt = reader.pages[idx].extract_text() or ""
                    dlic = detect_license_from_text(txt)
                    if dlic:
                        detected_license = dlic
                        license_locator = f"{fp.name}#page={idx+1}"
                        break
        except Exception as exc:
            first_pages_excerpt = f"PDF_READ_ERR: {exc}"
    elif exists and fp.suffix.lower() == ".zip":
        try:
            with zipfile.ZipFile(fp, "r") as zf:
                names = zf.namelist()
                for n in names:
                    low = n.lower()
                    base = Path(n).name.lower()
                    if any(tok in base for tok in ("license", "copying", "copyright")) and zf.getinfo(n).file_size < 200_000:
                        license_files.append(n)
                    if base.startswith("readme") and zf.getinfo(n).file_size < 200_000:
                        readme_files.append(n)
                # Prefer root-level LICENSE
                license_files.sort(key=lambda x: (x.count("/"), len(x)))
                readme_files.sort(key=lambda x: (x.count("/"), len(x)))
                for lf in license_files[:3]:
                    ltxt = zf.read(lf).decode("utf-8", errors="replace")
                    dlic = detect_license_from_text(ltxt)
                    if not license_text_sample:
                        license_text_sample = " ".join(ltxt.split())[:500]
                        license_locator = f"{fp.name}!/{lf}"
                    if dlic:
                        detected_license = dlic
                        license_locator = f"{fp.name}!/{lf}"
                        break
                if readme_files:
                    rtxt = zf.read(readme_files[0]).decode("utf-8", errors="replace")
                    readme_sample = " ".join(rtxt.split())[:700]
                    if not detected_license:
                        dlic = detect_license_from_text(rtxt)
                        if dlic:
                            detected_license = dlic
                            license_locator = f"{fp.name}!/{readme_files[0]}"
        except Exception as exc:
            readme_sample = f"ZIP_READ_ERR: {exc}"

    if not detected_license and ch_files:
        # Check first 2 markdown chapters if PDF/ZIP didn't reveal license
        for cf in ch_files[:3]:
            ctxt = cf.read_text(encoding="utf-8", errors="replace")[:6000]
            dlic = detect_license_from_text(ctxt)
            if dlic:
                detected_license = dlic
                license_locator = str(cf)
                break

    return {
        "asset_id": asset["asset_id"],
        "manifest_title": asset.get("canonical_asset_title") or "",
        "exists": exists,
        "size_match": actual_size == asset.get("file_size_bytes"),
        "sha_match": actual_sha == asset.get("sha256"),
        "actual_size": actual_size,
        "actual_sha256": actual_sha,
        "pdf_pages": pdf_pages,
        "chapter_files_count": len(ch_files),
        "actual_word_count": word_count,
        "pdf_meta": pdf_meta,
        "first_pages_excerpt": first_pages_excerpt[:600],
        "license_files": license_files[:5],
        "readme_files": readme_files[:3],
        "readme_sample": readme_sample[:400],
        "detected_license": detected_license,
        "license_locator": license_locator,
        "all_book_ids": asset.get("all_book_ids") or [],
    }


def run_readonly_audit() -> None:
    s = AEKBSettings()
    m = json.loads((s.root_dir / "BOOK_ACQUISITION_MANIFEST.json").read_text(encoding="utf-8"))
    assets = m["physical_assets"]
    books = m["books"]

    results = [inspect_physical_asset(a) for a in assets]
    sha_mismatches = [r["asset_id"] for r in results if not r["sha_match"] or not r["exists"]]
    size_mismatches = [r["asset_id"] for r in results if not r["size_match"]]
    no_lic = [r["asset_id"] for r in results if not r["detected_license"]]

    print(f"TOTAL_ASSETS: {len(results)} | SHA_MISMATCHES: {sha_mismatches} | SIZE_MISMATCHES: {size_mismatches} | UNDETECTED_LICENSE_COUNT: {len(no_lic)}")
    print("=== ALL 75 ASSET SUMMARIES ===")
    for r in results:
        print(f"{r['asset_id']} | manifest={r['manifest_title']!r} | lic={r['detected_license'] or 'NONE'} ({Path(r['license_locator']).name if r['license_locator'] else '-'}) | ch={r['chapter_files_count']} pg={r['pdf_pages']} w={r['actual_word_count']} | meta_t={r['pdf_meta'].get('Title','')[:50]!r} meta_a={r['pdf_meta'].get('Author','')[:35]!r} | readme={r['readme_sample'][:90]!r} | p1={r['first_pages_excerpt'][:90]!r}")

    print("\n=== ALL CANDIDATE & SPECIAL ASSETS MAPPED BOOKS ===")
    focus_ids = {"AR-002", "AR-003", "AR-005", "AR-014", "AI-013", "AI-015", "AR-010", "AR-011", "AR-012", "CS-005", "PL-016", "PL-001", "DB-003", "KG-008", "AR-015", "SEC-013", "SEC-003"}
    focus_aids = {"ASSET-032-2F3C5CF9", "ASSET-034-F85BCD19", "ASSET-035-201CA77D", "ASSET-066-B2D027DD", "ASSET-067-285F36BB", "ASSET-072-E6A4C785", "ASSET-073-BE8062A5", "ASSET-005-77F5FE26", "ASSET-028-12566F62", "ASSET-044-9C3F6ED1"}
    for bid, b in sorted(books.items()):
        if bid in focus_ids or b.get("asset_id") in focus_aids:
            print(f"{bid} -> {b.get('asset_id')} | rel={b.get('semantic_relation')} cov={b.get('counts_as_covered')} | target={b['title']!r} ({b.get('authors')}, {b.get('edition')}) | canon={b.get('canonical_asset_title')!r} | asset_title={b.get('asset_title')!r} | src={b.get('source_title')!r}")


if __name__ == "__main__":
    run_readonly_audit()
