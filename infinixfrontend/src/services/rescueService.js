import { apiClient } from './apiClient';

export const rescueService = {
  async getOffers() {
    return apiClient.get('/rescue/offers');
  },

  async claimOffer(offerId, idempotencyKey) {
    return apiClient.post(
      `/rescue/offers/${encodeURIComponent(offerId)}/claim`,
      {},
      apiClient.withIdempotency(idempotencyKey)
    );
  },
};
