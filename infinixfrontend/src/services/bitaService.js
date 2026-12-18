import { slotService } from './slotService';

/**
 * Integration boundary for BITA (Break-Aware Intelligent Token Allocation),
 * Class-Deadline Booking, and Personalized Campus-Time Planner.
 *
 * The current SmartCanteen API contract (/api/v1) exposes /slots?lane=...
 * but does NOT yet expose /bita/recommendations or /timetable endpoints.
 * The frontend must never invent BITA priority scores or guarantee class feasibility.
 */
export const bitaService = {
  async getPlannerContext({ lane = 'STUDENT', deadlineTime = '' } = {}) {
    const serverSlots = await slotService.getSlots(lane);

    const hasServerBitaMetadata = Array.isArray(serverSlots)
      ? serverSlots.some(
          (slot) =>
            slot.bita_feasibility !== undefined ||
            slot.expected_return_at !== undefined ||
            slot.urgency_level !== undefined
        )
      : false;

    return {
      bita_supported: hasServerBitaMetadata,
      timetable_supported: false,
      deadline_requested: deadlineTime || null,
      server_slots: Array.isArray(serverSlots) ? serverSlots : [],
      unavailable_reason: hasServerBitaMetadata
        ? null
        : 'Live BITA priority, walking-time calculations, and class-timetable feasibility are unavailable from the current /api/v1 contract.',
      required_backend_capabilities: [
        'GET /api/v1/timetable (break start/end, walking minutes, safety buffer)',
        'POST /api/v1/bita/recommendations (authoritative deadline feasibility & urgency)',
      ],
    };
  },
};
