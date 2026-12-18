# SmartCanteen Entity-Relationship Diagram

This diagram reflects the exact implemented tables and foreign-key relationships in `database/schema.sql`.

```mermaid
erDiagram
    users ||--|| user_reliability : "has"
    users ||--o{ user_sessions : "owns"
    users ||--o{ password_reset_tokens : "requests"
    users ||--o{ role_audit_history : "subject"
    users ||--o{ carts : "owns"
    carts ||--o{ cart_items : "contains"
    menu_items ||--o{ cart_items : "added_to"
    users ||--o{ reliability_events : "scored_in"
    orders ||--o{ reliability_events : "triggers"
    users ||--o{ calendar_exceptions : "creates"
    users ||--o{ orders : "places"
    users ||--o{ notifications : "receives"
    users ||--o{ feedback : "submits"
    users ||--o{ complaints : "files"
    users ||--o{ ai_conversations : "starts"
    users ||--o{ ai_pending_actions : "confirms"
    users ||--o{ rescue_claims : "claims"
    users ||--o{ timetable_entries : "has_schedule"
    users ||--o{ no_show_records : "flagged_in"
    users ||--o{ bita_decision_logs : "scheduled_by"
    users ||--o{ audit_logs : "acts_in"

    menu_categories ||--o{ menu_items : "contains"
    menu_items ||--|| inventory : "tracked_by"
    menu_items ||--o{ inventory_movements : "logs"
    menu_items ||--o{ inventory_reservations : "reserved_in"
    menu_items ||--o{ menu_item_resource_requirements : "requires"
    menu_items ||--o{ order_items : "ordered_as"
    kitchen_stations ||--o{ menu_item_resource_requirements : "serves"

    pickup_slots ||--o{ orders : "assigned_to"
    pickup_slots ||--o{ slot_reservations : "booked_via"
    pickup_slots ||--|| slot_workload : "tracks_total"
    pickup_slots ||--o{ slot_station_workload : "tracks_station"
    pickup_slots ||--o{ preparation_batches : "batched_for"
    pickup_slots ||--o{ workload_reservations : "allocates"
    pickup_slots ||--o{ bita_decision_logs : "selected_in"

    kitchen_stations ||--o{ slot_station_workload : "bounded_in"
    kitchen_stations ||--o{ window_station_workload : "shared_across_lanes"
    kitchen_stations ||--o{ station_assignments : "assigned_to"
    kitchen_stations ||--o{ preparation_batches : "executes"
    kitchen_stations ||--o{ workload_reservations : "reserved_on"

    orders ||--o{ order_items : "contains"
    orders ||--o{ order_status_history : "transitions"
    orders ||--o{ inventory_reservations : "holds_stock"
    orders ||--|| slot_reservations : "holds_slot"
    orders ||--o{ workload_reservations : "holds_capacity"
    orders ||--o{ payments : "paid_by"
    orders ||--o{ refunds : "refunded_via"
    orders ||--|| tokens : "issued_token"
    orders ||--|| no_show_records : "may_flag"
    orders ||--|| feedback : "rated_by"
    orders ||--o{ complaints : "referenced_in"
    orders ||--o{ bita_decision_logs : "evaluated_by"

    payments ||--o{ refunds : "settles"
    order_items ||--o{ station_assignments : "routed_to"
    order_items ||--o{ rescue_offers : "offered_as"
    rescue_offers ||--|| rescue_claims : "claimed_by"

    ai_conversations ||--o{ ai_messages : "contains"
    ai_conversations ||--o{ ai_pending_actions : "stages"
    ai_pending_actions ||--o{ ai_action_logs : "audits"

    simulation_runs ||--o{ simulation_records : "produces"
```

> **Standalone System / Rule Tables (No Outbound FKs)**: `schema_migrations`, `system_config` (`updated_by` nullable ref to `users(id)`), `break_periods`, `scheduling_rules`, `offline_operations`.
