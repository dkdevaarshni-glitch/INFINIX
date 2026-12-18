"""Administration analytics and configuration schemas."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field


class SimulationMetrics(BaseModel):
    avg_wait_min: float
    avg_queue_len: float


class AnalyticsSummaryResponse(BaseModel):
    label: Literal["SIMULATED"]
    baseline: SimulationMetrics
    smart: SimulationMetrics


class OrderAnalyticsStats(BaseModel):
    total_orders: int
    by_status: dict[str, int]
    confirmed_or_later_revenue_paise: int


class InventoryAnalyticsStats(BaseModel):
    total_items: int
    total_on_hand: int
    total_reserved: int
    out_of_stock_items: int


class SlotAnalyticsStats(BaseModel):
    open_slots: int
    total_capacity: int
    total_booked: int
    utilization_pct: float


class RescueAnalyticsStats(BaseModel):
    open_offers: int
    claimed_offers: int
    expired_offers: int


class WorkloadAnalyticsStats(BaseModel):
    active_prep_load_min: float
    active_counter_load_sec: float


class OperationalAnalyticsResponse(BaseModel):
    label: Literal["OPERATIONAL"]
    orders: OrderAnalyticsStats
    inventory: InventoryAnalyticsStats
    slots: SlotAnalyticsStats
    no_show_count: int
    rescue: RescueAnalyticsStats
    workload: WorkloadAnalyticsStats


class AdminConfigResponse(BaseModel):
    slot_minutes: int
    counters: int
    handover_min: float
    offline_pct: int
    prep_workload_capacity_min: float
    counter_workload_capacity_sec: float
    station_workload_capacity_min: float
    reservation_hold_minutes: int
    grace_min: int
    max_hold_minutes: int


class AdminConfigUpdateRequest(BaseModel):
    slot_minutes: Optional[int] = Field(default=None, ge=1, le=60)
    counters: Optional[int] = Field(default=None, ge=1, le=20)
    handover_min: Optional[float] = Field(default=None, gt=0, le=30)
    offline_pct: Optional[int] = Field(default=None, ge=0, le=80)
    prep_workload_capacity_min: Optional[float] = Field(default=None, gt=0, le=600)
    counter_workload_capacity_sec: Optional[float] = Field(default=None, gt=0, le=3600)
    station_workload_capacity_min: Optional[float] = Field(default=None, gt=0, le=600)
    reservation_hold_minutes: Optional[int] = Field(default=None, ge=1, le=30)
    grace_min: Optional[int] = Field(default=None, ge=1, le=120)
    max_hold_minutes: Optional[int] = Field(default=None, ge=5, le=240)
