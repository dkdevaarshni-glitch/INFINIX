import { adminService } from './adminService';
import { kitchenService } from './kitchenService';
import { slotService } from './slotService';
import { normalizeKitchenBoard } from '../utils/kitchenBoard';

/**
 * Aggregates server-provided queue and capacity signals from existing endpoints.
 * Never invents missing kitchen preparation loads or offline walk-in counts.
 */
export const workloadService = {
  async getOperationalSnapshot({ includeKitchen = true, includeConfig = true } = {}) {
    const [studentSlotsRes, staffSlotsRes, configRes, kitchenRes] = await Promise.allSettled([
      slotService.getSlots('STUDENT'),
      slotService.getSlots('STAFF'),
      includeConfig ? adminService.getConfig() : Promise.resolve(null),
      includeKitchen ? kitchenService.getBoard() : Promise.resolve(null),
    ]);

    const fulfilledCount = [studentSlotsRes, staffSlotsRes, configRes, kitchenRes].filter(
      (r) => r.status === 'fulfilled' && r.value !== null
    ).length;

    if (fulfilledCount === 0) {
      const firstRejected = [studentSlotsRes, staffSlotsRes, configRes, kitchenRes].find(
        (r) => r.status === 'rejected'
      );
      if (firstRejected) {
        throw firstRejected.reason;
      }
    }

    const studentSlots = studentSlotsRes.status === 'fulfilled' ? studentSlotsRes.value : [];
    const staffSlots = staffSlotsRes.status === 'fulfilled' ? staffSlotsRes.value : [];
    const config = configRes.status === 'fulfilled' ? configRes.value : null;
    const kitchenBoard = kitchenRes.status === 'fulfilled' ? kitchenRes.value : null;

    const sumSlots = (list) =>
      (Array.isArray(list) ? list : []).reduce(
        (acc, s) => ({
          capacity: acc.capacity + Number(s.capacity || 0),
          booked: acc.booked + Number(s.booked || 0),
          remaining: acc.remaining + Number(s.remaining || 0),
          slotCount: acc.slotCount + 1,
        }),
        { capacity: 0, booked: 0, remaining: 0, slotCount: 0 }
      );

    const studentSummary = sumSlots(studentSlots);
    const staffSummary = sumSlots(staffSlots);

    const normalizedKitchen = kitchenBoard ? normalizeKitchenBoard(kitchenBoard) : null;

    return {
      queues: {
        student: {
          lane: 'STUDENT',
          ...studentSummary,
          slots: studentSlots,
          error: studentSlotsRes.status === 'rejected' ? studentSlotsRes.reason : null,
        },
        staff: {
          lane: 'STAFF',
          ...staffSummary,
          slots: staffSlots,
          error: staffSlotsRes.status === 'rejected' ? staffSlotsRes.reason : null,
        },
        offline: {
          lane: 'OFFLINE',
          configured_pct: config?.offline_pct ?? null,
          live_queue_supported: false,
          note: 'Not provided by current API: live offline walk-in queue counts require a dedicated backend walk-in endpoint.',
        },
      },
      counter_capacity: {
        config,
        theoretical_per_slot:
          config && config.handover_min > 0
            ? Number(config.counters) * Math.floor(Number(config.slot_minutes) / Number(config.handover_min))
            : null,
        combined_slot_booked: studentSummary.booked + staffSummary.booked,
        combined_slot_capacity: studentSummary.capacity + staffSummary.capacity,
      },
      kitchen_workload: {
        available: Boolean(normalizedKitchen),
        unrecognized: normalizedKitchen?.unrecognized ?? false,
        received_keys: normalizedKitchen?.received_keys ?? [],
        error: kitchenRes.status === 'rejected' ? kitchenRes.reason : null,
        counts: normalizedKitchen
          ? {
              confirmed: normalizedKitchen.placed_or_confirmed.length,
              preparing: normalizedKitchen.preparing.length,
              ready: normalizedKitchen.ready.length,
              total_active:
                normalizedKitchen.placed_or_confirmed.length +
                normalizedKitchen.preparing.length +
                normalizedKitchen.ready.length,
            }
          : null,
        stations: normalizedKitchen?.stations ?? null,
        prep_capacity_supported: Boolean(
          normalizedKitchen?.prep_capacity !== null || normalizedKitchen?.stations?.length
        ),
        prep_load: normalizedKitchen?.prep_load ?? null,
        prep_capacity: normalizedKitchen?.prep_capacity ?? null,
      },
    };
  },
};
