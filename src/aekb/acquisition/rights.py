"""Item-level 7-field rights & access evaluation (Spec Section 5.3)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional
from aekb.domain.models import HonestStatus, ItemRightsMetadata


@dataclass(frozen=True)
class RightsDecision:
    acquire_locally: bool
    index_locally: bool
    redistribution_permitted: bool
    status: HonestStatus
    reason: str
    rights: ItemRightsMetadata


OPEN_LICENSES = ("cc-by", "cc by", "cc0", "public domain", "mit", "apache", "bsd", "gnu fdl", "gfdl", "ogl", "isc", "mpl")


def evaluate_item_rights(
    *,
    platform_trust: str,
    item_host_relationship: str,
    access_mode: str,
    download_authorization: str,
    processing_rights: str,
    redistribution_rights: str,
    license_id: str = "UNVERIFIED",
    jurisdiction_notes: str = "",
    access_evidence: str = "",
) -> RightsDecision:
    """
    Evaluate item-level download, local indexing, and redistribution separately.

    - Does NOT reject items solely for lacking a CC/OA label when the source offers an
      authorized direct download route and terms permit local processing.
    - Never permits bypassing preview-only, paid purchase, institutional, or time-limited loan controls.
    - Marks unclear automated processing terms as `needs_rights_review` (never auto-approved).
    """
    rights = ItemRightsMetadata(
        platform_trust=platform_trust,
        item_host_relationship=item_host_relationship,
        access_mode=access_mode,
        download_authorization=download_authorization,
        processing_rights=processing_rights,
        redistribution_rights=redistribution_rights,
        jurisdiction_notes=jurisdiction_notes,
        license_id=license_id or "UNVERIFIED",
        access_evidence=access_evidence,
    )

    restricted_modes = {"preview_only", "paid_purchase", "time_limited_loan", "institutional_restricted"}
    if access_mode in restricted_modes or download_authorization == "restricted":
        rights.rights_status = HonestStatus.BLOCKED.value
        return RightsDecision(
            acquire_locally=False,
            index_locally=False,
            redistribution_permitted=False,
            status=HonestStatus.BLOCKED,
            reason=f"Access restricted ({access_mode} / {download_authorization}); restriction must not be bypassed.",
            rights=rights,
        )

    lic_low = (license_id or "").lower()
    open_lic = any(tok in lic_low for tok in OPEN_LICENSES)
    no_derivs = "-nd" in lic_low or "noderivs" in lic_low

    if download_authorization in ("confirmed_explicit", "authorized_entitlement", "rights_holder_permission") and access_mode in (
        "public_direct_download",
        "source_authorized_account",
    ):
        if processing_rights in ("confirmed", "permitted_by_source_terms") and not no_derivs:
            redist = open_lic and redistribution_rights == "allowed_under_license"
            rights.rights_status = HonestStatus.VERIFIED_COMPLETE.value
            return RightsDecision(
                acquire_locally=True,
                index_locally=True,
                redistribution_permitted=redist,
                status=HonestStatus.VERIFIED_COMPLETE,
                reason="Source-authorized download with local processing permission verified (independent of CC badge).",
                rights=rights,
            )
        if no_derivs:
            rights.rights_status = HonestStatus.NEEDS_RIGHTS_REVIEW.value
            return RightsDecision(
                acquire_locally=True,
                index_locally=False,
                redistribution_permitted=False,
                status=HonestStatus.NEEDS_RIGHTS_REVIEW,
                reason="No-derivatives license restricts derived Markdown/chunking without explicit permission.",
                rights=rights,
            )

    rights.rights_status = HonestStatus.NEEDS_RIGHTS_REVIEW.value
    return RightsDecision(
        acquire_locally=False,
        index_locally=False,
        redistribution_permitted=False,
        status=HonestStatus.NEEDS_RIGHTS_REVIEW,
        reason="Automated full-text download/processing terms unclear; flagged for rights review.",
        rights=rights,
    )
