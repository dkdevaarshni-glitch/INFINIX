"""Food rescue offer listing and atomic claim service."""

from __future__ import annotations

import sqlite3

from app.db import immediate_transaction
from app.exceptions import NotFoundError, OfferExpiredError, OfferTakenError
from app.schemas.rescue import RescueClaimResponse, RescueOfferResponse
from app.security.rbac import AuthenticatedUser
from app.services.notification_service import notify_user
from app.utils.datetime_utils import utc_now_iso
from app.utils.idempotency import check_idempotency, compute_request_hash, save_idempotency


def list_open_rescue_offers(conn: sqlite3.Connection) -> list[RescueOfferResponse]:
    """Return OPEN rescue offers that have not expired and remain within safe_until."""
    now_iso = utc_now_iso()
    rows = conn.execute(
        """
        SELECT id, item_name, qty, price_paise, expires_at
        FROM rescue_offers
        WHERE status = 'OPEN'
          AND expires_at > ?
          AND safe_until > ?
        ORDER BY expires_at ASC, id ASC
        """,
        (now_iso, now_iso),
    ).fetchall()
    return [
        RescueOfferResponse(
            id=int(r["id"]),
            item_name=str(r["item_name"]),
            qty=int(r["qty"]),
            price_paise=int(r["price_paise"]),
            expires_at=str(r["expires_at"]),
        )
        for r in rows
    ]


def claim_rescue_offer(
    conn: sqlite3.Connection,
    *,
    user: AuthenticatedUser,
    offer_id: int,
    idempotency_key: str,
) -> RescueClaimResponse:
    """Atomically claim a rescue offer with single-winner concurrency safety and idempotency."""
    request_hash = compute_request_hash({"offer_id": offer_id})
    scope = f"rescue_claim:{offer_id}"

    with immediate_transaction(conn):
        existing = check_idempotency(
            conn,
            user_id=user.id,
            scope=scope,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
        )
        if existing is not None:
            _, cached_body = existing
            return RescueClaimResponse(**cached_body)

        now_iso = utc_now_iso()
        cur = conn.execute(
            """
            UPDATE rescue_offers
            SET status = 'CLAIMED',
                claimed_by = ?,
                updated_at = ?
            WHERE id = ?
              AND status = 'OPEN'
              AND expires_at > ?
              AND safe_until > ?
            """,
            (user.id, now_iso, offer_id, now_iso, now_iso),
        )

        if cur.rowcount == 0:
            offer = conn.execute(
                "SELECT * FROM rescue_offers WHERE id = ?",
                (offer_id,),
            ).fetchone()
            if offer is None:
                raise NotFoundError("Rescue offer not found.", {"offer_id": offer_id})

            if offer["status"] == "CLAIMED":
                if offer["claimed_by"] == user.id:
                    claim_row = conn.execute(
                        "SELECT id, claimed_at FROM rescue_claims WHERE offer_id = ? AND user_id = ?",
                        (offer_id, user.id),
                    ).fetchone()
                    if claim_row is not None:
                        resp = RescueClaimResponse(
                            claim_id=int(claim_row["id"]),
                            offer_id=offer_id,
                            status="CLAIMED",
                            item_name=str(offer["item_name"]),
                            qty=int(offer["qty"]),
                            price_paise=int(offer["price_paise"]),
                            claimed_at=str(claim_row["claimed_at"]),
                        )
                        save_idempotency(
                            conn,
                            user_id=user.id,
                            scope=scope,
                            idempotency_key=idempotency_key,
                            request_hash=request_hash,
                            response_status=200,
                            response_body=resp.model_dump(),
                        )
                        return resp
                raise OfferTakenError("This rescue offer has already been claimed by another user.")

            # Expired or unsafe
            raise OfferExpiredError("This rescue offer has expired or passed its safe holding deadline.")

        claim_cur = conn.execute(
            """
            INSERT INTO rescue_claims (offer_id, user_id, claimed_at)
            VALUES (?, ?, ?)
            """,
            (offer_id, user.id, now_iso),
        )
        claim_id = int(claim_cur.lastrowid)
        offer_row = conn.execute("SELECT * FROM rescue_offers WHERE id = ?", (offer_id,)).fetchone()
        notify_user(
            conn,
            user_id=user.id,
            event_type="RESCUE_CLAIMED",
            message=f"You claimed rescue offer #{offer_id} ({offer_row['item_name']} x{offer_row['qty']}).",
        )
        response = RescueClaimResponse(
            claim_id=claim_id,
            offer_id=offer_id,
            status="CLAIMED",
            item_name=str(offer_row["item_name"]),
            qty=int(offer_row["qty"]),
            price_paise=int(offer_row["price_paise"]),
            claimed_at=now_iso,
        )
        save_idempotency(
            conn,
            user_id=user.id,
            scope=scope,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            response_status=200,
            response_body=response.model_dump(),
        )
        return response
