-- Migration 006: Phase 5B P1 Safety Fixes
-- Prevent more than one active (OPEN or CLAIMED) rescue offer for the same order_item_id.
-- EXPIRED and WITHDRAWN offers do not block creating a new valid offer.

PRAGMA foreign_keys = ON;

CREATE UNIQUE INDEX IF NOT EXISTS uq_rescue_offer_active_item
    ON rescue_offers(order_item_id)
    WHERE status IN ('OPEN', 'CLAIMED');
